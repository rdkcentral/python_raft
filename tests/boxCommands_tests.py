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
#*   ** @brief : Unit tests for working a box from the command line and through xts
#*   **
#/* ******************************************************************************

#
# These need xts 2.1 or later, on the PATH or in ~/.local/bin. It is given a home folder of its own.

import contextlib
import fcntl
import json
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest

import paramiko
import yaml

ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
sys.path.append(ROOT)

from tests.consoleTestServers import PASSWORD, USERNAME, WITH_TERMINAL, letCtrlCIn, sshServer, tcpServer

HOST_KEY = paramiko.ECDSAKey.generate()
BOX = [sys.executable, os.path.join(ROOT, "framework/tools/box.py")]
XTS = shutil.which("xts") or os.path.expanduser("~/.local/bin/xts")
# No test waits longer than this for anything.
LIMIT = 60


# The programs keep what Python compiled here, as compiling it again takes longer than most tests.
compiled = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(compiled.cleanup)


def waitFor(condition, what):
    """Wait until something is so, and return it."""
    deadline = time.monotonic() + LIMIT
    while not (value := condition()):
        if time.monotonic() > deadline:
            raise AssertionError(f"Waited too long for {what}")
        time.sleep(0.05)
    return value


def put(path, content, mode=0o644):
    with open(path, "w", encoding="utf-8") as file:
        file.write(content)
    os.chmod(path, mode)
    return path


def get(path):
    with open(path, encoding="utf-8") as file:
        return file.read()


def isRunning(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def setUpModule():
    letCtrlCIn()


class restartingBox(sshServer):
    """An SSH server that can be away for a while."""

    away = False
    silent = False  # It takes connections, and says nothing.

    def handle(self, connection):
        if self.away:
            connection.close()
        elif self.silent:
            time.sleep(LIMIT)
        else:
            super().handle(connection)


class telnetController(tcpServer):
    """An Olimex board, as a power switch and as a remote control.

    Args:
        fails (bytes): A line that it closes the connection at, in place of an answer.
    """

    def __init__(self, fails=None):
        self.fails = fails
        self.said = []
        super().__init__()

    def handle(self, connection):
        with connection, connection.makefile("rb") as given:
            for line in given:
                if line.strip():
                    self.said.append(line.strip().decode())
                    if line.strip() == self.fails:
                        return
                    connection.sendall(b"(OK)")


class boxTestCase(unittest.TestCase):

    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.top)
        self.here, self.home, self.tools = (os.path.join(self.top, each) for each in ("here", "home", "tools"))
        for each in (self.here, self.home, self.tools):
            os.mkdir(each)
        # In front of the real ones, as the box is this computer.
        self.tool("reboot", f"touch {self.home}/asked")
        self.tool("systemctl", f'echo "$@" >> {self.home}/systemctl; [ "$1" != is-failed ]')
        self.server = self.startServer(f"{self.tools}:{os.environ['PATH']}")
        self.device = {"consoles": [{"default": self.ssh()}]}

    def startServer(self, path, **options):
        server = restartingBox(HOST_KEY, home=self.home, path=path, **options)
        self.addCleanup(server.stop)
        return server

    def tool(self, name, script):
        """Put a program on the box in front of its own."""
        put(f"{self.tools}/{name}", f"#!/bin/sh\n{script}\n", 0o755)

    def ssh(self, **options):
        return {"type": "ssh", "ip": "127.0.0.1", "port": self.server.port, "username": USERNAME,
                "password": PASSWORD, **options}

    def controller(self, **options):
        controller = telnetController(**options)
        self.addCleanup(controller.stop)
        return controller

    def config(self, **racks):
        """Write a configuration, with one rack that holds the device unless told otherwise."""
        racks = racks or {"rack1": {"name": "rack1", "slot1": {"name": "slot1", "devices": [{"dut": self.device}]}}}
        return put(f"{self.here}/rack.yml", yaml.safe_dump({"globalConfig": {}, "rackConfig": racks}))

    def environment(self, **more):
        kept = {name: value for name, value in os.environ.items() if not name.startswith("RAFT_")}
        return {**kept, "PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": compiled.name, "TERM": "xterm", **more}

    def start(self, command, env=None, **options):
        # In a session of its own, it does not have the terminal of whoever runs the tests.
        options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **options}
        process = subprocess.Popen(command, cwd=self.here, env=self.environment(**(env or {})),
                                   start_new_session=True, **options)
        self.addCleanup(self.end, process)
        return process

    @staticmethod
    def end(process):
        if process.poll() is None:
            process.kill()
        process.wait(LIMIT)
        for each in (process.stdin, process.stdout, process.stderr):
            if each:
                each.close()

    def raft(self, command, *args, given=None, env=None, config=True, program=BOX, **options):
        """Run a command to its end, and return its exit code, output and errors."""
        options.setdefault("stdin", subprocess.DEVNULL if given is None else subprocess.PIPE)
        settings = ["--config", self.config()] if config else []
        process = self.start([*program, *command.split(), *settings, *args], env, **options)
        output, errors = process.communicate(given, LIMIT)
        return process.returncode, output.decode(), errors.decode()

    def fails(self, *args, code=1, **options):
        """Run a command that must fail in the way each does, and return what it says."""
        exitCode, output, errors = self.raft(*args, **options)
        self.assertEqual((exitCode, output), (code, ""), errors)
        self.assertRegex(errors, r"\Araft: [^\n]+\n\Z")
        return errors


