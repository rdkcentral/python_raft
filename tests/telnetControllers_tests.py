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
#*   ** @brief : Unit tests for the power switches and remotes worked over telnet
#*   **
#/* ******************************************************************************

import os
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from framework.core.powerModules.apcAos import powerApcAos
from framework.core.powerModules.olimex import powerOlimex
from framework.core.powerModules.SLP import powerSLP
from framework.core.remoteControllerModules.olimex import remoteOlimex
from framework.core.remoteControllerModules.skyProc import remoteSkyProc
from tests.consoleTestServers import tcpServer


class controller(tcpServer):
    """Answers each command, after a login if it is given prompts for one."""

    def __init__(self, answer, *prompts):
        self.answer = answer
        self.prompts = prompts
        self.ready = b""
        self.connections = 0
        self.said = []
        super().__init__()

    def handle(self, connection):
        self.connections += 1
        with connection, connection.makefile("rb") as given:
            for prompt in self.prompts:
                connection.sendall(prompt)
                self.said.append(given.readline().strip())
            connection.sendall(self.ready)
            for line in given:
                if line.strip():
                    self.said.append(line.strip())
                    connection.sendall(self.answer)


class TestControllers(unittest.TestCase):

    def setUp(self):
        # Anything written to the current folder shows up here.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)

    def box(self, answer, *prompts):
        box = controller(answer, *prompts)
        self.addCleanup(box.stop)
        return box

    def check(self, box, *said):
        self.assertEqual((box.said, box.connections), (list(said), 1))
        self.assertEqual(os.listdir(self.folder), [])

    def test_olimex_power(self):
        box = self.box(b"(OK)")
        self.assertTrue(powerOlimex(Mock(), "127.0.0.1", box.port, 2).powerOn())
        self.check(box, b"REL2=1")

    def test_olimex_power_reboot_turns_it_on_again(self):
        box = self.box(b"(OK)")
        self.assertTrue(powerOlimex(Mock(), "127.0.0.1", box.port, 2).reboot())
        self.assertEqual(box.said, [b"REL2=0", b"REL2=1"])

    def test_slp_power(self):
        box = self.box(b"Command successful\r\n", b"Username: ", b"Password: ")
        self.assertTrue(powerSLP(Mock(), "127.0.0.1", "admin", "secret", "A1", box.port).powerOff())
        self.check(box, b"admin", b"secret", b"OFF A1")

    def test_apc_power_fails_when_the_switch_refuses(self):
        for answer, result in ((b"E000: Success\r\napc>", True), (b"E102: Parameter Error\r\napc>", False)):
            with self.subTest(answer):
                box = self.box(answer, b"User Name :", b"Password  :")
                switch = powerApcAos(Mock(), "127.0.0.1", "admin", "secret", box.port, 3)
                box.ready = b"\r\napc>"
                self.assertEqual(switch.powerOn(), result)
                self.check(box, b"admin", b"secret", b"olOn 3")

    def test_olimex_remote(self):
        box = self.box(b"(OK)")
        remote = remoteOlimex(Mock(logPath=self.folder + "/"), {"ip": "127.0.0.1", "port": box.port})
        self.assertTrue(remote.sendKey("KEY", repeat=1, delay=0))
        self.check(box, b"KEY")

    def test_sky_proc_remote(self):
        box = self.box(b"(OK)")
        self.assertTrue(remoteSkyProc(Mock(), {"ip": "127.0.0.1", "port": box.port}).command("KEY"))
        self.check(box, b"KEY")


if __name__ == "__main__":
    unittest.main()
