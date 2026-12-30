#!/usr/bin/env python3
#/* *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* ******************************************************************************
#*
#*   ** Project      : RAFT
#*   ** @addtogroup  : tests
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : Unit tests for running commands on, and attaching to, an SSH console
#*   **
#/* ******************************************************************************

import logging
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from contextlib import suppress
from unittest.mock import Mock, patch

import paramiko

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from framework.core.commandModules.consoleInterface import (consoleError, consoleOpenError,
                                                            consoleTimeoutError)
from framework.core.commandModules.sshConsole import sshConsole
from tests.consoleTestServers import (PASSWORD, USERNAME, interruptedMessage, letCtrlCIn, pressCtrlC, readUntil,
                                     socksServer, sshServer, tcpServer)

HOST_KEY = paramiko.ECDSAKey.generate()
OTHER_KEY = paramiko.ECDSAKey.generate()
RSA_KEY = paramiko.RSAKey.generate(2048)
# Refused logins are expected here, and paramiko logs each with a traceback.
logging.getLogger("paramiko").setLevel(logging.CRITICAL)


def setUpModule():
    letCtrlCIn()


class sshTestCase(unittest.TestCase):

    def startServer(self, *keys, **options):
        server = sshServer(*(keys or (HOST_KEY,)), **options)
        self.addCleanup(server.stop)
        return server

    def console(self, server, password=PASSWORD, address="127.0.0.1", **options):
        console = sshConsole(Mock(), address, USERNAME, password, port=server.port, **options)
        self.addCleanup(console.close)
        return console