class TestRun(boxTestCase):

    def test_exit_code_and_both_streams_are_passed_on(self):
        self.assertEqual(self.raft("run", "echo out; echo err >&2; exit 3"), (3, "out\n", "err\n"))

    def test_words_reach_the_box_as_they_were_typed(self):
        words = ["a b", "$HOME", "it's", "*", "", "-x", "--json", "--", "back\\slash", "new\nline", "Grüße"]
        self.assertEqual(self.raft("run", "printf", "[%s]", *words),
                         (0, "".join(f"[{word}]" for word in words), ""))

    def test_command_can_follow_two_dashes(self):
        self.assertEqual(self.raft("run", "--", "echo", "--json"), (0, "--json\n", ""))

    def test_output_comes_while_the_command_runs(self):
        process = self.start([*BOX, "run", "--config", self.config(),
                              "echo first; while [ ! -e go ]; do sleep 0.1; done; echo second"])
        self.assertTrue(select.select([process.stdout], [], [], LIMIT)[0])
        self.assertEqual(os.read(process.stdout.fileno(), 100), b"first\n")
        put(f"{self.home}/go", "")
        self.assertEqual(process.communicate(timeout=LIMIT), (b"second\n", b""))

    def test_output_that_is_not_text_is_not_changed(self):
        process = self.start([*BOX, "run", "--config", self.config(), "printf 'a\\377\\000b'"])
        self.assertEqual(process.communicate(timeout=LIMIT)[0], b"a\xff\x00b")

    def interrupt(self, command, number=signal.SIGINT):
        process = self.start([*BOX, "run", "--config", self.config(), command])
        pid = int(waitFor(lambda: os.path.exists(f"{self.home}/pid") and get(f"{self.home}/pid"), "the command"))
        process.send_signal(number)
        _, errors = process.communicate(timeout=LIMIT)
        self.assertEqual(process.returncode, 128 + number)
        # Before it can be what the shell on the box says of the end of its commands.
        self.assertTrue(errors.endswith(b"raft: interrupted\n"), errors)
        waitFor(lambda: not isRunning(pid), "the command to end")

    def test_ctrl_c_ends_the_command_on_the_box(self):
        self.interrupt("sh -c 'echo $$ > pid; exec sleep 300'; echo more")

    def test_ctrl_c_ends_a_command_that_ignores_it(self):
        self.interrupt("trap '' INT; sh -c 'echo $$ > pid; exec sleep 300'")

    def test_being_told_to_end_ends_the_command_too(self):
        self.interrupt("sh -c 'echo $$ > pid; exec sleep 300'", signal.SIGTERM)

    LAST_WORDS = "trap 'echo saved; echo bad >&2; exit 3' INT TERM; echo started; sleep 300 & wait"

    def test_what_a_command_writes_as_it_is_ended_is_passed_on(self):
        for options, output, errors in (([], b"saved\n", b"bad\n"), (["--tty"], b"saved\r\nbad\r\n", b"")):
            for number in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(options, number=number):
                    process = self.start([*BOX, "run", "--config", self.config(), *options, self.LAST_WORDS])
                    self.assertIn(b"started", process.stdout.readline())
                    process.send_signal(number)
                    self.assertEqual(process.communicate(timeout=LIMIT), (output, errors + b"raft: interrupted\n"))
                    self.assertEqual(process.returncode, 128 + number)

    def test_what_it_writes_after_its_time_ran_out_is_in_the_json(self):
        code, output, _ = self.raft("run", "--json", "--timeout", "2", self.LAST_WORDS)
        result = json.loads(output)
        self.assertEqual((code, result["stdout"], result["stderr"]), (124, "started\nsaved\n", "bad\n"))

    def test_terminal_for_the_command(self):
        command = "test -t 0 && test -t 1 && test -t 2 && stty size; echo bad >&2; exit 3"
        self.assertEqual(self.raft("run", "--tty", command), (3, "24 80\r\nbad\r\n", ""))
        self.assertEqual(self.raft("run", command), (3, "", "bad\n"))
        person = terminal(self, [*BOX, "run", "--config", self.config(), "--tty", command], columns=91, rows=33)
        self.assertEqual(person.wait(), 3)
        person.expect(b"33 91")

    def test_command_ends_when_its_time_runs_out(self):
        self.assertIn("did not finish within 2", self.fails(
            "run", "--timeout", "2", "sh -c 'echo $$ > pid; exec sleep 300'", code=124))
        self.assertFalse(isRunning(int(get(f"{self.home}/pid"))))

    def test_command_ends_when_nobody_reads_its_output(self):
        process = self.start([*BOX, "run", "--config", self.config(), "sh -c 'echo $$ > pid; exec yes'"])
        process.stdout.read(10)
        process.stdout.close()
        self.assertEqual((process.wait(LIMIT), process.stderr.read()), (128 + signal.SIGPIPE, b""))
        self.assertFalse(isRunning(int(get(f"{self.home}/pid"))))

    def test_time_runs_out_when_nobody_reads_the_output(self):
        for options in ({}, {"stderr": subprocess.STDOUT}):
            with self.subTest(options):
                process = self.start([*BOX, "run", "--config", self.config(), "--timeout", "2",
                                      "sh -c 'echo $$ > pid; exec yes'"], **options)
                self.assertEqual(process.wait(LIMIT), 124)
                self.assertFalse(isRunning(int(get(f"{self.home}/pid"))))

    def test_command_ended_by_a_signal_is_a_failure(self):
        self.assertIn("was ended on the box", self.fails("run", "kill -9 0", code=255))

    def test_result_as_json(self):
        code, output, errors = self.raft("run", "--json", "echo out; echo err >&2; exit 3")
        self.assertEqual((code, json.loads(output), errors),
                         (3, {"ok": True, "exit_code": 3, "stdout": "out\n", "stderr": "err\n"}, ""))

    def test_error_as_json(self):
        self.server.stop()
        code, output, errors = self.raft("run", "--json", "true")
        result = json.loads(output)
        self.assertEqual((code, result["ok"], f"raft: {result['error']}\n"), (255, False, errors))

    def test_nothing_to_run(self):
        self.assertIn("no command", self.fails("run", code=255))

    def test_wrong_password_is_not_shown(self):
        self.device = {"consoles": [{"default": self.ssh(password="not-this-one")}]}
        self.assertIn("Authentication failed", self.fails("run", "true", code=255))
        _, _, log = self.raft("run", "--debug", "true")
        self.assertIn("Authentication failed", log)
        self.assertNotIn("not-this-one", log)

    def test_short_password_does_not_leave_gaps_in_other_words(self):
        self.device = {"consoles": [{"default": self.ssh(password="a")}]}
        self.assertIn("Authentication failed", self.fails("run", "true", code=255))

    def test_short_password_that_is_not_all_letters_is_hidden(self):
        self.device["other"] = {"password": "a$"}
        errors = self.fails("run", "--timeout", "1", ": --password 'a$' on; sleep 5", code=124)
        self.assertNotIn("a$", errors)

    def test_ssh_console_is_used_when_the_default_is_another(self):
        self.device = {"consoles": [{"default": {"type": "serial", "port": "/dev/none"}}, {"network": self.ssh()}]}
        self.assertEqual(self.raft("run", "echo yes"), (0, "yes\n", ""))

    def test_console_that_cannot_run_commands(self):
        self.device["consoles"].append({"line": {"type": "serial", "port": "/dev/none"}})
        self.assertIn("line is not an SSH console", self.fails("run", "--console", "line", "true", code=255))


