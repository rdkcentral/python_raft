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
#*   ** @brief : servers on 127.0.0.1 for the console tests
#*   **
#/* ******************************************************************************

import fcntl
import os
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import paramiko

USERNAME = "tester"
PASSWORD = "secret"
# Gives a program the terminal on its standard input as its own, so that Ctrl-C reaches it.
WITH_TERMINAL = [sys.executable, "-S", "-c", "import fcntl, os, sys, termios; "
                 "fcntl.ioctl(0, termios.TIOCSCTTY, 0); os.execvp(sys.argv[1], sys.argv[1:])"]


def letCtrlCIn():
    """Let Ctrl-C raise in the tests of a module, and end the programs they start.

    A shell turns it off for what it runs in the background, and programs take that over.
    """
    unittest.addModuleCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))


def pressCtrlC():
    signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)


@contextmanager
def interruptedMessage(session, number: int):
    """Press Ctrl-C when half of a message to the box has gone, the one with this number."""
    connection = session.console.get_transport().packetizer
    write = connection.write_all
    left = number

    def writeHalves(data):
        nonlocal left
        left -= 1
        write(data[:20])
        if left == 0:
            pressCtrlC()
        write(data[20:])

    with patch.object(connection, "write_all", writeHalves):
        yield
    if left > 0:
        raise AssertionError(f"The message did not come: {left} more were to come before it")


def readUntil(stream, marker: bytes, timeout: float = 10) -> bytes:
    """Read a console stream until the marker has come. Raises TimeoutError if it does not."""
    data = b""
    while marker not in data:
        more = stream.read(timeout)
        if not more:
            raise AssertionError(f"The stream ended after {data!r}")
        data += more
    return data


class tcpServer:
    """Accepts connections on a free port and gives each to handle(), on its own thread."""

    def __init__(self):
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._connections = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            self._connections.append(connection)
            threading.Thread(target=self.handle, args=(connection,), daemon=True).start()

    def handle(self, connection):
        raise NotImplementedError

    def stop(self):
        # Closing alone does not end an accept that is waiting on Linux.
        for each in (self._listener, *self._connections):
            try:
                each.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            each.close()


class socksServer(tcpServer):
    """A SOCKS5 proxy (RFC 1928) which finds every host at 127.0.0.1."""

    def __init__(self, login=None, refuse=False):
        self.login = login
        self.refuse = refuse
        self.asked = []
        super().__init__()

    def handle(self, connection):
        with connection, connection.makefile("rb") as given:
            given.read(given.read(2)[1])
            connection.sendall(bytes([5, 2 if self.login else 0]))
            if self.login:
                given.read(1)
                login = tuple(given.read(given.read(1)[0]).decode() for _ in range(2))
                connection.sendall(bytes([1, login != self.login]))
                if login != self.login:
                    return
            kind = given.read(4)[3]
            host = given.read(given.read(1)[0]).decode() if kind == 3 else socket.inet_ntoa(given.read(4))
            port = struct.unpack(">H", given.read(2))[0]
            self.asked.append((host, port))
            connection.sendall(bytes([5, 5 if self.refuse else 0, 0, 1]) + bytes(6))
            if self.refuse:
                return
            with socket.create_connection(("127.0.0.1", port)) as box:
                back = threading.Thread(target=self._pass, args=(box, connection), daemon=True)
                back.start()
                self._pass(connection, box)
                back.join()

    @staticmethod
    def _pass(source, target):
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        for each in (source, target):
            try:
                each.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class sshTransport(paramiko.Transport):
    """Counts the messages it has sent."""

    def __init__(self, *args, **options):
        self.sent = 0
        self.sentMore = threading.Condition()
        super().__init__(*args, **options)

    def _send_message(self, data):
        super()._send_message(data)
        with self.sentMore:
            self.sent += 1
            self.sentMore.notify_all()


