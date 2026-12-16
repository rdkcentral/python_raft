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
#*   ** @addtogroup  : core.powerModules
#*   **
#*   ** @brief : power a target with commands run on the host (type: command)
#*   **
#*   ** For targets switched by a host command rather than a networked switch:
#*   ** a container or VM test target, or a relay driven by a site script.
#*   **
#*   **   powerSwitch:
#*   **     type: "command"
#*   **     onCommand:  "./emulator.sh up"      # required
#*   **     offCommand: "./emulator.sh down"    # required
#*   **     cwd: "/path/to/run/from"     # optional, default: current directory
#*   **     timeout: 600                 # optional, seconds per command
#*   **
#*   ** The commands come from the rack configuration. Each is split into
#*   ** arguments with shell quoting rules (shlex) and run directly, with no
#*   ** shell: pipes, redirection, `&&` and variables are not interpreted.
#*   ** A command that needs them names its shell, e.g.
#*   **     onCommand: "sh -c './emulator.sh up && ./wait_for_boot.sh'"
#*   ** A command may also be given as a list of arguments.
#*   **
#*   ** The keys are not `on:` / `off:`: YAML 1.1 reads those bare words as
#*   ** booleans.
#*   **
#/* ******************************************************************************
import os
import shlex
import subprocess
import time

_WINDOWS = os.name == "nt"


class powerCommand():

    DEFAULT_TIMEOUT = 600

    def __init__(self, log, onCommand=None, offCommand=None, cwd=None, timeout=None, **kwargs):
        """
        Initialise the command power module.

        Args:
            log: The log module.
            onCommand (str or list): host command that powers the target on.
            offCommand (str or list): host command that powers the target off.
            cwd (str, optional): directory the commands run from.
            timeout (int, optional): seconds each command may take.

        Raises:
            ValueError: if `onCommand` or `offCommand` is missing or empty.
        """
        self.log = log
        missing = [name for name, value in (("onCommand", onCommand), ("offCommand", offCommand)) if not value]
        if missing:
            raise ValueError("powerSwitch type 'command' needs: {}".format(", ".join(missing)))
        self.on = onCommand
        self.off = offCommand
        self.cwd = cwd
        self.timeout = int(timeout) if timeout else self.DEFAULT_TIMEOUT
        self.log.info("powerCommand(on=[{}], off=[{}])".format(self.on, self.off))

    @staticmethod
    def _argv(command):
        """The argument list for a command given as a string or a list."""
        if isinstance(command, (list, tuple)):
            return [str(arg) for arg in command]
        if _WINDOWS:
            # Windows takes a command line string; CreateProcess splits it.
            return command
        return shlex.split(command)

    def _run(self, verb, command):
        """Run one command; True when it exits 0."""
        self.log.info("powerCommand().{}: {}".format(verb, command))
        try:
            argv = self._argv(command)
            if not argv:
                raise ValueError("empty command")
            result = subprocess.run(argv, cwd=self.cwd,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=self.timeout, text=True)
        except subprocess.TimeoutExpired as error:
            self.log.error("powerCommand().{}: timed out after {}s: {}".format(verb, self.timeout, command))
            if error.output:
                self.log.error(error.output if isinstance(error.output, str) else error.output.decode(errors="replace"))
            return False
        except (OSError, ValueError) as error:
            self.log.error("powerCommand().{}: could not run [{}]: {}".format(verb, command, error))
            return False
        if result.returncode != 0:
            self.log.error("powerCommand().{}: exit {}: {}".format(verb, result.returncode, command))
            if result.stdout:
                self.log.error(result.stdout)
            return False
        return True

    def powerOn(self):
        """
        Run the `onCommand` command.

        Returns:
            bool: True if the command exited 0.
        """
        return self._run("powerOn", self.on)

    def powerOff(self):
        """
        Run the `offCommand` command.

        Returns:
            bool: True if the command exited 0.
        """
        return self._run("powerOff", self.off)

    def reboot(self):
        """
        Power off, then on.

        Returns:
            bool: True if both commands exited 0.
        """
        if self.powerOff() != True:
            self.log.error(" Power Failed off")
            return False
        time.sleep(1)
        result = self.powerOn()
        if result != True:
            self.log.error(" Power Failed on")
        return result
