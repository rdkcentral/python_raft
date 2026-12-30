#!/usr/bin/env python3
#/* *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2023 RDK Management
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
#*   ** @addtogroup  : core.commandModules
#*   ** @date        : 20/11/2021
#*   **
#*   ** @brief : wrapper for telnet
#*   **
#*
#* ******************************************************************************

try:
    import telnetlib
except ModuleNotFoundError:
    # telnetlib was removed in Python 3.13, provide a minimal compatibility layer
    import socket
    import time

    class Telnet:
        def __init__(self, host=None, port=23, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.sock = None
            self.decoder = telnetDecoder()
            if host:
                self.open(host, port, timeout)

        def open(self, host, port=23, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
            self.host = host
            self.port = port
            self.decoder = telnetDecoder()
            self.sock = socket.create_connection((host, port), timeout)

        def close(self):
            if self.sock:
                self.sock.close()
                self.sock = None

        def write(self, buffer):
            if self.sock:
                self.sock.sendall(buffer.replace(b'\xff', b'\xff\xff'))

        def _receive(self, timeout):
            """
            Read once from the socket, and answer telnet's own commands.
            Returns None at the end, and b'' if only commands came.
            Raises OSError if nothing came within the timeout: 0 does not wait.
            """
            before = self.sock.gettimeout()
            self.sock.settimeout(timeout)
            try:
                data = self.sock.recv(1024)
            finally:
                self.sock.settimeout(before)
            if not data:
                return None
            content, reply = self.decoder.feed(data)
            if reply:
                self.sock.sendall(reply)
            return content

        def read_until(self, match, timeout=None):
            if not self.sock:
                return b''

            buffer = b''
            deadline = None if timeout is None else time.monotonic() + timeout
            wait = self.sock.gettimeout()
            while match not in buffer:
                if deadline is not None:
                    wait = max(0, deadline - time.monotonic())
                try:
                    data = self._receive(wait)
                except OSError:
                    break
                if data is None:
                    break
                buffer += data
            return buffer

        def read_all(self):
            if not self.sock:
                return b''
            buffer = b''
            try:
                while (data := self._receive(self.sock.gettimeout())) is not None:
                    buffer += data
            except OSError:
                pass
            return buffer

        def read_very_eager(self):
            """
            Read all data available on the socket without blocking.
            This is a minimal approximation of telnetlib.Telnet.read_very_eager().
            """
            if not self.sock:
                return b''

            buffer = b''
            try:
                while (data := self._receive(0)) is not None:
                    buffer += data
            except BlockingIOError:
                # No more data available without blocking.
                pass
            return buffer

        def read_eager(self):
            """
            Read any data available on the socket without significant blocking.
            For this compatibility shim, delegate to read_very_eager().
            """
            return self.read_very_eager()

        def read_some(self):
            """
            Read at least some data if available, without blocking if none is ready.
            Returns an empty bytes object if no data is immediately available.
            """
            if not self.sock:
                return b''

            try:
                return self._receive(0) or b''
            except BlockingIOError:
                return b''
    # Create a mock telnetlib module
    class telnetlib:
        Telnet = Telnet

import socket
from contextlib import suppress

from .consoleInterface import consoleInterface, consoleOpenError
from .consoleStream import consoleStream
from .proxySocket import openProxySocket

# Telnet commands and options (RFC 854, 857 and 858).
SE, SB, WILL, WONT, DO, DONT, IAC = 240, 250, 251, 252, 253, 254, 255
ECHO, SUPPRESS_GO_AHEAD = 1, 3


class telnetDecoder:
    """Separates telnet's own commands from the bytes meant for the terminal.

    Only echo and sending each character as it comes are agreed to, as a terminal needs both.
    """

    AGREED = (ECHO, SUPPRESS_GO_AHEAD)

    def __init__(self) -> None:
        self._command = None
        self._inSubnegotiation = False
        self._on = set()

    def feed(self, data: bytes) -> tuple[bytes, bytes]:
        """Take what was received, which may end part way through a command.

        Args:
            data (bytes): Bytes as received.

        Returns:
            tuple[bytes, bytes]: The bytes for the terminal, and the answer to send back.
        """
        if self._command is None and not self._inSubnegotiation and IAC not in data:
            return data, b""
        content, reply = bytearray(), bytearray()
        for byte in data:
            if self._command is None:
                if byte == IAC:
                    self._command = IAC
                elif not self._inSubnegotiation:
                    content.append(byte)
            elif self._command != IAC:
                reply += self._answer(self._command, byte)
                self._command = None
            elif byte in (WILL, WONT, DO, DONT) and not self._inSubnegotiation:
                self._command = byte
            else:
                self._command = None
                if byte == SB:
                    self._inSubnegotiation = True
                elif byte == SE:
                    self._inSubnegotiation = False
                elif byte == IAC and not self._inSubnegotiation:
                    content.append(IAC)
        return bytes(content), bytes(reply)

    def _answer(self, command: int, option: int) -> bytes:
        if command == DO:
            return bytes([IAC, WONT, option])
        if command == WILL and option not in self.AGREED:
            return bytes([IAC, DONT, option])
        # Only a change is answered: answering every one could go on for ever.
        if command == WILL and option not in self._on:
            self._on.add(option)
            return bytes([IAC, DO, option])
        if command == WONT and option in self._on:
            self._on.remove(option)
            return bytes([IAC, DONT, option])
        return b""


class telnetStream(consoleStream):
    """Raw bytes to and from a telnet connection, without telnet's own commands.

    Args:
        console (telnet): The console, which is connected.
        owned (bool): If True, closing the stream closes the console.
    """

    def __init__(self, console, owned: bool) -> None:
        super().__init__(console.log)
        self._console = console
        self._owned = owned
        self._socket = console.tn.sock
        self._timeoutBefore = self._socket.gettimeout()
        self._socket.settimeout(self.POLL_INTERVAL)
        # The replacement for telnetlib may have read half of a command.
        self._decoder = getattr(console.tn, "decoder", None) or telnetDecoder()
        self._replies = bytearray()
        self._held = b""
        # The standard library's telnetlib can hold more than the last read_until returned.
        if hasattr(console.tn, "read_very_lazy"):
            with suppress(EOFError):
                self._held = console.tn.read_very_lazy()
            self._decoder.feed(console.tn.iacseq)

    def _receive(self, wait: float) -> bytes:
        if self._held:
            data, self._held = self._held, b""
            return data
        self._sendReplies()
        self._socket.settimeout(wait)
        data = self._socket.recv(65536)
        if not data:
            return b""
        content, reply = self._decoder.feed(data)
        self._replies += reply
        self._sendReplies()
        if not content:
            raise TimeoutError()
        return content

    def _sendReplies(self) -> None:
        """Send the waiting answers, unless a write is under way: one must not split the other."""
        if self._replies and self._writeLock.acquire(blocking=False):
            try:
                # A lost connection is reported by the next read.
                with suppress(OSError):
                    while self._replies:
                        del self._replies[:self._socket.send(self._replies)]
            finally:
                self._writeLock.release()

    def _encode(self, data: bytes) -> bytes:
        return data.replace(b"\xff", b"\xff\xff")

    def _send(self, data: bytes) -> int:
        return self._socket.send(data)

    def _release(self) -> None:
        if self._owned:
            self._console.close()
        else:
            with suppress(OSError):
                self._socket.settimeout(self._timeoutBefore)


class telnet(consoleInterface):

    """telnet is a consoleInterface class to interface with telnet console sessions.

    Args:
        log (logModule): Log module to be used.
        workspacePath (str): Path of the tests workspace to create the session.log file. If it is
            empty, there is no file.
        host (str): IP address of the host to open a session with.
        username (str): Username to login to the session with.
        password (str): Password to login to the session with.
        port (int, optional): Listening telnet port on host. Defaults to 23.
        prompt (str, optional): Prompt that waitForPrompt looks for.
        username_prompt (str, optional): Prompt shown for entering the username.
        password_prompt (str, optional): Prompt shown for entering the password.
        proxy (str, optional): SOCKS5 proxy to connect through, such as socks5h://127.0.0.1:1080.
    """

    def __init__(self,log, workspacePath, host, username, password, port=23, prompt=None, username_prompt:str=None, password_prompt:str=None, proxy:str=None) -> None:
        super().__init__(log, prompt)
        self.tn = None
        self.username = username
        self.password = password
        self._usernamePrompt = username_prompt
        self._passwordPrompt = password_prompt
        self.proxy = proxy
        self.type="telnet"
        self.is_open = False

        try:
            xhost=host.split(':')
            if len(xhost)==2:
                self.host=xhost[0]
                self.port=xhost[1]
            else:
                raise Exception()
        except:
            self.host = host
            self.port = port
        self.sessionLogFile = None
        self.sessionLogHand = None
        if workspacePath:
            self.sessionLogFile = workspacePath + "session.log"
            try:
                # Appended to, as a serial console of the same test writes to the same file.
                self.sessionLogHand = open(self.sessionLogFile, "a+")
            except (OSError, IOError) as e:
                self.log.error('Failed to initiate session log file - %s' % e)

    def open(self, raise_on_error: bool = False) -> bool:
        """Open the telnet session.

        Args:
            raise_on_error (bool): If True, raises consoleOpenError with the reason when the
                session cannot be opened. Defaults to False.

        Returns:
            bool: True if session opened successfully.
        """
        prompts = {}
        if self._usernamePrompt:
            prompts["username_prompt"] = self._usernamePrompt
        if self._passwordPrompt:
            prompts["password_prompt"] = self._passwordPrompt
        return self.connect(**prompts, raise_on_error=raise_on_error)

    def close(self) -> bool:
        """Close the telnet session.
        """
        self.disconnect()

    def attach(self, columns: int = 80, rows: int = 24, term: str = "xterm") -> telnetStream:
        """Join the telnet connection as raw bytes, without telnet's own commands.

        A console that is not open is connected without logging in, which is left to whoever is
        attached, and is closed with the stream. One that is open stays open. While the stream is
        open it takes what is received, so the other read methods are not to be used.

        Args:
            columns (int): Not used: the size is not sent over telnet.
            rows (int): Not used.
            term (str): Not used.

        Returns:
            telnetStream: The stream. Close it when done.

        Raises:
            consoleOpenError: The connection could not be opened.
        """
        owned = self.tn is None or self.tn.sock is None
        if owned:
            try:
                self.tn = self._openConnection()
            except (OSError, ValueError) as e:
                raise self._openError(e) from e
            self.is_open = True
        return telnetStream(self, owned)

    def _openConnection(self):
        """Connect to the host, through the proxy if there is one."""
        if not self.proxy:
            return telnetlib.Telnet(self.host, self.port, self.timeout)
        connection = telnetlib.Telnet()
        connection.sock = openProxySocket(self.proxy, self.host, self.port, self.timeout)
        return connection

    def _openError(self, reason) -> consoleOpenError:
        return consoleOpenError(f"Failed to open telnet connection to {self.host} port {self.port} - {reason}")

    def connect(self, username_prompt = "login: ", password_prompt = "Password: ", raise_on_error: bool = False) -> bool:
        """Open the telnet session

        Args:
            username_prompt (str, optional): Expected prompt shown for entering the username.
            password_prompt (str, optional): Expected prompt shown for entering the password.
            raise_on_error (bool): If True, raises consoleOpenError with the reason when the
                session cannot be opened. Defaults to False.

        Returns:
            bool: True if session opened successfully.
        """
        self.tn = None
        self.is_open = False
        if raise_on_error:
            try:
                self.tn = self._openConnection()
                self.is_open = True
                if self._login(username_prompt, password_prompt):
                    return True
                reason = "it did not ask for the username and password"
            except (OSError, ValueError, EOFError) as e:
                reason = e
            self.disconnect()
            raise self._openError(reason)
        try :
            self.log.info("Host IP : [{}]".format(self.host))
            self.tn = self._openConnection()
        except socket.timeout:
            self.log.error("telnet.connect() socket.timeout")
            return False
        except socket.gaierror:
            self.log.error("telnet.connect() socket.gaierror")
            return False
        # Open even if the login below fails: a box that is logged in already asks for nothing.
        self.is_open = True
        return self._login(username_prompt, password_prompt)

    def _login(self, username_prompt: str, password_prompt: str) -> bool:
        """Answer the login prompts, if there is a username to give."""
        if self.username is None:
            return True
        self.log.info( "Username : [{}]".format( self.username))
        readData = self.read_until(username_prompt)
        if len(readData) == 0:
            return False
        username = self.username + '\r\n'
        self.tn.write(username.encode())
        if self.password is None:
            return True
        self.log.info("Sending the password")
        readData = self.read_until(password_prompt)
        if len(readData) == 0:
            return False
        password = self.password + '\r\n'
        self.tn.write(password.encode())
        return True

    def disconnect(self) -> bool:
        """Close the telnet session

        Returns:
            bool: True if session closed successfully.
        """
        if self.tn:
            self.tn.close()
        self.is_open = False
        return True

    def read_until(self,value: str, timeout: int = 10) -> str:
        """Read the console until a message appears.

        Args:
            value (str): The message to wait for in the console.
            timeout (int): Time limit before timing out, in seconds. Defaults to 10.

        Returns:
            str: Information displayed in the console up to the value entered.
        """
        self.timeout = timeout
        message = value.encode()
        result = self.tn.read_until(message,self.timeout)
        return result.decode()

    def read_all(self) -> str:
        """Read all readily available information displayed in the console.

        Returns:
            str: Information currently displayed in the console.
        """
        return self.read_eager()

    def write(self,message:list|str, lineFeed:str="\r\n", wait_for_prompt:bool=False) -> bool:
        """Write a message into the session console.
        Optional: waits for prompt.

        Args:
            message (list|str): String or list of strings to write to the console.
            lineFeed (str): Linefeed extension.
            wait_for_prompt (bool): If True, waits for the prompt before writing.

        Returns:
            bool: True when the message is successfully written to the console.
        """
        if not self.is_open:
            self.open()
            if not self.is_open:
                return False
        if wait_for_prompt:
            if not self.waitForPrompt():
                return False
        if isinstance( message, str ):
            message = [message]
        for msg in message:
            msg += lineFeed
            msg = msg.encode()
            try:
                self.tn.write(msg)
            except socket.error:
                self.log.error("telnet.write() socket.error")
                return False
        return True

    def read_eager(self) -> str:
        """Read all readily available information displayed in the console.

        Returns:
            str: Information currently displayed in the console.
        """
        result=self.tn.read_eager()
        return result.decode()

    def read_very_eager(self) -> str:
        """Read all readily available information displayed in the console, without blocking I/O.

        Returns:
            str: Information currently displayed in the console.
        """
        result=self.tn.read_very_eager()
        return result.decode()

    def read_some(self) -> str:
        """Read information displayed in the console until EOF hit.

        Returns:
            str: Information currently displayed in the console.
        """
        result=self.tn.read_some()
        return result.decode()