class TestWhichBox(boxTestCase):

    def setUp(self):
        super().setUp()
        # Each device has a user name of its own, so the login tells which one was used.
        names = [f"{rack}/{slot}/{device}" for rack in ("rack1", "rack2") for slot in ("slot1", "slot2")
                 for device in ("dut", "other")]
        self.server = self.startServer(os.environ["PATH"], users=names)
        self.racks = {}
        for name in names:
            rack, slot, device = name.split("/")
            self.racks.setdefault(rack, {"name": rack}).setdefault(slot, {"name": f"{slot}-{rack}", "devices": []})[
                "devices"].append({device: {"consoles": [{"default": self.ssh(username=name)}]}})

    def used(self, *args, **options):
        code, _, errors = self.raft("run", *args, "true", config=False, **options)
        self.assertEqual((code, errors), (0, ""))
        return self.server.logins.pop()

    def test_first_slot_of_the_first_rack_unless_told(self):
        self.assertEqual(self.used("--config", self.config(**self.racks)), "rack1/slot1/dut")

    def test_options(self):
        path = self.config(**self.racks)
        for options, box in (("--rack rack2", "rack2/slot1/dut"), ("--rack rack2 --slot 2", "rack2/slot2/dut"),
                             ("--rack rack2 --slotName slot2-rack2 --device other", "rack2/slot2/other")):
            with self.subTest(options):
                self.assertEqual(self.used("--config", path, *options.split()), box)

    def test_environment(self):
        env = {"RAFT_CONFIG": self.config(**self.racks), "RAFT_RACK": "rack2", "RAFT_SLOT": "2", "RAFT_DEVICE": "other"}
        self.assertEqual(self.used(env=env), "rack2/slot2/other")
        self.assertEqual(self.used("--slotName", "slot1-rack2", env=env), "rack2/slot1/other")

    def test_configuration_on_standard_input(self):
        given = get(self.config(**self.racks)).encode()
        self.assertEqual(self.used("--config", "-", "--slot", "2", given=given), "rack1/slot2/dut")

    def test_configuration_by_file_descriptor(self):
        near, far = os.pipe()
        self.addCleanup(os.close, near)
        os.write(far, get(self.config(**self.racks)).encode())
        os.close(far)
        self.assertEqual(self.used("--config", f"/dev/fd/{near}", pass_fds=[near]), "rack1/slot1/dut")

    def test_box_that_is_not_there(self):
        path = self.config(**self.racks)
        for options, reason in (("--rack rack3", "there is no rack rack3 in the configuration: it has rack1, rack2"),
                                ("--slot 3", "rack rack1 has no slot 3: it has 2"),
                                ("--slot 0", "rack rack1 has no slot 0: it has 2"),
                                ("--slotName slot9", "there is no slot slot9 in the configuration: it has slot1-rack1, slot2-rack1"),
                                ("--device pi", "there is no device pi in the configuration: it has dut, other")):
            with self.subTest(options):
                self.assertEqual(self.fails("power on", "--config", path, *options.split(), config=False), f"raft: {reason}\n")

    def test_configuration_that_cannot_be_used(self):
        for content, reason in (("password: *hidden", "not valid YAML: see line 1"), ("", "holds no racks"),
                                ("rackConfig: {rack1: {name: rack1, slot1: {devices: 5}}}", "."),
                                ("rackConfig: {rack1: 5}", "not laid out")):
            with self.subTest(content):
                error = self.fails("power on", "--config", put(f"{self.here}/bad.yml", content), config=False)
                self.assertRegex(error, reason)
                self.assertNotIn("hidden", error)
        self.assertIn("No such file", self.fails("power on", "--config", "none.yml", config=False))
        self.assertIn("RAFT_CONFIG", self.fails("power on", config=False))

    def test_wrong_use(self):
        self.assertIn("invalid choice: 'sideways'", self.fails("power", "sideways", code=2))
        self.assertIn("unrecognized arguments: --sideways", self.fails("run", "--sideways", "ls", code=255))
        self.assertIn("RAFT_SLOT is not a number", self.fails("power on", env={"RAFT_SLOT": "two"}, code=2))

    def test_help(self):
        code, output, errors = self.raft("run", "--help", config=False)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("RAFT_SLOT_NAME", output)


