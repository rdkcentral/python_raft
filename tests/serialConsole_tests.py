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
#*   ** @brief : Unit tests for the settings of, and attaching to, a serial console
#*   **
#/* ******************************************************************************

import os
import sys
import tempfile
import threading
import tty
import unittest
from unittest.mock import Mock

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from framework.core.commandModules.consoleInterface import consoleOpenError
from framework.core.commandModules.serialClass import serialSession
from tests.consoleTestServers import readUntil


class serialTestCase(unittest.TestCase):

    def setUp(self):
        self.box, self.far = os.openpty()
        self.addCleanup(os.close, self.box)
        self.addCleanup(os.close, self.far)
        tty.setraw(self.far)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = folder.name + "/"

    def console(self, **options):
        console = serialSession(Mock(), self.workspace, os.ttyname(self.far), **options)
        self.addCleanup(console.close)
        return console

    def settings(self, **options):
        port = self.console(**options).serialCon
        return port.bytesize, port.parity, port.stopbits, port.xonxoff, port.rtscts, port.dsrdtr


class TestSettings(serialTestCase):
    """The line settings reach the port."""

    def test_defaults(self):
        self.assertEqual(self.settings(), (8, "N", 1, False, False, False))

    def test_all_given(self):
        settings = self.settings(dataBits=7, parity="Even", stopBits=2, flowControl="xonxoff")
        self.assertEqual(settings, (7, "E", 2, True, False, False))

    def test_hardware_flow_control(self):
        self.assertEqual(self.settings(flowControl="RTSCTS")[3:], (False, True, False))

    def test_value_that_is_not_known(self):
        with self.assertRaisesRegex(consoleOpenError, r"parity \[some\] is not one of: none, even"):
            self.console(parity="some")


class TestAttach(serialTestCase):
    """attach() gives raw bytes to and from the port."""

    def attach(self, console):
        stream = console.attach()
        self.addCleanup(stream.close)
        return stream

    def test_every_byte_passes_both_ways(self):
        stream = self.attach(self.console())
        everything = bytes(range(256))
        stream.write(everything)
        sent = b""
        while len(sent) < 256:
            sent += os.read(self.box, 256)
        self.assertEqual(sent, everything)
        os.write(self.box, everything)
        self.assertEqual(readUntil(stream, b"\xff"), everything)

    def test_read_with_nothing_to_come_times_out(self):
        with self.assertRaises(TimeoutError):
            self.attach(self.console()).read(0.05)

    def test_close_ends_a_read_that_waits(self):
        stream = self.attach(self.console())
        ended = threading.Event()
        threading.Thread(target=lambda: stream.read() or ended.set(), daemon=True).start()
        stream.close()
        self.assertTrue(ended.wait(5))

    def test_closing_the_console_ends_a_read_that_waits(self):
        console = self.console()
        stream = self.attach(console)
        ended = threading.Event()
        threading.Thread(target=lambda: stream.read() or ended.set(), daemon=True).start()
        console.close()
        self.assertTrue(ended.wait(5))

    def test_console_reads_as_before_after_the_stream_closes(self):
        console = self.console()
        console.open()
        self.attach(console).close()
        os.write(self.box, b"root# ")
        self.assertEqual(console.read_until("# "), "root# ")

    def test_closed_port_is_opened_and_closed_again(self):
        console = self.console()
        console.close()
        stream = self.attach(console)
        os.write(self.box, b"hello")
        readUntil(stream, b"hello")
        stream.close()
        self.assertFalse(console.serialCon.is_open)


class TestWrite(serialTestCase):
    """write() takes one line or a list of them."""

    def test_line(self):
        self.assertTrue(self.console().write("one"))
        self.assertEqual(os.read(self.box, 100), b"one\n")

    def test_list_of_lines(self):
        self.assertTrue(self.console().write(["one", "two"]))
        sent = b""
        while len(sent) < 8:
            sent += os.read(self.box, 100)
        self.assertEqual(sent, b"one\ntwo\n")


class TestOpen(serialTestCase):
    """A port that cannot be opened."""

    def test_reason_is_in_the_error(self):
        with self.assertRaisesRegex(consoleOpenError, "No such file"):
            serialSession(Mock(), self.workspace, "/dev/nowhere")

    def test_open_raises_when_asked(self):
        console = self.console()
        console.close()
        console.serialCon.port = "/dev/nowhere"
        with self.assertRaisesRegex(consoleOpenError, "No such file"):
            console.open(raise_on_error=True)

    def test_open_returns_false_by_default(self):
        console = self.console()
        console.close()
        console.serialCon.port = "/dev/nowhere"
        self.assertFalse(console.open())


if __name__ == "__main__":
    unittest.main()
