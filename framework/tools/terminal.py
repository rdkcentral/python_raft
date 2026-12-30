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
#*   ** @addtogroup  : tools
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : joins a terminal, or what is piped in, to the console of a box
#*   **
#/* ******************************************************************************

import os
import queue
import select
import signal
import termios
import threading
import time
import tty
from contextlib import suppress

LEAVE_HELP = "Ctrl-] then ."
LEAVE_START = b"\x1d"  # Ctrl-]
LEAVE_END = b"."
# Seconds to wait for the key after Ctrl-], before it is sent on.
LEAVE_WAIT = 1
# When what was piped in has all been sent: seconds to wait for the first answer, and after each.
FIRST_ANSWER = 10
# Bytes to hold for a console that takes them slowly.
HOLD = 1 << 20
# Seconds to wait for it to take the last of them, when the person leaves.
LAST_WAIT = 2
SILENCE = 2


def writeAll(descriptor: int, data: bytes) -> None:
    """Write all the bytes to a file descriptor."""
    while data:
        data = data[os.write(descriptor, data):]


class leaveKeys:
    """Finds the keys that leave the console among those typed."""

    def __init__(self) -> None:
        self.waiting = False

    def feed(self, typed: bytes) -> tuple:
        """Take what was typed.

        Args:
            typed (bytes): Bytes from the terminal.

        Returns:
            tuple: The bytes to send to the box, and whether to leave after that.
        """
        send = b""
        for each in (typed[i:i + 1] for i in range(len(typed))):
            if not self.waiting:
                self.waiting = each == LEAVE_START
                send += b"" if self.waiting else each
            elif each == LEAVE_END:
                return send, True
            else:
                self.waiting = False
                # Pressed twice, it goes to the box once.
                send += LEAVE_START if each == LEAVE_START else LEAVE_START + each
        return send, False

    def giveUp(self) -> bytes:
        """Return what was kept back, when nothing followed it."""
        self.waiting = False
        return LEAVE_START


class consoleTerminal:
    """Passes bytes between a console stream and this side, until either one ends.

    Args:
        stream (consoleStream): The stream, which is closed at the end.
        keys (int): File descriptor to read what is typed from.
        screen (int): File descriptor to write to.
        greet (callable): Called once a terminal is ready for keys.
    """

    def __init__(self, stream, keys: int, screen: int, greet) -> None:
        self._stream = stream
        self._keys = keys
        self._screen = screen
        self._greet = greet
        self._ended = threading.Event()
        self._heard = 0
        self._full = False
        self._toSend = queue.Queue()
        self._held = 0  # Bytes in the queue, and in the write under way.
        self._holding = threading.Lock()
        # Wakes the wait for keys, when the size changes or the console ends.
        self._wakeUp, self._wake = os.pipe()
        os.set_blocking(self._wake, False)

    def join(self) -> bool:
        """Pass bytes until the console ends, or the person or the input leaves it.

        A terminal is made raw meanwhile, so that each key, Ctrl-C too, goes to the box.

        Returns:
            bool: True if this side left, False if the console ended.
        """
        try:
            return self._fromTerminal() if os.isatty(self._keys) else self._fromPipe()
        finally:
            self._stream.close()

    def _start(self) -> None:
        threading.Thread(target=self._show, daemon=True).start()
        # On its own thread, as a line held up by flow control must not stop the person leaving.
        threading.Thread(target=self._send, daemon=True).start()

    def _show(self) -> None:
        try:
            while data := self._stream.read():
                self._heard = time.monotonic()
                writeAll(self._screen, data)
        except OSError:
            pass  # Nobody is looking any more.
        self._ended.set()
        self._wakeWait()

    def _send(self) -> None:
        with suppress(OSError):  # The end of the console is seen by _show.
            while True:
                data = self._toSend.get()
                self._stream.write(data)
                self._hold(-len(data))

    def _hold(self, change: int) -> None:
        with self._holding:
            self._held += change

    def _put(self, data: bytes) -> None:
        self._hold(len(data))
        self._toSend.put(data)

    def _putTyped(self, data: bytes) -> None:
        """Send what was typed, or drop it with a bell as a full terminal does.

        Waiting for room instead would keep the keys that leave from being seen.
        """
        if self._held < HOLD:
            self._full = False
            self._put(data)
        elif not self._full:
            self._full = True
            if select.select([], [self._screen], [], 0)[1]:
                writeAll(self._screen, b"\a")

    def _sendRest(self) -> None:
        """Wait a little for the console to take what is held."""
        end = time.monotonic() + LAST_WAIT
        while self._held and time.monotonic() < end and not self._ended.wait(0.01):
            pass

    def _wakeWait(self, *_) -> None:
        with suppress(OSError):  # Full: it is awake already.
            os.write(self._wake, b"x")

    def _wait(self, timeout: float = None) -> tuple:
        """Wait for keys. Returns whether there are some, and whether something else happened."""
        ready = select.select([self._keys, self._wakeUp], [], [], timeout)[0]
        if self._wakeUp in ready:
            os.read(self._wakeUp, 1024)
        return self._keys in ready, self._wakeUp in ready

    def _fromTerminal(self) -> bool:
        leave = leaveKeys()
        before = termios.tcgetattr(self._keys)
        resized = signal.signal(signal.SIGWINCH, self._wakeWait)
        try:
            tty.setraw(self._keys, termios.TCSANOW)
            self._greet()
            self._start()
            while not self._ended.is_set():
                typed, woken = self._wait(LEAVE_WAIT if leave.waiting else None)
                if woken:
                    with suppress(OSError):
                        self._stream.resize(*os.get_terminal_size(self._keys))
                if typed:
                    data = os.read(self._keys, 65536)
                    if not data:
                        return True  # The terminal was closed.
                    send, left = leave.feed(data)
                    if send:
                        self._putTyped(send)
                    if left:
                        self._sendRest()
                        return True
                elif not woken:
                    self._putTyped(leave.giveUp())
            return False
        finally:
            termios.tcsetattr(self._keys, termios.TCSANOW, before)
            signal.signal(signal.SIGWINCH, resized)

    def _fromPipe(self) -> bool:
        given = time.monotonic()
        self._start()
        while not self._ended.is_set():
            typed, _ = self._wait()
            if typed:
                data = os.read(self._keys, 65536)
                if not data:
                    break
                given = time.monotonic()
                self._put(data)
                # The rest stays with whoever sends it until there is room.
                while self._held >= HOLD and not self._ended.wait(0.05):
                    pass
        while self._held and not self._ended.wait(0.05):
            pass
        sent = time.monotonic()
        while not self._ended.is_set():
            limit = max(self._heard, sent) + SILENCE if self._heard > given else sent + FIRST_ANSWER
            left = limit - time.monotonic()
            if left <= 0:
                return True
            self._ended.wait(left)
        return False