class sshSession(paramiko.ServerInterface):
    """Runs commands and shells for real, as this user."""

    def __init__(self, stopping, home, path, users, logins, keys=()):
        self._stopping = stopping
        self._home = home
        self._path = path
        self._users = users
        self._logins = logins
        self._keys = keys
        self._sizes = {}
        self._kinds = {}
        self._terminals = {}

    def check_auth_password(self, username, password):
        good = username in self._users and password == PASSWORD and not self._keys
        if good:
            self._logins.append(username)
        return paramiko.AUTH_SUCCESSFUL if good else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        good = username in self._users and key in self._keys
        if good:
            self._logins.append(username)
        return paramiko.AUTH_SUCCESSFUL if good else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "publickey" if self._keys else "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        if command == b"never answer":
            self._stopping.wait()
        if command == b"refuse":
            return False
        threading.Thread(target=self._run, args=(channel, command, channel.get_transport().sent), daemon=True).start()
        return True

    def _run(self, channel, command, sent):
        # Nothing from the command may overtake the answer to the request for it.
        transport = channel.get_transport()
        with transport.sentMore:
            transport.sentMore.wait_for(lambda: transport.sent > sent, 10)
        if command == b"drop the connection":
            channel.recv(1)  # The end of the input, so that the client is past sending.
            channel.get_transport().close()
            return
        environment = {**os.environ, "PATH": self._path} if self._path else None
        if channel.get_id() in self._sizes:
            environment = {**(environment or os.environ), "TERM": self._kinds[channel.get_id()]}
            self._runInTerminal(channel, ["/bin/sh", "-c", command], cwd=self._home, env=environment)
            return
        try:
            process = subprocess.Popen(["/bin/sh", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, cwd=self._home, env=environment, start_new_session=True)
        except FileNotFoundError:
            return  # The test is over, and its home folder gone.
        threading.Thread(target=self._give, args=(process, channel), daemon=True).start()
        errors = threading.Thread(target=self._send, daemon=True,
                                  args=(process, process.stderr, channel.sendall_stderr))
        errors.start()
        self._send(process, process.stdout, channel.sendall)
        errors.join()
        code = process.wait()
        process.stdout.close()
        process.stderr.close()
        try:
            if code >= 0:
                channel.send_exit_status(code)
            channel.shutdown_write()
            channel.close()
        except (paramiko.SSHException, OSError, EOFError):
            pass  # The client has gone.

    @staticmethod
    def _give(process, channel):
        try:
            while given := channel.recv(65536):
                process.stdin.write(given)
                process.stdin.flush()
        except OSError:
            pass  # The command ended without reading it all.
        try:
            process.stdin.close()
        except OSError:
            pass

    @staticmethod
    def _send(process, source, send):
        try:
            while data := source.read1(65536):
                send(data)
        except (OSError, EOFError):
            process.kill()

    def check_channel_pty_request(self, channel, term, width, height, *_):
        self._sizes[channel.get_id()] = (width, height)
        self._kinds[channel.get_id()] = os.fsdecode(term)
        return True

    def check_channel_window_change_request(self, channel, width, height, *_):
        self._resize(self._terminals[channel.get_id()], width, height)
        return True

    @staticmethod
    def _resize(terminal, width, height):
        fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))

    def check_channel_shell_request(self, channel):
        self._runInTerminal(channel, ["sh"])
        return True

    def _runInTerminal(self, channel, command, **options):
        near, far = os.openpty()
        self._terminals[channel.get_id()] = near
        self._resize(near, *self._sizes[channel.get_id()])
        process = subprocess.Popen([*WITH_TERMINAL, *command], stdin=far, stdout=far, stderr=far, start_new_session=True, **options)
        os.close(far)
        threading.Thread(target=self._fromTerminal, args=(near, channel, process), daemon=True).start()
        threading.Thread(target=self._toTerminal, args=(near, channel, process), daemon=True).start()

    @staticmethod
    def _fromTerminal(near, channel, process):
        try:
            while data := os.read(near, 65536):
                # macOS shows a Ctrl-D, which ends the input. A box with Linux does not.
                channel.sendall(data.replace(b"^D\b\b", b""))
        except (OSError, EOFError):  # Linux reports the end of a terminal as an error.
            pass
        code = process.wait()
        try:
            if code >= 0:
                channel.send_exit_status(code)
            channel.close()
        except (OSError, EOFError):
            pass  # The client has gone.

    @staticmethod
    def _toTerminal(near, channel, process):
        try:
            while data := channel.recv(65536):
                os.write(near, data)
        except OSError:
            pass
        process.kill()
        process.wait()
        os.close(near)


class sshServer(tcpServer):
    """An SSH server with the given host keys, and no SFTP.

    Args:
        home (str): Folder that commands start in.
        path (str): Folders to find programs in, as for a shell.
        users (list): Names that may log in. The names that did are in logins.
        keys (list): Keys that may log in, in place of the password.
    """

    def __init__(self, *hostKeys, home=None, path=None, users=(USERNAME,), keys=(), **options):
        self._hostKeys = hostKeys
        self._home = home
        self._path = path
        self._users = users
        self._keys = keys
        self.logins = []
        self._options = options
        self._stopping = threading.Event()
        self._transports = []
        super().__init__()

    def handle(self, connection):
        transport = sshTransport(connection, **self._options)
        self._transports.append(transport)
        for key in self._hostKeys:
            transport.add_server_key(key)
        try:
            transport.start_server(server=sshSession(self._stopping, self._home, self._path,
                                                      self._users, self.logins, self._keys))
        except (paramiko.SSHException, EOFError, OSError):
            pass  # A client that refuses the host key leaves here.

    def dropAll(self):
        """Close every connection, as a box that restarts does."""
        for transport in self._transports:
            transport.close()

    def stop(self):
        self._stopping.set()
        self.dropAll()
        super().stop()
