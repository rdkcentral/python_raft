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
#*   ** @brief : Unit tests for building consoles from the rack configuration
#*   **
#/* ******************************************************************************

import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import paramiko
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, Encoding, PrivateFormat

sys.path.append(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from framework.core.deviceManager import consoleClass
from tests.consoleTestServers import PASSWORD, USERNAME, sshServer

PROXY = "socks5h://127.0.0.1:1080"


class TestConsoleConfig(unittest.TestCase):
    """consoleClass passes the settings of a console to its session."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = folder.name + "/"

    def session(self, **config):
        return consoleClass(Mock(), self.workspace, {"default": config}).session

    def serial(self, **config):
        near, far = os.openpty()
        self.addCleanup(os.close, near)
        self.addCleanup(os.close, far)
        session = self.session(type="serial", port=os.ttyname(far), **config)
        self.addCleanup(session.close)
        return session.serialCon

    def telnet(self, **config):
        session = self.session(type="telnet", ip="box", username="root", password="secret", **config)
        self.addCleanup(session.sessionLogHand.close)
        return session

    def test_ssh_proxy_and_known_hosts(self):
        session = self.session(type="ssh", ip="box", username="root", proxy=PROXY, known_hosts="hosts")
        self.assertEqual((session.proxy, session.known_hosts), (PROXY, "hosts"))

    def test_ssh_without_them(self):
        session = self.session(type="ssh", ip="box", username="root")
        self.assertEqual((session.proxy, session.known_hosts), (None, None))

    def test_ssh_key_logs_in_where_passwords_are_refused(self):
        key = paramiko.RSAKey.generate(2048)
        key.write_private_key_file(f"{self.workspace}id_box")
        server = sshServer(paramiko.RSAKey.generate(2048), keys=[key])
        self.addCleanup(server.stop)
        # So that no key of the person who runs this can log in, and "~" is this folder.
        with patch.dict(os.environ, HOME=self.workspace):
            os.environ.pop("SSH_AUTH_SOCK", None)
            for given, opens in ({"key": "~/id_box"}, True), ({"password": PASSWORD}, False):
                with self.subTest(given):
                    session = self.session(type="ssh", ip="127.0.0.1", port=server.port, username=USERNAME, **given)
                    self.addCleanup(session.close)
                    self.assertEqual(session.open(timeout=10), opens)

    def test_ssh_key_only_offers_nothing_else(self):
        good, other = (paramiko.RSAKey.generate(2048) for _ in range(2))
        os.mkdir(f"{self.workspace}.ssh")
        good.write_private_key_file(f"{self.workspace}.ssh/id_rsa")
        locked = Ed25519PrivateKey.generate().private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, BestAvailableEncryption(b"unlock"))
        with open(f"{self.workspace}locked", "wb") as file:
            file.write(locked)
        unlocked = paramiko.Ed25519Key.from_private_key_file(f"{self.workspace}locked", "unlock")
        other.write_private_key_file(f"{self.workspace}other")
        with patch.dict(os.environ, HOME=self.workspace):
            os.environ.pop("SSH_AUTH_SOCK", None)
            for keys, given, opens in (
                    ([good], {"key": "~/other"}, True),  # By the key in ~/.ssh.
                    ([good], {"key": "~/other", "key_only": False}, True),
                    ([good], {"key": "~/other", "key_only": True}, False),
                    ([unlocked], {"key": "~/locked", "key_only": True, "password": "unlock"}, True),
                    ([], {"key": "~/other", "password": PASSWORD}, True),
                    ([], {"key": "~/other", "key_only": True, "password": PASSWORD}, False),
                    ([good], {"key_only": True}, False)):
                with self.subTest(given, keys=len(keys)):
                    server = sshServer(paramiko.RSAKey.generate(2048), keys=keys)
                    self.addCleanup(server.stop)
                    session = self.session(type="ssh", ip="127.0.0.1", port=server.port, username=USERNAME, **given)
                    self.addCleanup(session.close)
                    self.assertEqual(session.open(timeout=10), opens, session.log.error.call_args)

    def test_telnet_proxy(self):
        self.assertEqual(self.telnet(proxy=PROXY).proxy, PROXY)

    def test_telnet_without_a_proxy(self):
        self.assertIsNone(self.telnet().proxy)

    def test_telnet_session_log_is_in_the_log_folder(self):
        self.assertEqual(self.telnet().sessionLogFile, self.workspace + "session.log")

    def test_telnet_keeps_what_a_serial_console_logged(self):
        with open(self.workspace + "session.log", "w", encoding="utf-8") as log:
            log.write("booting")
        self.telnet()
        with open(self.workspace + "session.log", encoding="utf-8") as log:
            self.assertEqual(log.read(), "booting")

    def test_serial_settings(self):
        port = self.serial(dataBits=7, parity="Odd", stopBits=2, flowControl="rtscts")
        self.assertEqual((port.bytesize, port.parity, port.stopbits, port.rtscts), (7, "O", 2, True))

    def test_serial_defaults(self):
        port = self.serial()
        settings = (port.baudrate, port.bytesize, port.parity, port.stopbits, port.xonxoff, port.rtscts)
        self.assertEqual(settings, (115200, 8, "N", 1, False, False))


if __name__ == "__main__":
    unittest.main()
