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
#*   ** @brief : work over a connection that a signal cannot break
#*   **
#/* ******************************************************************************

import threading
import time

# Seconds between looks for a signal while the work goes on.
WAKE_INTERVAL = 0.5


class workStopped(Exception):
    """The work was told to stop."""


class steadyWork:
    """Work over the connection to a box, done on another thread while the main one waits.

    A signal, such as that of Ctrl-C, raises in the main thread wherever that is. In the middle of
    a message to the box that breaks the encryption, and the connection can then not be used to end
    or remove what was begun. Here the main thread is never in one.
    """

    # Seconds that ending the work itself may take. All steps of it have shorter limits.
    STOP_LIMIT = 60

    def __init__(self) -> None:
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._stop = None
        self._late = None

    def do(self, work, limit: float):
        """Do the work, and return what it returns or raise what it raises.

        If the wait is interrupted, the work is told to stop, and what interrupted it is raised
        once it has. More interruptions change nothing.

        Args:
            work (callable): The work.
            limit (float): Seconds to wait for the work, from when what was running is stopped.
        """
        outcome = {}
        done = threading.Event()

        def doAll():
            try:
                outcome["result"] = work()
            except BaseException as e:
                outcome["error"] = e
            finally:
                done.set()

        try:
            threading.Thread(target=doAll, daemon=True).start()
            # Not in one wait: a system may give the signal to another thread, which wakes no one.
            while not done.wait(WAKE_INTERVAL):
                if self._late and time.monotonic() > self._late[1] + limit:
                    break
        except BaseException:
            self._stopAndWait(done, limit)
            raise
        if not done.is_set():
            raise self._late[0]
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    def _stopAndWait(self, done: threading.Event, limit: float) -> None:
        end = None
        over = threading.Event()
        stopper = threading.Thread(target=self._stopNow, args=(over,), daemon=True)
        while True:
            try:
                if stopper.ident is None:
                    stopper.start()
                over.wait(self.STOP_LIMIT)  # Not join(), which can say so too early after an interruption.
                end = end or time.monotonic() + limit
                done.wait(max(0, end - time.monotonic()))
                return
            except BaseException:
                pass  # Told again to stop, which it does already.

    def _stopNow(self, over: threading.Event) -> None:
        try:
            with self._lock:
                self._stopped.set()
                stop = self._stop
            if stop:
                stop()
        finally:
            over.set()

    def stopWith(self, stop) -> None:
        """Say how to stop what is done next, or None once it is over.

        Args:
            stop (callable): Called on another thread, at most once.

        Raises:
            workStopped: The work was told to stop already.
        """
        with self._lock:
            self._stop = stop
        if stop:
            self.check()

    def lateWith(self, error: Exception) -> None:
        """Say that the time has run out and what was running is stopped.

        The work then has as long as after an interruption. If it is not over by then, as when it
        waits for someone to take its output, the wait for it is given up with this error.
        """
        self._late = error, time.monotonic()

    def check(self) -> None:
        """Raise workStopped if the work was told to stop."""
        if self._stopped.is_set():
            raise workStopped("it was told to stop")
