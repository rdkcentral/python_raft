#!/usr/bin/env python3
#/* ******************************************************************************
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
#*   ** @brief : wrapper for sshConsole None
#*   **
#/* ******************************************************************************

import os
import paramiko
import secrets
import shlex
import socket
import threading
import time
from contextlib import suppress

from .consoleInterface import (commandResult, consoleError, consoleInterface, consoleOpenError,
                               consoleTimeoutError)
from .consoleStream import consoleStream
from .proxySocket import openProxySocket
from .sshCopy import sshCopy
from .steadyWork import steadyWork
from paramiko import SSHClient

# Seconds to wait for each step through a proxy, and for the box to open a terminal.
CONNECT_TIMEOUT = 30
# Seconds to wait for the box to end a command.
END_TIMEOUT = 15
# Seconds to wait for the box to say which process a command is, when it is to be ended.
START_TIMEOUT = 2
# Seconds without output after which no more is waited for, once a command has been ended.
QUIET_TIME = 2

# What Ctrl-D sends: a command that reads its terminal finds the end of the input.
END_OF_INPUT = b"\x04"

# Says which process the command is, and becomes it. The command is given as $0.
START_COMMAND = 'export RAFT_COMMAND={marker}; echo {marker} $$; exec "${{SHELL:-/bin/sh}}" -c "$0"'
# Asks the process $1 and all that it started to end, and makes them if they have not after 2
# seconds. They are found by their parents, and those whose parent has ended by the marker $2 in
# what they were started with: with dropbear their process group and session are its own too.
END_COMMAND = '''
all=" $1 "
marker=RAFT_COMMAND=$2
marked() {
    if printf 'a\\0b' | grep -q b; then
        grep -l "$marker" /proc/[0-9]*/environ
    else  # This grep stops at a zero byte, which read passes over.
        for each in /proc/[0-9]*/environ; do
            while line=; read -r line || [ "$line" ]; do
                case "$line" in *"$marker"*) echo "$each"; break;; esac
            done < "$each"
        done
    fi 2>/dev/null
}
parents() {
    if [ -r /proc/self/stat ]; then
        for each in /proc/[0-9]*/stat; do
            read -r line < "$each" && set -- ${line##*) } && echo "${line%% *} $2"
        done
    else
        ps -A -o pid= -o ppid=
    fi 2>/dev/null
}
find_more() {
    for each in $(marked); do
        each=${each#/proc/}
        each=${each%/environ}
        case "$all" in *" $each "*) ;; *) all="$all$each ";; esac
    done
    table=$(parents)
    more=1
    while [ "$more" ]; do
        more=
        while read -r child parent; do
            case "$all" in *" $child "*) continue;; esac
            case "$all" in *" $parent "*) all="$all$child "; more=1;; esac
        done <<END
$table
END
    done
}
alive() {
    for each in $all; do kill -0 "$each" 2>/dev/null && return 0; done
    return 1
}
for signal in INT TERM KILL; do
    find_more
    kill -$signal $all 2>/dev/null
    sleep 0.1 2>/dev/null  # Some boxes take only whole seconds.
    for second in 1 2; do
        alive || exit 0
        sleep 1
    done
done
! alive
'''


class _outputRefused(Exception):
    """What was given the output of a command raised an error."""


def _closeChannel(channel: paramiko.Channel) -> None:
    """Close a channel, also when its connection has gone and the box cannot be told."""
    with suppress(paramiko.SSHException, OSError, EOFError):
        channel.close()


