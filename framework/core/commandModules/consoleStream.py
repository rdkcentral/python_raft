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
#*   ** @addtogroup  : core.commandModules
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : raw byte stream to a console
#*   **
#/* ******************************************************************************

import threading
import time
from abc import ABCMeta, abstractmethod


class consoleStream(metaclass=ABCMeta):
    """Raw bytes to and from a console, as returned by its attach().

    One thread may read while another writes, and any thread may close it.

    Args:
        log (logModule): Log module to be used.
    """

    # How often a waiting read or write looks whether the stream was closed, in seconds.
    POLL_INTERVAL = 0.2

    def __init__(self, log) -> None:
        self.log = log
        self._closed = False
        self._ended = False
        self._readLock = threading.Lock()
        self._writeLock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def read(self, timeout: float = None) -> bytes:
        """Wait for bytes from the console.

        Args:
            timeout (float, optional): Time limit in seconds. Defaults to no limit.

        Returns:
            bytes: What the console sent next. Empty once the stream has ended or is closed.

        Raises:
            TimeoutError: Nothing came within the timeout.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            wait = self.POLL_INTERVAL
            if deadline is not None:
                # A wait of 0 would turn a socket non-blocking for the writer too.
                wait = max(0.01, min(wait, deadline - time.monotonic()))
            with self._readLock:
                if self._closed or self._ended:
                    return b""
                try:
                    data = self._receive(wait)
                    self._ended = not data
                    return data
                except TimeoutError:
                    pass
                except OSError as e:
                    self._ended = True
                    self.log.error(f"The console stream ended - {e}")
                    return b""
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"Nothing came from the console within {timeout} seconds")

    def write(self, data: bytes) -> None:
        """Send all the bytes to the console, with nothing added.

        Args:
            data (bytes): Bytes to send.

        Raises:
            OSError: The stream has ended or is closed.
        """
        data = self._encode(bytes(data))
        with self._writeLock:
            while data:
                if self._closed:
                    raise OSError("The console stream is closed")
                try:
                    sent = self._send(data)
                except TimeoutError:
                    continue
                if not sent:
                    raise OSError("The console stream has ended")
                data = data[sent:]

    def resize(self, columns: int, rows: int) -> None:
        """Tell the console the size of the terminal. Only SSH carries one: others ignore it.

        Args:
            columns (int): Width in characters.
            rows (int): Height in characters.
        """

    def close(self) -> None:
        """Close the stream, which ends a read or write that is waiting.

        Only a serial write held up by flow control goes on until the line lets it.
        """
        self._closed = True
        with self._readLock:
            self._release()

    def _encode(self, data: bytes) -> bytes:
        """Change what is to be sent into what goes on the wire."""
        return data

    @abstractmethod
    def _receive(self, wait: float) -> bytes:
        """Return the next bytes, or none at the end. Raise TimeoutError if none come in time."""

    @abstractmethod
    def _send(self, data: bytes) -> int:
        """Send some of the bytes and return how many. Raise TimeoutError if none could go yet."""

    @abstractmethod
    def _release(self) -> None:
        """Give back what the stream holds. May be called more than once."""