class TestRun(sshTestCase):
    """run() gives back how a command ended."""

    def setUp(self):
        self.server = self.startServer()
        self.session = self.console(self.server)

    def test_exit_code(self):
        self.assertEqual(self.session.run("exit 3").exit_code, 3)

    def test_stdout_and_stderr_are_apart(self):
        result = self.session.run("echo out; echo err >&2")
        self.assertEqual((result.exit_code, result.stdout, result.stderr), (0, "out\n", "err\n"))

    def test_more_than_a_window_on_both_streams(self):
        size = 5_000_000
        fill = f"head -c {size} /dev/zero | tr '\\0' x"
        result = self.session.run(f"{fill} >&2; {fill}", timeout=60)
        self.assertEqual((len(result.stdout), len(result.stderr)), (size, size))

    def test_command_that_reads_gets_the_end_of_its_input(self):
        self.assertEqual(self.session.run("cat", timeout=10).exit_code, 0)

    def test_output_that_is_not_utf8(self):
        self.assertEqual(self.session.run("printf 'a\\377b'").stdout, "a\ufffdb")

    def test_command_ended_by_a_signal(self):
        self.assertEqual(self.session.run("kill -9 $$").exit_code, -1)

    def test_timeout_raises_with_the_output_so_far(self):
        started = time.monotonic()
        with self.assertRaises(consoleTimeoutError) as caught:
            self.session.run("echo begun; echo bad >&2; exec sleep 5", timeout=1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((caught.exception.stdout, caught.exception.stderr), ("begun\n", "bad\n"))
        self.assertIn("did not finish within 1 seconds", str(caught.exception))

    def test_timeout_when_the_box_never_accepts_the_command(self):
        with self.assertRaises(consoleTimeoutError):
            self.session.run("never answer", timeout=0.5)

    def test_timeout_closes_the_channel_and_keeps_the_connection(self):
        self.session.open()
        transport = self.session.console.get_transport()
        channels = []
        openSession = transport.open_session

        def remember(**options):
            channels.append(openSession(**options))
            return channels[-1]

        with patch.object(transport, "open_session", remember), self.assertRaises(consoleTimeoutError):
            self.session.run("exec sleep 5", timeout=0.5)
        self.assertEqual([each.closed for each in channels], [True])
        self.assertEqual(self.session.run("echo again").stdout, "again\n")
        self.assertIs(self.session.console.get_transport(), transport)

    def test_lost_connection_is_not_an_exit_code(self):
        with self.assertRaisesRegex(consoleError, "was lost"):
            self.session.run("drop the connection")

    def test_refused_command(self):
        with self.assertRaisesRegex(consoleError, "Failed to run"):
            self.session.run("refuse")

    def test_connects_again_after_the_connection_was_lost(self):
        self.session.run("true")
        self.server.dropAll()
        self.session.console.get_transport().join(5)
        self.assertEqual(self.session.run("echo back").stdout, "back\n")

    def test_failure_to_connect_raises(self):
        with self.assertRaises(consoleOpenError):
            self.console(self.server, password="wrong").run("true")


class TestRunWithOutputAsItComes(sshTestCase):
    """run() can hand on the output, and end a command that it does not wait for."""

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = home.name
        self.session = self.console(self.startServer(home=self.home))

    def pid(self):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with suppress(OSError, ValueError), open(f"{self.home}/pid", encoding="utf-8") as file:
                return int(file.read())
            time.sleep(0.05)
        self.fail("The command did not start")

    def assertEnds(self, pid):
        deadline = time.monotonic() + 10
        with self.assertRaises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(pid, 0)
                time.sleep(0.05)

    def test_output_is_handed_on_while_the_command_runs(self):
        heard = threading.Event()
        given = []

        def hear(name, data):
            given.append((name, data))
            with open(f"{self.home}/{name}", "w", encoding="utf-8"):
                heard.set()

        result = self.session.run("echo out; while [ ! -e stdout ]; do sleep 0.1; done; echo err >&2", on_output=hear, timeout=20)
        self.assertEqual(given, [("stdout", b"out\n"), ("stderr", b"err\n")])
        self.assertEqual((result.exit_code, result.stdout, result.stderr), (0, "", ""))

    def test_error_in_what_hears_the_output_ends_the_wait(self):
        for command in ("yes", "yes >&2"):
            with self.subTest(command), self.assertRaisesRegex(OSError, "enough"):
                self.session.run(command, on_output=Mock(side_effect=OSError("enough")), timeout=20)

    def test_result_is_the_same_when_the_command_is_to_be_ended(self):
        result = self.session.run("printf 'a\nb'; echo \"it's\" >&2; exit 3", end_command=True)
        self.assertEqual((result.exit_code, result.stdout, result.stderr), (3, "a\nb", "it's\n"))

    def test_command_and_what_it_started_end_when_the_time_runs_out(self):
        with self.assertRaises(consoleTimeoutError) as caught:
            self.session.run("echo begun; sh -c 'echo $$ > pid; exec sleep 300'; echo more", timeout=2, end_command=True)
        self.assertEqual(caught.exception.stdout, "begun\n")
        self.assertIn("[echo begun", str(caught.exception))
        self.assertEnds(self.pid())

    if sys.platform == "linux":  # What a process was started with is found in /proc.
        def test_what_outlives_the_command_that_started_it_ends_too(self):
            for command in ("sleep 300 & echo $! > pid", "(setsid sh -c 'echo $$ > pid; exec sleep 300' &)"):
                with self.subTest(command), self.assertRaises(consoleTimeoutError):
                    self.session.run(command, timeout=1, end_command=True)
                self.assertEnds(self.pid())
                os.unlink(f"{self.home}/pid")

        def test_box_whose_grep_stops_at_a_zero_byte(self):
            # As one in some builds of BusyBox does.
            tools = tempfile.TemporaryDirectory()
            self.addCleanup(tools.cleanup)
            with open(f"{tools.name}/grep", "w", encoding="utf-8") as file:
                file.write("#!/bin/sh\nexit 1\n")
            os.chmod(f"{tools.name}/grep", 0o755)
            self.session = self.console(self.startServer(home=self.home, path=f"{tools.name}:{os.environ['PATH']}"))
            with self.assertRaises(consoleTimeoutError):
                self.session.run("sleep 300 & echo $! > pid", timeout=1, end_command=True)
            self.assertEnds(self.pid())

    def test_time_runs_out_while_the_output_is_not_taken(self):
        taken = threading.Event()
        self.addCleanup(taken.set)
        started = time.monotonic()
        with self.assertRaises(consoleTimeoutError):
            self.session.run("echo $$ > pid; exec yes", on_output=lambda *_: taken.wait(60), end_command=True, timeout=1)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEnds(self.pid())

    def test_command_that_ignores_the_request_is_made_to_end(self):
        with self.assertRaises(consoleTimeoutError):
            self.session.run("trap '' INT TERM; echo $$ > pid; while :; do sleep 1; done", timeout=1, end_command=True)
        self.assertEnds(self.pid())

    def test_what_a_command_writes_as_it_is_ended_is_kept(self):
        command = "trap 'echo saved; echo bad >&2; exit' INT TERM; echo begun; sleep 300 & wait"
        for terminal in (None, (80, 24, "xterm")):
            for onOutput in (None, lambda name, data: heard.__setitem__(name, heard[name] + data)):
                heard = {"stdout": b"", "stderr": b""}
                with self.subTest(terminal=terminal, collected=not onOutput):
                    with self.assertRaises(consoleTimeoutError) as caught:
                        self.session.run(command, timeout=1, end_command=True, terminal=terminal, on_output=onOutput)
                    if not onOutput:
                        heard = {name: getattr(caught.exception, name).encode() for name in heard}
                    self.assertEqual(heard, {"stdout": b"begun\r\nsaved\r\nbad\r\n", "stderr": b""} if terminal else
                                     {"stdout": b"begun\nsaved\n", "stderr": b"bad\n"})

    def test_ctrl_c_in_the_middle_of_a_message_to_the_box(self):
        # What the box is told as it gives this much output is that there is room for more.
        self.session.open()
        with interruptedMessage(self.session, 8), self.assertRaises(KeyboardInterrupt):
            self.session.run("echo $$ > pid; exec yes", end_command=True, timeout=30)
        self.assertEnds(self.pid())
        self.assertEqual(self.session.run("echo still here").stdout, "still here\n")

    def test_more_ctrl_c_while_the_command_is_ended(self):
        endCommand = self.session._endCommand

        def end(*each):
            pressCtrlC()
            time.sleep(0.2)
            pressCtrlC()
            endCommand(*each)
            pressCtrlC()

        with patch.object(self.session, "_endCommand", end), self.assertRaises(KeyboardInterrupt):
            self.session.run("trap '' INT; echo $$ > pid; echo begun; while :; do sleep 1; done",
                             on_output=lambda *_: pressCtrlC(), end_command=True, timeout=30)
        self.assertEnds(self.pid())

    def test_command_in_a_terminal(self):
        result = self.session.run("test -t 1 && stty size; echo $TERM; echo bad >&2; cat; exit 3", timeout=20,
                                  terminal=(91, 33, "vt100"))
        self.assertEqual((result.exit_code, result.stdout, result.stderr),
                         (3, "33 91\r\nvt100\r\nbad\r\n", ""))

    def test_command_that_cannot_be_ended_is_logged(self):
        def lose(name, data):
            self.session.console.get_transport().close()
            raise OSError("lost")

        with self.assertRaises(OSError):
            self.session.run("echo $$ > pid; echo begun; exec sleep 300", on_output=lose, end_command=True, timeout=20)
        self.assertIn("could not be ended", self.session.log.error.call_args.args[0])
        os.kill(self.pid(), signal.SIGKILL)


class TestAttach(sshTestCase):
    """attach() gives raw bytes to and from a shell in a terminal."""

    def setUp(self):
        self.session = self.console(self.startServer())

    def attach(self, **options):
        stream = self.session.attach(**options)
        self.addCleanup(stream.close)
        return stream

    def test_terminal_has_the_size_asked_for(self):
        stream = self.attach(columns=100, rows=30)
        stream.write(b"stty size\n")
        readUntil(stream, b"30 100")

    def test_resize(self):
        stream = self.attach()
        stream.resize(132, 50)
        stream.write(b"stty size\n")
        readUntil(stream, b"50 132")

    def test_every_byte_passes_both_ways(self):
        stream = self.attach()
        stream.write(b"stty raw -echo; echo rea''dy; cat\n")
        readUntil(stream, b"ready")
        everything = bytes(range(256))
        stream.write(everything)
        self.assertIn(everything, readUntil(stream, b"\xff"))

    def test_read_is_empty_once_the_shell_ends(self):
        stream = self.attach()
        stream.write(b"exit\n")
        while stream.read(10):
            pass
        self.assertEqual(stream.read(10), b"")

    def test_read_with_nothing_to_come_times_out(self):
        stream = self.attach()
        stream.write(b"PS1=; echo qui''et\n")
        readUntil(stream, b"quiet\r\n")
        with self.assertRaises(TimeoutError):
            while True:
                stream.read(0.3)

    def test_close_ends_a_read_that_waits(self):
        stream = self.attach()
        ended = threading.Event()

        def read():
            while stream.read():
                pass
            ended.set()

        threading.Thread(target=read, daemon=True).start()
        stream.close()
        self.assertTrue(ended.wait(5))

    def test_write_after_close_raises(self):
        stream = self.attach()
        stream.close()
        with self.assertRaises(OSError):
            stream.write(b"x")

    def test_close_after_the_connection_was_lost(self):
        stream = self.attach()
        with patch.object(paramiko.Transport, "_send_user_message", side_effect=EOFError):
            stream.close()
        self.assertEqual(stream.read(10), b"")

    def test_close_leaves_the_console_open(self):
        self.session.open()
        self.attach().close()
        self.assertEqual(self.session.run("echo open").stdout, "open\n")


class TestHostKeys(sshTestCase):
    """known_hosts decides which hosts are trusted."""

    def knownHosts(self, server, *keys):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "known_hosts")
        with open(path, "w", encoding="utf-8") as file:
            for key in keys:
                file.write(f"[127.0.0.1]:{server.port} {key.get_name()} {key.get_base64()}\n")
        return path

    def test_known_key_is_accepted(self):
        server = self.startServer()
        self.assertTrue(self.console(server, known_hosts=self.knownHosts(server, HOST_KEY)).open())

    def test_changed_key_is_refused(self):
        server = self.startServer()
        session = self.console(server, known_hosts=self.knownHosts(server, OTHER_KEY))
        self.assertFalse(session.open())
        with self.assertRaisesRegex(consoleOpenError, "does not match"):
            session.open(raise_on_error=True)

    def test_unknown_host_is_refused(self):
        server = self.startServer()
        session = self.console(server, known_hosts=self.knownHosts(server))
        with self.assertRaisesRegex(consoleOpenError, "not found in known_hosts"):
            session.open(raise_on_error=True)

    def test_missing_file_is_refused(self):
        session = self.console(self.startServer(), known_hosts="/nowhere/known_hosts")
        with self.assertRaisesRegex(consoleOpenError, "/nowhere/known_hosts"):
            session.open(raise_on_error=True)

    def test_without_known_hosts_any_key_is_accepted(self):
        self.assertTrue(self.console(self.startServer()).open())

    def test_file_changed_since_the_last_open_counts(self):
        server = self.startServer()
        path = self.knownHosts(server, OTHER_KEY)
        session = self.console(server, known_hosts=path)
        self.assertFalse(session.open())
        os.replace(self.knownHosts(server, HOST_KEY), path)
        self.assertTrue(session.open())

    def test_known_rsa_key_of_a_host_with_other_keys_too(self):
        server = self.startServer(HOST_KEY, RSA_KEY, disabled_algorithms={"keys": ["ssh-rsa"]})
        session = self.console(server, known_hosts=self.knownHosts(server, RSA_KEY))
        self.assertTrue(session.open(raise_on_error=True))


