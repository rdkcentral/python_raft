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
#*   ** @brief : Unit tests for attaching to a telnet console
#*   **
#/* ******************************************************************************

import importlib.util
import os
import queue
import select
import sys
import tempfile
import threading
import unittest
from contextlib import suppress
from unittest.mock import Mock, patch

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from framework.core.commandModules import telnetClass
from framework.core.commandModules.consoleInterface import consoleOpenError
from framework.core.commandModules.telnetClass import telnet, telnetDecoder
from tests.consoleTestServers import readUntil, socksServer, tcpServer

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
ECHO, TERMINAL_TYPE, WINDOW_SIZE = 1, 24, 31


class telnetServer(tcpServer):
    """Hands each connection to the test."""

    def __init__(self):
        self._made = queue.Queue()
        super().__init__()

    def handle(self, connection):
        # The test can be over, and the connection closed, before this runs.
        with suppress(OSError):
            connection.settimeout(10)
        self._made.put(connection)

    def connection(self):
        return self._made.get(timeout=10)


def receive(connection, count):
    data = b""
    while len(data) < count:
        more = connection.recv(count - len(data))
        if not more:
            raise AssertionError(f"The connection ended after {data!r}")
        data += more
    return data


class telnetTestCase(unittest.TestCase):

    telnet = telnet

    def setUp(self):
        self.server = telnetServer()
        self.addCleanup(self.server.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = folder.name + "/"

    def console(self, username=None, password=None, host="127.0.0.1", port=None, **options):
        console = self.telnet(Mock(), self.workspace, host, username, password, port or self.server.port, **options)
        self.addCleanup(console.sessionLogHand.close)
        self.addCleanup(lambda: console.tn and console.close())
        return console


class TestDecoder(unittest.TestCase):
    """telnetDecoder keeps telnet's commands away from the terminal."""

    def setUp(self):
        self.decoder = telnetDecoder()

    def test_doubled_255_is_one_byte(self):
        self.assertEqual(self.decoder.feed(bytes([65, IAC, IAC, 66])), (b"A\xffB", b""))

    def test_echo_is_agreed_to_once(self):
        offer = bytes([IAC, WILL, ECHO])
        self.assertEqual(self.decoder.feed(offer), (b"", bytes([IAC, DO, ECHO])))
        self.assertEqual(self.decoder.feed(offer), (b"", b""))

    def test_other_options_are_turned_down(self):
        asked = bytes([IAC, DO, WINDOW_SIZE, IAC, WILL, TERMINAL_TYPE])
        answer = bytes([IAC, WONT, WINDOW_SIZE, IAC, DONT, TERMINAL_TYPE])
        self.assertEqual(self.decoder.feed(asked), (b"", answer))

    def test_subnegotiation_is_dropped(self):
        # An escaped 255 followed by 240 is not the end.
        data = bytes([65, IAC, SB, TERMINAL_TYPE, IAC, IAC, SE, 1, IAC, SE, 66])
        self.assertEqual(self.decoder.feed(data), (b"AB", b""))

    def test_commands_split_between_reads(self):
        data = bytes([65, IAC, DO, WINDOW_SIZE, IAC, SB, TERMINAL_TYPE, 1, IAC, SE, IAC, IAC, 66])
        content, reply = b"", b""
        for byte in data:
            some, answer = self.decoder.feed(bytes([byte]))
            content += some
            reply += answer
        self.assertEqual((content, reply), (b"A\xffB", bytes([IAC, WONT, WINDOW_SIZE])))


class TestAttach(telnetTestCase):
    """attach() gives raw bytes to and from the connection."""

    def attach(self, console):
        stream = console.attach()
        self.addCleanup(stream.close)
        return stream, self.server.connection()

    def test_every_byte_passes_both_ways(self):
        stream, box = self.attach(self.console())
        everything = bytes(range(256))
        stream.write(everything)
        self.assertEqual(receive(box, 257), everything + b"\xff")
        box.sendall(everything + b"\xff")
        self.assertEqual(readUntil(stream, b"\xff"), everything)

    def test_negotiation_is_answered_and_not_shown(self):
        stream, box = self.attach(self.console())
        box.sendall(bytes([IAC, WILL, ECHO, IAC, DO, TERMINAL_TYPE]) + b"login: ")
        self.assertEqual(readUntil(stream, b"login: "), b"login: ")
        self.assertEqual(receive(box, 6), bytes([IAC, DO, ECHO, IAC, WONT, TERMINAL_TYPE]))

    def test_logging_in_is_left_to_the_person(self):
        stream, box = self.attach(self.console(username="root", password="secret"))
        box.sendall(b"login: ")
        self.assertEqual(readUntil(stream, b"login: "), b"login: ")

    def test_read_with_nothing_to_come_times_out(self):
        stream, _ = self.attach(self.console())
        with self.assertRaises(TimeoutError):
            stream.read(0.05)

    def test_read_is_empty_once_the_box_hangs_up(self):
        stream, box = self.attach(self.console())
        box.sendall(b"bye")
        box.close()
        self.assertEqual(stream.read(10), b"bye")
        self.assertEqual(stream.read(10), b"")

    def test_close_ends_a_read_that_waits(self):
        stream, _ = self.attach(self.console())
        ended = threading.Event()
        threading.Thread(target=lambda: stream.read() or ended.set(), daemon=True).start()
        stream.close()
        self.assertTrue(ended.wait(5))

    def test_close_ends_the_connection_attach_made(self):
        console = self.console()
        stream, box = self.attach(console)
        stream.close()
        self.assertEqual(box.recv(1), b"")
        self.assertFalse(console.is_open)

    def test_close_keeps_a_connection_that_was_open(self):
        console = self.console()
        console.open()
        stream, box = self.attach(console)
        stream.close()
        console.write("still here")
        self.assertEqual(receive(box, 12), b"still here\r\n")

    def test_starts_with_what_an_open_console_has_not_read(self):
        console = self.console()
        console.open()
        box = self.server.connection()
        box.sendall(b"prompt> and more")
        seen = console.read_until("prompt> ").encode()
        stream = console.attach()
        self.addCleanup(stream.close)
        while len(seen) < 16:
            seen += stream.read(10)
        self.assertEqual(seen, b"prompt> and more")


class TestOpen(telnetTestCase):
    """open() raises the reason only where it is asked to."""

    def closedPort(self):
        self.server.stop()
        return self.server.port

    def test_refused_connection_raises_the_reason(self):
        with self.assertRaisesRegex(consoleOpenError, "refused"):
            self.console(port=self.closedPort()).open(raise_on_error=True)

    def test_box_that_hangs_up_before_the_login(self):
        console = self.console(username="root", password="secret")
        threading.Thread(target=lambda: self.server.connection().close(), daemon=True).start()
        with self.assertRaises(consoleOpenError):
            console.open(raise_on_error=True)

    def test_attach_raises_the_reason(self):
        with self.assertRaisesRegex(consoleOpenError, "refused"):
            self.console(port=self.closedPort()).attach()

    def test_failure_to_connect_leaves_it_closed(self):
        console = self.console()
        with patch.object(telnetClass.telnetlib, "Telnet", side_effect=TimeoutError):
            self.assertFalse(console.open())
            self.assertFalse(console.is_open)
            self.assertFalse(console.write("x"))
        console.close()

    def test_failure_after_an_earlier_connection_leaves_it_closed(self):
        console = self.console()
        console.open()
        with patch.object(telnetClass.telnetlib, "Telnet", side_effect=TimeoutError):
            console.open()
        self.assertFalse(console.is_open)

    def test_write_uses_the_connection_that_connect_made(self):
        console = self.console()
        self.assertTrue(console.connect())
        console.write("hello")
        self.assertEqual(receive(self.server.connection(), 7), b"hello\r\n")
        console.disconnect()
        self.assertFalse(console.is_open)

    def test_password_is_not_logged(self):
        console = self.console(username="root", password="secret")

        def box():
            connection = self.server.connection()
            connection.sendall(b"login: ")
            receive(connection, 6)
            connection.sendall(b"Password: ")

        threading.Thread(target=box, daemon=True).start()
        self.assertTrue(console.open())
        self.assertNotIn("secret", str(console.log.mock_calls))

    def test_login_answers_both_prompts(self):
        console = self.console(username="root", password="secret")
        said = []

        def box():
            connection = self.server.connection()
            connection.sendall(b"login: ")
            said.append(receive(connection, 6))
            connection.sendall(b"Password: ")
            said.append(receive(connection, 8))

        thread = threading.Thread(target=box, daemon=True)
        thread.start()
        self.assertTrue(console.open(raise_on_error=True))
        thread.join(10)
        self.assertEqual(said, [b"root\r\n", b"secret\r\n"])


class TestWithoutTelnetlib(telnetTestCase):
    """The replacement used where Python has no telnetlib, from 3.13."""

    def setUp(self):
        super().setUp()
        name = "framework.core.commandModules.telnetClassWithoutTelnetlib"
        spec = importlib.util.spec_from_file_location(name, telnetClass.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"telnetlib": None}):
            spec.loader.exec_module(module)
        self.telnet = module.telnet
        self.session = self.console()
        self.session.open()
        self.box = self.server.connection()

    def test_read_until_answers_negotiation_and_does_not_show_it(self):
        self.box.sendall(bytes([IAC, DO, WINDOW_SIZE, IAC, WILL, ECHO]) + b"login: ")
        self.assertEqual(self.session.read_until("login: "), "login: ")
        self.assertEqual(receive(self.box, 6), bytes([IAC, WONT, WINDOW_SIZE, IAC, DO, ECHO]))

    def test_other_reads_do_not_show_negotiation(self):
        for read in (self.session.read_all, self.session.read_very_eager, self.session.read_some):
            with self.subTest(read.__name__):
                self.box.sendall(bytes([IAC, DO, WINDOW_SIZE]) + b"hello")
                select.select([self.session.tn.sock], [], [], 10)
                self.assertEqual(read(), "hello")

    def test_read_until_times_out_after_an_eager_read(self):
        self.assertEqual(self.session.read_very_eager(), "")
        result = queue.Queue()
        threading.Thread(target=lambda: result.put(self.session.read_until("x", timeout=0.2)), daemon=True).start()
        self.assertEqual(result.get(timeout=5), "")

    def test_read_until_waits_longer_than_the_connection_did(self):
        self.session.tn.sock.settimeout(0.05)
        threading.Timer(0.3, self.box.sendall, [b"late> "]).start()
        self.assertEqual(self.session.read_until("> ", timeout=5), "late> ")

    def test_attach(self):
        stream = self.session.attach()
        self.addCleanup(stream.close)
        self.box.sendall(bytes([IAC, DO, WINDOW_SIZE]) + b"hello")
        self.assertEqual(readUntil(stream, b"hello"), b"hello")