class sshStream(consoleStream):
    """Raw bytes to and from a shell with a terminal, on its own SSH channel."""

    def __init__(self, log, channel: paramiko.Channel) -> None:
        super().__init__(log)
        self._channel = channel
        self._channel.settimeout(self.POLL_INTERVAL)

    def resize(self, columns: int, rows: int) -> None:
        """Tell the box the new size of the terminal.

        Args:
            columns (int): Width in characters.
            rows (int): Height in characters.

        Raises:
            OSError: The stream has ended or is closed.
        """
        try:
            self._channel.resize_pty(width=columns, height=rows)
        except (paramiko.SSHException, EOFError) as e:
            raise OSError(f"The console stream has ended - {e}") from e

    def _receive(self, wait: float) -> bytes:
        self._channel.settimeout(wait)
        return self._channel.recv(65536)

    def _send(self, data: bytes) -> int:
        return self._channel.send(data)

    def _release(self) -> None:
        _closeChannel(self._channel)


class sshConsole(consoleInterface):
    """sshConsole is a consoleInterface class to interface with SSH console sessions

    Args:
        address (str): IP address of the host to connect to.
        username (str): Username for logging into the host.
        password (str): Password for logging into the host.
        key (str, optional): Filepath of the private key to log in with.
        key_only (bool, optional): If True, that key is all the box is offered: no other key, from
            ~/.ssh or an SSH agent, and no password. The password then only unlocks the key file,
            if it needs one. Defaults to False.
        known_hosts (str, optional): Filepath of known_hosts file to use. A host whose key is not
            in it, or differs, is refused. Without one, any key is accepted.
        port (int, optional): SSH port of the host. Defaults to 22.
        prompt (str, optional): Prompt that waitForPrompt looks for.
        proxy (str, optional): SOCKS5 proxy to connect through, such as socks5h://127.0.0.1:1080.
    """

    def __init__(self, log, address, username, password, key=None, known_hosts=None, port=22, prompt=None, proxy=None,
                 key_only=False) -> None:
        super().__init__(log, prompt)
        self.address = address
        self.username = username
        self.password = password
        self.key = key
        self.key_only = key_only
        self.port = port
        self.known_hosts = known_hosts
        self.proxy = proxy
        self.console = SSHClient()
        policy = paramiko.RejectPolicy if known_hosts else paramiko.MissingHostKeyPolicy
        self.console.set_missing_host_key_policy(policy())
        self.buffer = []
        self.stdout = None
        self.type="ssh"
        self.shell = None
        self.full_output = ""
        self.is_open = False

    def open(self, raise_on_error: bool = False, timeout: float = None) -> bool:
        """Open the SSH session.

        Args:
            raise_on_error (bool): If True, raises consoleOpenError with the reason when the
                session cannot be opened. Defaults to False, which logs it.
            timeout (float): Time limit in seconds for each step: to connect, for the box to
                greet, and to log in. Defaults to the limits of the system and of paramiko.

        Returns:
            bool: True if the session opened, False otherwise.
        """
        try:
            options = {}
            if self.known_hosts:
                # Read at each open, so that a file changed since the last one counts.
                knownKeys = self.console.get_host_keys()
                knownKeys.clear()
                knownKeys.load(os.path.expanduser(self.known_hosts))
                options["transport_factory"] = self._transportForKnownKeys
            if self.proxy:
                options["sock"] = openProxySocket(self.proxy, self.address, self.port, timeout or CONNECT_TIMEOUT)
            if timeout is not None:
                options.update(timeout=timeout, banner_timeout=timeout, auth_timeout=timeout)

            # Prepare password (convert None to empty string for password-less auth)
            password = self.password or ''

            # Only use key-based auth if a key file is explicitly provided
            if self.key_only:
                if not self.key:
                    raise ValueError("key_only is set, and there is no key")
                self.console.connect(
                    self.address,
                    username=self.username,
                    passphrase=password,
                    key_filename=os.path.expanduser(self.key),
                    port=self.port,
                    look_for_keys=False,
                    allow_agent=False,
                    **options
                )
            elif self.key:
                self.console.connect(
                    self.address,
                    username=self.username,
                    password=password,
                    key_filename=os.path.expanduser(self.key),
                    port=self.port,
                    **options
                )
            else:
                # No key file - use password-only auth (disable automatic key discovery)
                self.console.connect(
                    self.address,
                    username=self.username,
                    password=password,
                    port=self.port,
                    look_for_keys=False,  # Don't try to use SSH keys from ~/.ssh
                    allow_agent=False,    # Don't try to use SSH agent
                    **options
                )

            # As other SSH clients do. Without it a copy to a dropbear server is many times slower.
            self.console.get_transport().sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            self.is_open = True
            return True
        except Exception as e:
            self.is_open = False
            if raise_on_error:
                self.console.close()
                reason = str(e) or type(e).__name__
                raise consoleOpenError(f"Failed to open SSH connection to {self.address} port {self.port} - {reason}") from e
            self.log.error(f"Failed to open SSH connection - {e}")
            return False

    def _transportForKnownKeys(self, sock, **options) -> paramiko.Transport:
        """Make a transport that asks the host for a key of a type known for it."""
        transport = paramiko.Transport(sock, **options)
        name = self.address if self.port == 22 else f"[{self.address}]:{self.port}"
        known = list(self.console.get_host_keys().lookup(name) or ())
        if "ssh-rsa" in known:
            # The same key, signed in the ways that current servers still allow. Without these
            # the host may offer another of its keys, which would look like a changed one.
            known += ["rsa-sha2-512", "rsa-sha2-256"]
        security = transport.get_security_options()
        security.key_types = sorted(security.key_types, key=lambda each: each not in known)
        return transport

    def _openTransport(self) -> paramiko.Transport:
        """Return the logged-in connection, opening it if there is none."""
        transport = self.console.get_transport()
        if transport is None or not transport.is_authenticated():
            self.open(raise_on_error=True)
            transport = self.console.get_transport()
        return transport

    def run(self, command: str, timeout: float = 60, on_output=None, end_command: bool = False,
            terminal: tuple = None) -> commandResult:
        """Run one command on its own channel and wait for it to end.

        The connection is opened if it is not open, and stays open. The command has nothing to
        read, and no terminal unless told. The interactive shell that write() uses is not touched.

        Args:
            command (str): Command to run.
            timeout (float): Time limit in seconds, or None for no limit. Defaults to 60.
            on_output (callable): Called with "stdout" or "stderr" and the bytes, as they come,
                from other threads than the caller's but one call at a time. The result then holds
                no output. If it raises, the wait is given up and run() raises the same.
            end_command (bool): If True, a command that is not waited for to its end, as when the
                time runs out or Ctrl-C is pressed, is ended on the box too, with all it started.
                What it still writes is passed on. That needs the connection. Defaults to False.
            terminal (tuple): Columns, rows and type of a terminal to give the command, such as
                (80, 24, "xterm"). Its output and errors then come as one, as output, with the
                line ends of a terminal. Defaults to none.

        Returns:
            commandResult: The exit code, output and errors of the command.

        Raises:
            consoleOpenError: The connection could not be opened.
            consoleTimeoutError: The command did not finish in time. It holds the output so far.
                Without end_command, the command may still be running on the box.
            consoleError: The connection was lost, or the box refused to run the command.
        """
        output = []
        outputLock = threading.Lock()
        marker = secrets.token_hex(16).encode() if end_command else None
        pid = None
        begun = threading.Event()  # The process is known, or will not be.
        ended = False
        endLock = threading.Lock()
        latest = time.monotonic()
        refusals = []

        def give(name, data):
            nonlocal latest
            with outputLock:
                try:
                    on_output(name, data)
                except Exception as e:
                    refusals.append(e)
                    raise _outputRefused() from e
            latest = time.monotonic()

        def take(data):
            nonlocal latest
            if data and on_output:
                give("stdout", data)
            elif data:
                output.append(data)
                latest = time.monotonic()

        def work(channel):
            nonlocal pid
            if terminal:
                channel.sendall(END_OF_INPUT)
            else:
                channel.shutdown_write()
            # What comes before the marker is from the files a shell reads as it starts.
            held = b""
            while data := channel.recv(65536):
                if marker and pid is None:
                    held += data
                    before, found, after = held.partition(marker + b" ")
                    number, complete, rest = after.partition(b"\n")
                    if not complete:
                        continue
                    pid, held, data = int(number), b"", before + rest
                    begun.set()
                take(data)
            take(held)

        def end():
            nonlocal ended
            with endLock:
                if pid and not ended:
                    ended = True
                    self._endCommand(command, pid, marker.decode())

        def stop(finished):
            if not begun.wait(START_TIMEOUT):
                self.log.error(f"[{command}] could not be ended on {self.address} - it has not said that it started")
                return
            end()
            # The last of its output may still be on its way.
            limit = time.monotonic() + END_TIMEOUT
            while not finished.wait(0.1) and time.monotonic() < min(limit, latest + QUIET_TIME):
                pass

        def text():
            return b"".join(output).decode("utf-8", errors="replace")

        sent = command
        if marker:
            sent = f"sh -c {shlex.quote(START_COMMAND.format(marker=marker.decode()))} {shlex.quote(command)}"
        self._openTransport()
        steady = steadyWork()

        def execute():
            try:
                return self._execute(sent, work, timeout, name=command, steady=steady, terminal=terminal,
                                     on_errors=on_output and (lambda data: give("stderr", data)),
                                     on_stop=stop if end_command else None)
            except BaseException:
                end()
                raise
            finally:
                begun.set()

        try:
            exitCode, _, errors = steady.do(execute, 1)
        except _outputRefused:
            raise refusals[0] from None
        except consoleTimeoutError as e:
            raise consoleTimeoutError(str(e), text(), e.stderr) from None
        return commandResult(exitCode, text(), errors)

    def _endCommand(self, command: str, pid: int, marker: str) -> None:
        """End a command that is running on the box. A failure is logged."""
        def wait(channel):
            channel.shutdown_write()
            channel.recv(1)  # The end of its output, of which it has none.

        reason = "it is still running"
        try:
            transport = self.console.get_transport()
            if transport is None or not transport.is_active():
                raise consoleError("the connection was lost")
            exitCode, _, _ = self._execute(f"sh -c {shlex.quote(END_COMMAND)} sh {pid} {marker}", wait, END_TIMEOUT)
            if exitCode == 0:
                return
        except consoleError as e:
            reason = str(e)
        self.log.error(f"[{command}] could not be ended on {self.address} - {reason}")

    def _execute(self, command: str | bytes, work, timeout: float, name: str = None, on_errors=None,
                 on_stop=None, steady: steadyWork = None, terminal: tuple = None) -> tuple:
        """Run a command on its own channel, and do some work with the channel meanwhile.

        Args:
            command (str|bytes): Command to run.
            work (callable): Given the channel. It writes the input of the command and reads its
                output, until that ends.
            timeout (float): Time limit in seconds, or None for no limit.
            name (str): What to call the command in messages. Defaults to the command.
            on_errors (callable): Called with the bytes of the errors as they come, on another
                thread, in place of returning them. What it raises is raised here.
            on_stop (callable): Called when the time runs out or the work is told to stop, on
                another thread and before the channel is closed. It is given an event, which is
                set when all output has been read.
            steady (steadyWork): What can tell this to stop.
            terminal (tuple): Columns, rows and type of a terminal for the command, or None.

        Returns:
            tuple: The exit code, what the work returned, and the errors of the command.

        Raises:
            consoleOpenError, consoleTimeoutError, consoleError: As for run().
        """
        transport = self._openTransport()
        expired = threading.Event()
        finished = threading.Event()
        started = time.monotonic()
        errors = []
        failures = []
        name = name or command
        channel = timer = errorReader = None

        def text():
            return b"".join(errors).decode("utf-8", errors="replace")

        def readErrors():
            try:
                while data := channel.recv_stderr(65536):
                    (on_errors or errors.append)(data)
            except Exception as e:
                failures.append(e)
                _closeChannel(channel)

        def stop():
            try:
                if on_stop:
                    on_stop(finished)
            finally:
                # Ends every wait below, including the one for the box to accept the command.
                _closeChannel(channel)

        def expire():
            expired.set()
            stop()
            if steady:
                steady.lateWith(timedOut())

        def timedOut():
            return consoleTimeoutError(f"[{name}] did not finish within {timeout} seconds", stderr=text())

        try:
            channel = transport.open_session(timeout=timeout)
            if timeout is not None:
                timer = threading.Timer(max(0, started + timeout - time.monotonic()), expire)
                timer.daemon = True
                timer.start()
            if steady:
                steady.stopWith(stop)
            if terminal:
                columns, rows, kind = terminal
                channel.get_pty(kind, columns, rows)
            channel.exec_command(command)
            # Read beside the output: a command blocks when either one fills up.
            errorReader = threading.Thread(target=readErrors, daemon=True)
            errorReader.start()
            result = work(channel)
            errorReader.join()
            finished.set()
            if failures:
                raise failures[0]
            exitCode = channel.recv_exit_status()
            if exitCode == -1 and not channel.eof_received and not expired.is_set():
                raise consoleError(f"The SSH connection to {self.address} was lost while running [{name}]")
        except (paramiko.SSHException, OSError, EOFError) as e:
            late = timeout is not None and time.monotonic() >= started + timeout
            if not expired.is_set() and not late:
                raise consoleError(f"Failed to run [{name}] on {self.address} - {e}") from e
            expired.set()
        finally:
            finished.set()
            if steady:
                steady.stopWith(None)
            if timer:
                timer.cancel()
            if channel:
                _closeChannel(channel)
            if errorReader:
                errorReader.join()
        if expired.is_set():
            raise timedOut()
        return exitCode, result, text()

    def copy_to(self, local: str, remote: str, changed_only: bool = False, timeout: float = None,
                progress=None) -> list:
        """Copy a file or a folder to the box, over the connection of this console.

        The box needs a shell and tar, as BusyBox has, and no SFTP server. What it does with a
        destination that exists is in docs/modules/command_modules.md.

        Args:
            local (str): File or folder to copy.
            remote (str): What it is to be on the box, or, with "/" at the end, the folder to put
                it in. One that does not start with "/" is in the home folder.
            changed_only (bool): If True, a file with the same content, by its checksum, is not
                sent again. Defaults to False.
            timeout (float): Time limit in seconds. Defaults to no limit.
            progress (callable): Called, on another thread, with the bytes copied so far and
                the bytes in all. If it raises, the copy is given up.

        Returns:
            list: The paths on the box of the files that were sent.

        Raises:
            consoleOpenError: The connection could not be opened.
            consoleTimeoutError: The copy did not finish in time.
            consoleError: The copy failed. The message says why.
        """
        return sshCopy(self, timeout, progress, changed_only).send(local, remote)

    def copy_from(self, remote: str, local: str, changed_only: bool = False, timeout: float = None,
                  progress=None) -> list:
        """Copy a file or a folder from the box, over the connection of this console.

        Args:
            remote (str): File or folder on the box. One that does not start with "/" is in the
                home folder.
            local (str): What it is to be here, or, with "/" at the end, the folder to put it in.
            changed_only (bool): If True, a file with the same content, by its checksum, is not
                fetched again. Defaults to False.
            timeout (float): Time limit in seconds. Defaults to no limit.
            progress (callable): Called, on another thread, with the bytes copied so far and
                the bytes in all, which is None for a folder. If it raises, the copy is given up.

        Returns:
            list: The paths here of the files that were written.

        Raises:
            consoleOpenError, consoleTimeoutError, consoleError: As for copy_to().
        """
        return sshCopy(self, timeout, progress, changed_only).fetch(remote, local)

    def attach(self, columns: int = 80, rows: int = 24, term: str = "xterm") -> sshStream:
        """Open a shell with a terminal, as raw bytes, on its own channel.

        The connection is opened if it is not open, and stays open when the stream is closed. The
        interactive shell that write() uses is not touched.

        Args:
            columns (int): Width of the terminal. Defaults to 80.
            rows (int): Height of the terminal. Defaults to 24.
            term (str): Terminal type the box is told. Defaults to "xterm".

        Returns:
            sshStream: The stream. Close it when done.

        Raises:
            consoleOpenError: The connection or the shell could not be opened.
        """
        transport = self._openTransport()
        channel = None
        try:
            channel = transport.open_session(timeout=CONNECT_TIMEOUT)
            channel.get_pty(term, columns, rows)
            channel.invoke_shell()
        except (paramiko.SSHException, OSError, EOFError) as e:
            if channel:
                _closeChannel(channel)
            raise consoleOpenError(f"Failed to open a shell on {self.address} - {e}") from e
        return sshStream(self.log, channel)

    def close(self) -> bool:
        """Close the SSH session
        """
        try:
            self.console.close()
            self.is_open = False
            return True
        except Exception as e:
            self.log.error(f"Failed to close SSH connection - {e}")
            return False
    
    def read_until(self, value, timeout=10) -> str:
        """Read the console output until a specific message appears.

        Args:
            value (str): The message to wait for in the console.
            timeout (int): Time limit before timing out, in seconds. Defaults to 10.

        Returns:
            Str: The console output up to the specified value.

        """
        output = ""
        self.timeout = timeout
        end_time = time.time() + timeout
        
        while time.time() < end_time:
            if self.shell.recv_ready():
                output += self.shell.recv(4096).decode('utf-8')
                # Reset the timeout if new data is received
                end_time = time.time() + timeout

                # Check if the target value is in the current output
                if value in output:
                    break
            else:
                # Small delay to prevent busy waiting
                time.sleep(0.1)
        return output

    def read_all(self) -> str:
        """Retrieve the accumulated output in the console.

        Returns:
            Str: A single string containing all the accumulated output in the console.
        """
        return self.read()
    
    def write(self, message:list|str, lineFeed="\n", wait_for_prompt:bool=False) -> bool:
        """Write a message into the console.
        Optional: waits for prompt.

        Args:
            message (str): String to write into the console.
            lineFeed (str): Linefeed extension.
            wait_for_prompt (bool): If True, waits for the prompt before writing.

        Returns:
            bool: True if can successfully write to SSH console.
        """
        if self.shell is None:
            self.open()
            self.open_interactive_shell()
        if wait_for_prompt:
            if not self.waitForPrompt():
                return False
        if isinstance( message, str ):
            message = [message]
        try:
            for msg in message:
                msg += lineFeed
                self.shell.send(msg)
            return True
        except Exception as e:
            self.log.error(f"Failed to write to SSH console - {e}")
            return False
    
    def open_interactive_shell(self) -> None:
        """Open an interactive shell session."""
        # Open an interactive shell
        self.shell = self.console.invoke_shell()

        # Ensure the shell is ready
        while not self.shell.send_ready():
            time.sleep(1)

    def read(self, timeout=10) -> str:
        """Read the output from the shell with a timeout.

        Args:
            timeout (int): The maximum time to wait for in the message in seconds. Defaults to 10. 
        """
        output = ""
        
        # Set a timeout period
        end_time = time.time() + timeout
        
        while time.time() < end_time:
            if self.shell.recv_ready():
                output += self.shell.recv(4096).decode('utf-8')
                # Reset the timeout when new data arrives
                end_time = time.time() + timeout
            else:
                # Small delay to prevent busy waiting
                time.sleep(0.1)
        return output
    