class TestOpen(sshTestCase):
    """open() raises the reason only where it is asked to."""

    def test_refused_login_returns_false(self):
        session = self.console(self.startServer(), password="wrong")
        self.assertFalse(session.open())
        session.log.error.assert_called_once()

    def test_refused_login_raises_when_asked(self):
        with self.assertRaisesRegex(consoleOpenError, "Authentication failed"):
            self.console(self.startServer(), password="wrong").open(raise_on_error=True)


    def test_box_that_does_not_greet_is_given_up_in_time(self):
        class silentServer(tcpServer):
            def handle(self, connection):
                pass

        server = silentServer()
        self.addCleanup(server.stop)
        started = time.monotonic()
        with self.assertRaises(consoleOpenError):
            self.console(server).open(raise_on_error=True, timeout=1)
        self.assertLess(time.monotonic() - started, 10)


class TestProxy(sshTestCase):
    """The connection goes through a SOCKS5 proxy."""

    def startProxy(self, **options):
        proxy = socksServer(**options)
        self.addCleanup(proxy.stop)
        return proxy

    def test_host_name_is_looked_up_by_the_proxy(self):
        server, proxy = self.startServer(), self.startProxy()
        session = self.console(server, address="box.invalid", proxy=f"socks5h://127.0.0.1:{proxy.port}")
        self.assertEqual(session.run("exit 3").exit_code, 3)
        self.assertEqual(proxy.asked, [("box.invalid", server.port)])

    def test_proxy_with_a_login(self):
        server, proxy = self.startServer(), self.startProxy(login=("me", "p@ss"))
        session = self.console(server, proxy=f"socks5h://me:p%40ss@127.0.0.1:{proxy.port}")
        self.assertTrue(session.open(raise_on_error=True))

    def test_refusal_by_the_proxy_is_the_reason(self):
        proxy = self.startProxy(refuse=True)
        session = self.console(self.startServer(), proxy=f"127.0.0.1:{proxy.port}")
        with self.assertRaisesRegex(consoleOpenError, "Connection refused"):
            session.open(raise_on_error=True)

    def test_address_that_is_not_a_socks5_proxy(self):
        session = self.console(self.startServer(), proxy="http://me:hidden@127.0.0.1:1")
        with self.assertRaisesRegex(consoleOpenError, "must be a SOCKS5 address") as caught:
            session.open(raise_on_error=True)
        self.assertNotIn("hidden", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