class terminal:
    """A person at a terminal, who runs a command there."""

    def __init__(self, test, command, columns=100, rows=30, **options):
        self.near, self.far = pty.openpty()
        test.addCleanup(os.close, self.near)
        test.addCleanup(os.close, self.far)
        self.resize(columns, rows)
        self.before = termios.tcgetattr(self.near)
        self.seen = b""
        self.process = test.start([*WITH_TERMINAL, *command], **{
            "stdin": self.far, "stdout": self.far, "stderr": self.far, **options})

    def resize(self, columns, rows):
        fcntl.ioctl(self.far, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def type(self, keys):
        os.write(self.near, keys)

    def expect(self, text):
        """Read what is on the screen until the text has come."""
        deadline = time.monotonic() + LIMIT
        while text not in self.seen:
            if not select.select([self.near], [], [], max(0, deadline - time.monotonic()))[0]:
                raise AssertionError(f"{text!r} did not come after {self.seen!r}")
            self.seen += os.read(self.near, 65536)
        before, _, self.seen = self.seen.partition(text)
        return before

    def wait(self):
        """Return the exit code, once the terminal is seen to be as it was."""
        # Something must read what is left, or macOS holds the program up as it ends.
        while self.process.poll() is None:
            if select.select([self.near], [], [], 0.05)[0]:
                self.seen += os.read(self.near, 65536)
        assert termios.tcgetattr(self.near) == self.before, "the terminal was not restored"
        return self.process.returncode


class listener(tcpServer):
    """A Telnet console that says nothing, and may take nothing either."""

    def __init__(self, takes=True):
        self.takes = takes
        self.given = b""
        super().__init__()

    def handle(self, connection):
        with contextlib.suppress(OSError):
            while self.takes and (data := connection.recv(65536)):
                self.given += data


class TestConsole(boxTestCase):

    LEAVE = b"\x1d."

    def join(self, *args, command=BOX, **options):
        person = terminal(self, [*command, "console", "--config", self.config(), *args], **options)
        person.expect(b"To leave, press Ctrl-] then .")
        return person

    def test_keys_reach_the_shell_and_leaving_restores_the_terminal(self):
        person = self.join()
        person.type(b"echo $((6*7))\r")
        person.expect(b"42")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_ctrl_c_goes_to_the_box(self):
        person = self.join()
        person.type(b"sleep 300; echo $((6*7))\r")
        person.expect(b"\n")
        waitFor(lambda: b"sleep 300" in subprocess.run(["ps", "-ax", "-o", "args"], stdout=subprocess.PIPE,
                                                       timeout=LIMIT).stdout.splitlines(), "the command")
        person.type(b"\x03")
        person.type(b"echo $((7*7))\r")
        person.expect(b"49")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_size_and_its_changes_are_passed_on(self):
        person = self.join()
        person.type(b"stty size\r")
        person.expect(b"30 100")
        person.resize(132, 50)
        person.process.send_signal(signal.SIGWINCH)
        person.type(b"while [ \"$(stty size)\" != '50 132' ]; do sleep 0.1; done; echo $((6*7))\r")
        person.expect(b"42")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_key_that_leaves_can_be_sent(self):
        person = self.join()
        person.type(b"stty raw -echo; echo rea''dy; head -c 3 | od -An -tx1 | tr -d ' '\r")
        person.expect(b"ready")
        person.type(b"\x1d\x1d")
        person.type(b"\x1da")
        person.expect(b"1d1d61")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_key_with_nothing_after_it_is_sent_in_the_end(self):
        person = self.join()
        person.type(b"stty raw -echo; echo rea''dy; head -c 1 | od -An -tx1 | tr -d ' '\r")
        person.expect(b"ready")
        person.type(b"\x1d")
        person.expect(b"1d")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_console_that_the_box_ends(self):
        person = self.join()
        person.type(b"exit\r")
        self.assertEqual(person.wait(), 0)

    def test_lost_connection_is_a_failure(self):
        person = self.join()
        self.server.dropAll()
        self.assertEqual(person.wait(), 1)
        self.assertIn(b"raft: the connection to the box was lost", person.seen)

    def test_being_told_to_end_restores_the_terminal(self):
        person = self.join()
        person.type(b"echo $((6*7))\r")
        person.expect(b"42")
        person.process.terminate()
        self.assertEqual(person.wait(), 128 + signal.SIGTERM)

    def test_serial_console_by_its_name(self):
        near, far = pty.openpty()
        self.addCleanup(os.close, near)
        self.addCleanup(os.close, far)
        self.device["consoles"].append({"line": {"type": "serial", "port": os.ttyname(far)}})
        person = self.join("line")
        os.write(near, b"from the line")
        person.expect(b"from the line")
        person.type(b"\x03")
        self.assertTrue(select.select([near], [], [], LIMIT)[0])
        self.assertEqual(os.read(near, 10), b"\x03")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def line(self, **options):
        """Give the box a second console, which only listens."""
        line = listener(**options)
        self.addCleanup(line.stop)
        self.device["consoles"].append({"line": {"type": "telnet", "ip": "127.0.0.1", "port": line.port}})
        return line

    def test_what_is_typed_just_before_leaving_is_sent(self):
        line = self.line()
        person = self.join("line")
        person.type(b"hello\r" + self.LEAVE)
        self.assertEqual(person.wait(), 0)
        waitFor(lambda: b"hello\r" in line.given, "what was typed")

    def test_large_input_waits_for_a_slow_console(self):
        self.line(takes=False)
        process = self.start([*BOX, "console", "--config", self.config(), "line"], stdin=subprocess.PIPE)
        given, size = process.stdin.fileno(), 0
        os.set_blocking(given, False)
        while size < 60_000_000 and select.select([], [given], [], 5)[1]:
            size += os.write(given, bytes(65536))
        # What it holds, and what the system does on the way.
        self.assertLess(size, 30_000_000)
        process.terminate()
        self.assertEqual(process.wait(LIMIT), 128 + signal.SIGTERM)

    def test_leaving_a_console_that_takes_nothing_more(self):
        self.line(takes=False)
        person = self.join("line")
        flags = fcntl.fcntl(person.near, fcntl.F_GETFL)
        fcntl.fcntl(person.near, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        person.expect(b"\n")
        deadline = time.monotonic() + LIMIT
        # Until it says that it does not keep any more.
        while not select.select([person.near], [], [], 0)[0] and time.monotonic() < deadline:
            try:
                person.type(b"x" * 4000)
            except BlockingIOError:
                time.sleep(0.001)
        fcntl.fcntl(person.near, fcntl.F_SETFL, flags)
        person.expect(b"\a")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_input_from_a_pipe(self):
        code, output, errors = self.raft("console", given=b"echo $((6*7))\n")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("42", output)

    def test_person_at_a_terminal_who_pipes_the_configuration_in(self):
        path = self.config()
        person = terminal(self, ["sh", "-c", f"cat {path} | {' '.join(BOX)} console --config -"])
        person.expect(b"To leave, press Ctrl-] then .")
        person.type(b"echo $((6*7))\r")
        person.expect(b"42")
        person.type(self.LEAVE)
        self.assertEqual(person.wait(), 0)

    def test_console_that_is_not_there(self):
        self.assertIn("no console line: it has default", self.fails("console", "line"))
        self.device = {}
        self.assertIn("the box has no console", self.fails("console"))


class TestCopy(boxTestCase):

    def setUp(self):
        super().setUp()
        put(f"{self.here}/file", "content")

    def test_to_the_box_and_back(self):
        self.assertEqual(self.raft("copy", "file", ":there"), (0, "1 file copied\n", ""))
        self.assertEqual(get(f"{self.home}/there"), "content")
        self.assertEqual(self.raft("copy", f":{self.home}/there", "back"), (0, "1 file copied\n", ""))
        self.assertEqual(get(f"{self.here}/back"), "content")

    def test_colon_alone_is_the_home_folder(self):
        self.assertEqual(self.raft("copy", "file", ":")[0], 0)
        self.assertEqual(get(f"{self.home}/file"), "content")

    def test_changed_only(self):
        self.raft("copy", "file", ":there")
        self.assertEqual(self.raft("copy", "--changed-only", "file", ":there"), (0, "0 files copied\n", ""))

    def test_json(self):
        code, output, errors = self.raft("copy", "--json", "file", ":there")
        self.assertEqual((code, json.loads(output), errors), (0, {"ok": True, "files": ["./there"]}, ""))

    def test_failure(self):
        self.assertIn("none", self.fails("copy", ":none", "there"))
        for paths in (("file", "there"), (":file", ":there")):
            self.assertIn("must start with :", self.fails("copy", *paths))

    def test_progress_for_a_program(self):
        put(f"{self.here}/large", "x" * 5_000_000)
        os.mkdir(f"{self.home}/folder")
        put(f"{self.home}/folder/file", "content")
        started = time.monotonic()
        code, output, errors = self.raft("copy", "--progress", "large", ":there")
        lines = errors.splitlines()
        self.assertEqual((code, output, lines[-1]), (0, "1 file copied\n", "progress 5000000 5000000"))
        self.assertLess(len(lines), 3 + 5 * (time.monotonic() - started))
        for line in lines:
            self.assertRegex(line, r"\Aprogress \d+ 5000000\Z")
        self.assertEqual(self.raft("copy", "--progress", ":folder", "back"), (0, "1 file copied\n", "progress 7\n"))
        self.assertEqual(self.raft("copy", "--progress", "--changed-only", ":folder", "back"),
                         (0, "0 files copied\n", "progress 0\n"))

    def test_stopping_leaves_nothing_on_the_box(self):
        with open(f"{self.here}/large", "wb") as file:
            file.truncate(1 << 30)
        os.mkdir(f"{self.home}/new")
        for wait, numbers in enumerate(([signal.SIGINT], [signal.SIGTERM], [signal.SIGINT, signal.SIGTERM, signal.SIGINT])):
            process = self.start([*BOX, "copy", "--config", self.config(), "large", ":new/there"])
            waitFor(lambda: os.listdir(f"{self.home}/new"), "the copy to begin")
            time.sleep(wait / 10)
            for number in numbers:
                process.send_signal(number)
                time.sleep(0.1)
            self.assertEqual(process.communicate(timeout=LIMIT), (b"", b"raft: interrupted\n"))
            self.assertEqual((process.returncode, os.listdir(f"{self.home}/new")), (128 + numbers[0], []))

    def test_lost_connection_says_which_copy(self):
        put(f"{self.here}/large", "x" * 5_000_000)
        self.tool("tar", f"echo $$ > {self.home}/pid; exec sleep 300")
        process = self.start([*BOX, "copy", "--config", self.config(), "large", ":there"])
        pid = int(waitFor(lambda: os.path.exists(f"{self.home}/pid") and get(f"{self.home}/pid"), "the copy to begin"))
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        self.server.dropAll()
        self.assertEqual(process.communicate(timeout=LIMIT), (
            b"", b"raft: Failed to copy [large] to [there] - the SSH connection to 127.0.0.1 was lost\n"))

    def test_progress_is_shown_on_a_terminal(self):
        person = terminal(self, [*BOX, "copy", "--config", self.config(), "file", ":there"])
        self.assertEqual(person.wait(), 0)
        person.expect(b"100% of 0.0 MB")
        person.expect(b"1 file copied")


class TestPower(boxTestCase):

    def switch(self, **options):
        board = self.controller(**options)
        self.device["powerSwitch"] = {"type": "olimex", "ip": "127.0.0.1", "port": board.port, "relay": 2, "retryCount": 0}
        return board

    def test_on_and_off(self):
        board = self.switch()
        self.assertEqual(self.raft("power on"), (0, "", ""))
        code, output, errors = self.raft("power off", "--json")
        self.assertEqual((code, json.loads(output), errors), (0, {"ok": True, "power": "off"}, ""))
        self.assertEqual(board.said, ["REL2=1", "REL2=0"])

    def test_cycle(self):
        board = self.switch()
        self.assertEqual(self.raft("power cycle", "--wait", "0"), (0, "", ""))
        self.assertEqual(board.said, ["REL2=0", "REL2=1"])

    def test_cycle_turns_the_power_on_after_a_failure_to_turn_it_off(self):
        board = self.switch(fails=b"REL2=0")
        self.assertIn("could not be turned off", self.fails("power cycle", "--wait", "0"))
        self.assertEqual(board.said, ["REL2=0", "REL2=1"])

    def test_cycle_that_leaves_the_power_off_says_so(self):
        self.switch(fails=b"REL2=1")
        self.assertIn("may be off", self.fails("power cycle", "--wait", "0"))

    def test_cycle_that_is_interrupted_turns_the_power_on(self):
        board = self.switch()
        process = self.start([*BOX, "power", "cycle", "--config", self.config(), "--wait", "300"])
        waitFor(lambda: board.said, "the power to go off")
        time.sleep(0.5)
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.communicate(timeout=LIMIT), (b"", b"raft: interrupted\n"))
        self.assertEqual((process.returncode, board.said), (130, ["REL2=0", "REL2=1"]))

    def test_failure(self):
        self.switch().stop()
        self.assertIn("could not be turned on: ", self.fails("power on"))

    def test_box_with_no_power_switch(self):
        self.assertIn("no powerSwitch", self.fails("power off"))
        self.device["powerSwitch"] = {"type": "none"}
        self.assertIn("no powerSwitch", self.fails("power off"))
        self.device["powerSwitch"] = {"type": "steam"}
        self.assertIn("not known: steam", self.fails("power off"))


class TestKey(boxTestCase):

    def remote(self, keyMap="mine", **options):
        board = self.controller(**options)
        maps = [{"name": "mine", "codes": {"HOME": "IR1", "ARROW_UP": "IR2"}}]
        put(f"{self.here}/keys.yml", yaml.safe_dump({"remoteMaps": maps}, sort_keys=False))
        self.device["remoteController"] = {"type": "olimex", "ip": "127.0.0.1", "port": board.port, "map": keyMap,
                                           "config": "keys.yml"}
        return board

    def test_keys_in_order(self):
        board = self.remote()
        self.assertEqual(self.raft("key", "--delay", "0", "ARROW_UP", "home"), (0, "", ""))
        self.assertEqual(board.said, ["IR2", "IR1"])

    def test_nothing_is_sent_if_one_key_is_not_on_the_remote(self):
        board = self.remote()
        self.assertIn("has no key POWER: it has HOME, ARROW_UP", self.fails("key", "--delay", "0", "HOME", "POWER"))
        self.assertEqual(board.said, [])

    def test_failure_says_what_was_sent(self):
        self.remote(fails=b"IR2")
        code, output, errors = self.raft("key", "--json", "--delay", "0", "HOME", "ARROW_UP")
        result = json.loads(output)
        self.assertEqual((code, result["ok"], result["sent"]), (1, False, ["HOME"]))
        self.assertIn("key ARROW_UP could not be sent", errors)

    def test_remote_that_cannot_be_used(self):
        self.assertIn("no remoteController", self.fails("key", "HOME"))
        self.remote(keyMap="other")
        self.assertIn("no key map other", self.fails("key", "HOME"))
        self.device["remoteController"]["type"] = "skyProc"
        self.assertIn("not known: skyProc", self.fails("key", "HOME"))
        self.device["remoteController"]["config"] = "none.yml"
        self.assertIn("does not exist here: none.yml", self.fails("key", "HOME"))


class TestReboot(boxTestCase):

    def setUp(self):
        super().setUp()
        self.started("one")
        # In place of the files of Linux that tell one start from another.
        self.tool("cat", f'exec /bin/cat "{self.home}/started"')

    def started(self, name, time="7"):
        put(f"{self.home}/started.new", f"{name}\n1 (my (init) x) S {' '.join('0' * 18)} {time} 0 0\n")
        os.replace(f"{self.home}/started.new", f"{self.home}/started")

    def restartWhenAsked(self, name, time="7"):
        def restart():
            waitFor(lambda: os.path.exists(f"{self.home}/asked"), "the reboot")
            self.server.away = True
            self.server.dropAll()
            self.started(name, time)
            self.server.away = False

        thread = threading.Thread(target=restart, daemon=True)
        thread.start()
        self.addCleanup(thread.join, LIMIT)

    def test_waits_until_the_box_has_started_again(self):
        self.restartWhenAsked("two")
        code, output, errors = self.raft("reboot", "--json")
        self.assertEqual((code, json.loads(output)["ok"], errors), (0, True, ""))

    def test_container_that_starts_again_on_the_same_kernel(self):
        self.restartWhenAsked("one", time="8")
        code, output, errors = self.raft("reboot")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("up again", output)

    def test_box_that_only_drops_the_connection_has_not_rebooted(self):
        self.restartWhenAsked("one")
        self.assertIn("had not gone down 3 seconds after", self.fails("reboot", "--timeout", "3"))

    def test_box_that_does_not_come_back(self):
        self.tool("reboot", f"touch {self.home}/asked")
        self.server.away = False

        def goAway():
            waitFor(lambda: os.path.exists(f"{self.home}/asked"), "the reboot")
            self.server.away = True
            self.server.dropAll()

        thread = threading.Thread(target=goAway, daemon=True)
        thread.start()
        self.addCleanup(thread.join, LIMIT)
        self.assertIn("was not back after 3 seconds", self.fails("reboot", "--timeout", "3"))

    def test_no_step_goes_past_the_time_limit(self):
        self.restartWhenAsked("two")
        # It is up again, and too slow to say so in time.
        self.tool("cat", f'[ ! -e {self.home}/asked ] || sleep 6; exec /bin/cat "{self.home}/started"')
        started = time.monotonic()
        self.assertIn("was not back after 3 seconds", self.fails("reboot", "--timeout", "3"))
        self.assertLess(time.monotonic() - started, 6)

    def test_request_that_hangs_ends_with_the_time_limit(self):
        self.tool("reboot", "exec sleep 20")
        started = time.monotonic()
        self.assertIn("had not gone down 2 seconds after", self.fails("reboot", "--timeout", "2"))
        self.assertLess(time.monotonic() - started, 10)

    def test_box_that_does_not_greet_in_time(self):
        def goSilent():
            waitFor(lambda: os.path.exists(f"{self.home}/asked"), "the reboot")
            self.server.silent = True
            self.server.dropAll()

        thread = threading.Thread(target=goSilent, daemon=True)
        thread.start()
        self.addCleanup(thread.join, LIMIT)
        started = time.monotonic()
        self.assertIn("was not back after 3 seconds", self.fails("reboot", "--timeout", "3"))
        self.assertLess(time.monotonic() - started, 6)

    def test_box_that_refuses(self):
        self.tool("reboot", "echo not allowed >&2; exit 1")
        self.assertIn("did not take the reboot: not allowed", self.fails("reboot"))

    def test_box_that_cannot_prove_it_is_not_rebooted(self):
        self.tool("cat", "exit 1")
        self.assertIn("was not rebooted", self.fails("reboot"))
        self.assertFalse(os.path.exists(f"{self.home}/asked"))


class TestRestart(boxTestCase):

    def test_service(self):
        self.assertEqual(self.raft("restart", "my app"), (0, "", ""))
        self.assertEqual(get(f"{self.home}/systemctl"), "restart -- my app\nis-failed --quiet -- my app\n")

    def test_failure(self):
        self.tool("systemctl", "echo no such unit >&2; exit 5")
        self.assertEqual(self.fails("restart", "app"), "raft: app could not be restarted: no such unit\n")
        self.tool("systemctl", "exit 0")
        self.assertIn("failed as soon as it started", self.fails("restart", "app"))

    def test_box_without_systemd(self):
        os.remove(f"{self.tools}/systemctl")
        self.server = self.startServer(self.tools)
        self.device = {"consoles": [{"default": self.ssh()}]}
        self.assertIn("the box has no systemd", self.fails("restart", "app"))


class TestXts(boxTestCase):
    """Each command does its work when it comes through xts."""

    def setUp(self):
        super().setUp()
        os.mkdir(f"{self.top}/user")
        self.xts("alias", "add", f"{ROOT}/xts/raft.xts", "--name", "raft")

    def environment(self, **more):
        return super().environment(HOME=f"{self.top}/user", XTS_NO_UPDATE_CHECK="1",
                                   **{"RAFT_PYTHON": sys.executable, **more})

    def xts(self, *args):
        process = self.start([XTS, *args])
        output, errors = process.communicate(timeout=LIMIT)
        self.assertEqual(process.returncode, 0, output + errors)
        return output.decode()

    def raft(self, *args, **options):
        return super().raft(*args, **{"program": [XTS, "raft"], **options})

    def test_file_is_valid(self):
        output = self.xts("validate", f"{ROOT}/xts/raft.xts")
        self.assertIn("Validation passed", output)
        self.assertNotIn("Warning", output)

    def test_help(self):
        self.assertIn("--timeout SECONDS", self.xts("raft", "help", "run"))

    def test_run(self):
        self.assertEqual(self.raft("run", "sh", "-c", "echo \"$1\"; echo err >&2; exit 3", "sh", "a  $b"),
                         (3, "a  $b\n", "err\n"))

    def test_progress_comes_as_the_copy_goes(self):
        put(f"{self.here}/large", "x" * 20_000_000)
        real = shutil.which("tar")
        self.tool("tar", f"while [ ! -e {self.home}/go ]; do sleep 0.1; done; exec {real} \"$@\"")
        process = self.start([XTS, "raft", "copy", "--config", self.config(), "--progress", "large", ":there"])
        # The box has not taken any of it to a file yet, and holds the rest back.
        self.assertRegex(process.stderr.readline(), rb"\Aprogress \d+ 20000000\n\Z")
        put(f"{self.home}/go", "")
        output, errors = process.communicate(timeout=LIMIT)
        self.assertEqual((process.returncode, output, errors.splitlines()[-1]),
                         (0, b"1 file copied\n", b"progress 20000000 20000000"))

    def test_run_with_the_configuration_on_standard_input(self):
        given = get(self.config()).encode()
        self.assertEqual(self.raft("run", "--config", "-", "echo", "yes", config=False, given=given), (0, "yes\n", ""))

    def test_ctrl_c_ends_a_command_on_the_box(self):
        person = terminal(self, [XTS, "raft", "run", "--config", self.config(), "sh -c 'echo $$ > pid; exec sleep 300'"])
        pid = int(waitFor(lambda: os.path.exists(f"{self.home}/pid") and get(f"{self.home}/pid"), "the command"))
        person.type(b"\x03")
        person.wait()
        waitFor(lambda: not isRunning(pid), "the command to end")

    def test_console(self):
        person = terminal(self, [XTS, "raft", "console", "--config", self.config()])
        person.expect(b"To leave, press Ctrl-] then .")
        person.type(b"stty size\r")
        person.expect(b"30 100")
        person.type(b"\x1d.")
        self.assertEqual(person.wait(), 0)

    def test_copy(self):
        put(f"{self.here}/a file", "content")
        self.assertEqual(self.raft("copy", "a file", ":there"), (0, "1 file copied\n", ""))
        self.assertEqual(get(f"{self.home}/there"), "content")

    def test_power(self):
        board = self.controller()
        self.device["powerSwitch"] = {"type": "olimex", "ip": "127.0.0.1", "port": board.port, "relay": 2}
        self.assertEqual(self.raft("power on"), (0, "", ""))
        self.assertEqual(self.raft("power off", "--yes"), (0, "", ""))
        self.assertEqual(self.raft("power cycle", "--yes", "--wait", "0"), (0, "", ""))
        self.assertEqual(board.said, ["REL2=1", "REL2=0", "REL2=0", "REL2=1"])

    def test_commands_that_disturb_the_box_ask_first(self):
        for command in ("power off", "power cycle", "reboot", "restart"):
            with self.subTest(command):
                code, output, errors = self.raft(command)
                self.assertNotEqual(code, 0)
                self.assertIn("is marked destructive", output + errors)

    def test_key(self):
        board = self.controller()
        self.device["remoteController"] = {"type": "olimex", "ip": "127.0.0.1", "port": board.port}
        self.assertEqual(self.raft("key", "--delay", "0", "HOME"), (0, "", ""))
        self.assertEqual(board.said, ["HOME"])

    def test_reboot(self):
        self.tool("cat", f'[ -e "{self.home}/asked" ]; echo $?; echo "1 (init) S {" ".join("0" * 19)}"')
        code, output, errors = self.raft("reboot", "--yes")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("up again", output)

    def test_restart(self):
        self.assertEqual(self.raft("restart", "--yes", "app"), (0, "", ""))
        self.assertIn("restart -- app\n", get(f"{self.home}/systemctl"))


class TestSetup(boxTestCase):
    """The Python environment is made where it is missing, here with stand-ins for Python and pip."""

    def setUp(self):
        super().setUp()
        self.clone = f"{self.top}/clone"
        for each in ("installation", "xts"):
            shutil.copytree(f"{ROOT}/{each}", f"{self.clone}/{each}", ignore=shutil.ignore_patterns("VENV"))
        self.pip("exit 0")
        self.tool("python3", f"""case "$1" in
            -c) exit 0;;
            -m) mkdir -p "$3/bin"; echo "PATH={self.tools}:$PATH" > "$3/bin/activate";;
            *) echo ran "$@";;
        esac""")

    def pip(self, script):
        self.tool("pip", f'echo "$@" >> {self.home}/pip; {script}')

    def setup(self, *args, program=("setup",)):
        return self.raft(program[0], *args, config=False, program=[f"{self.clone}/xts/raft.sh"],
                         env={"PATH": f"{self.tools}:{os.environ['PATH']}"})

    def test_environment_is_made(self):
        self.assertEqual(self.setup(), (0, "", ""))
        self.assertTrue(os.path.exists(f"{self.clone}/installation/VENV/bin/activate"))
        self.assertIn("requirements.txt", get(f"{self.home}/pip"))
        self.assertEqual(self.setup("--json"), (0, '{"ok": true}\n', ""))

    def test_failure(self):
        self.pip("echo no network >&2; exit 1")
        code, output, errors = self.setup("--json")
        self.assertEqual((code, json.loads(output)["ok"], errors), (1, False, "no network\n"))

    def test_python_that_is_too_old(self):
        for each in ("python3", "python3.13", "python3.12", "python3.11", "python3.10"):
            self.tool(each, "exit 1")
        code, output, _ = self.setup()
        self.assertEqual(code, 1)
        self.assertIn("too old", output)

    def test_command_without_the_environment_says_what_to_do(self):
        # -I -S: a Python with nothing installed.
        put(f"{self.tools}/bare", f'#!/bin/sh\nexec {sys.executable} -I -S "$@"\n', 0o755)
        error = self.fails("power on", program=[f"{ROOT}/xts/raft.sh"], env={"RAFT_PYTHON": f"{self.tools}/bare"})
        self.assertIn("run xts raft setup", error)


if __name__ == "__main__":
    unittest.main()