class TestProxy(telnetTestCase):
    """The connection goes through a SOCKS5 proxy."""

    def setUp(self):
        super().setUp()
        self.proxy = socksServer()
        self.addCleanup(self.proxy.stop)

    def test_host_name_is_looked_up_by_the_proxy(self):
        console = self.console(host="box.invalid", proxy=f"socks5h://127.0.0.1:{self.proxy.port}")
        console.open(raise_on_error=True)
        self.server.connection().sendall(b"hello> ")
        self.assertEqual(console.read_until("> "), "hello> ")
        self.assertEqual(self.proxy.asked, [("box.invalid", self.server.port)])

    def test_proxy_password_is_not_logged_or_raised(self):
        self.proxy.stop()
        console = self.console(proxy=f"socks5h://me:hidden@127.0.0.1:{self.proxy.port}")
        with self.assertRaises(consoleOpenError) as caught:
            console.open(raise_on_error=True)
        with self.assertRaises(OSError) as raised:
            console.open()
        self.assertNotIn("hidden", f"{caught.exception} {raised.exception} {console.log.mock_calls}")

    def test_attach(self):
        console = self.console(host="box.invalid", proxy=f"socks5h://127.0.0.1:{self.proxy.port}")
        stream = console.attach()
        self.addCleanup(stream.close)
        self.server.connection().sendall(b"hello")
        self.assertEqual(readUntil(stream, b"hello"), b"hello")


if __name__ == "__main__":
    unittest.main()
