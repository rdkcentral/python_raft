#!/usr/bin/env python3
#** *****************************************************************************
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
#*   ** @brief : Automated unit tests for the command power module.
#*   **          Runs under `python3 -m unittest` -- no device/rack config
#*   **          required (the commands are local host commands).
#*   **          The module is loaded from its file, so these tests need
#*   **          only the standard library; the powerControlClass dispatch
#*   **          tests also need framework.core's dependencies and skip,
#*   **          saying so, when those are not installed.
#* ******************************************************************************

import importlib.util
import logging
import os
import shlex
import signal
import sys
import tempfile
import time
import unittest

dir_path = os.path.dirname(os.path.realpath(__file__))
repo_path = os.path.realpath(os.path.join(dir_path, ".."))

# Load command.py by path: importing framework.core would pull in paramiko,
# selenium and the rest, which the module itself does not need.
_spec = importlib.util.spec_from_file_location(
    "raft_power_command", os.path.join(repo_path, "framework", "core", "powerModules", "command.py"))
command = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(command)
powerCommand = command.powerCommand

PY = shlex.quote(sys.executable)
POSIX = os.name == "posix"

# Appends its first argument to ./state, one line per call.
RECORD = "import sys\nwith open('state', 'a') as f: f.write(sys.argv[1] + '\\n')\n"
# Writes its arguments to ./argv, one per line.
ARGV = "import sys\nwith open('argv', 'w') as f: f.write('\\n'.join(sys.argv[1:]))\n"


def _alive(pid):
    """True while pid is a running (not zombie) process."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open("/proc/{}/stat".format(pid)) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def _kill(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class TestPowerCommand(unittest.TestCase):
    """Unit tests for the command power module."""

    @classmethod
    def setUpClass(cls):
        cls.log = logging.getLogger("powerCommandTest")
        cls.log.setLevel(logging.CRITICAL)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = os.path.join(self.dir.name, "state")
        for name, text in (("record.py", RECORD), ("argv.py", ARGV)):
            with open(os.path.join(self.dir.name, name), "w") as f:
                f.write(text)

    def _record(self, word):
        return "{} record.py {}".format(PY, word)

    def _switch(self, **overrides):
        config = {"onCommand": self._record("on"), "offCommand": self._record("off"), "cwd": self.dir.name}
        config.update(overrides)
        return powerCommand(self.log, **config)

    def _read_state(self):
        with open(self.state) as f:
            return f.read().split()

    def _child_pid(self):
        """The pid a command wrote to ./child.pid; killed at cleanup."""
        path = os.path.join(self.dir.name, "child.pid")
        deadline = time.monotonic() + 5
        while True:
            if os.path.exists(path):
                with open(path) as f:
                    text = f.read().strip()
                if text:
                    break
            self.assertLess(time.monotonic(), deadline, "child.pid never written")
            time.sleep(0.05)
        pid = int(text)
        self.addCleanup(_kill, pid)
        return pid

    def test_on_and_off_run_their_commands(self):
        switch = self._switch()
        self.assertTrue(switch.powerOn())
        self.assertTrue(switch.powerOff())
        self.assertEqual(self._read_state(), ["on", "off"])

    def test_reboot_runs_off_then_on(self):
        self.assertTrue(self._switch().reboot())
        self.assertEqual(self._read_state(), ["off", "on"])

    def test_reboot_stops_when_off_fails(self):
        switch = self._switch(offCommand="{} -c 'raise SystemExit(1)'".format(PY))
        self.assertFalse(switch.reboot())
        self.assertFalse(os.path.exists(self.state))

    def test_non_zero_exit_returns_false(self):
        switch = self._switch(onCommand="{} -c 'raise SystemExit(3)'".format(PY))
        self.assertFalse(switch.powerOn())

    def test_timeout_returns_false(self):
        switch = self._switch(onCommand="{} -c 'import time; time.sleep(5)'".format(PY), timeout=1)
        self.assertFalse(switch.powerOn())

    def test_cwd_is_honoured(self):
        switch = self._switch(onCommand="{} -c 'import os; open(\"state\", \"w\").write(os.getcwd())'".format(PY))
        self.assertTrue(switch.powerOn())
        self.assertEqual(os.path.realpath(self._read_state()[0]), os.path.realpath(self.dir.name))

    def test_missing_commands_are_rejected(self):
        with self.assertRaises(ValueError):
            powerCommand(self.log, onCommand="true")
        with self.assertRaises(ValueError):
            powerCommand(self.log, offCommand="true")
        with self.assertRaises(ValueError):
            powerCommand(self.log, onCommand="", offCommand="true")

    # Argument handling: no shell between the config and the command.

    @unittest.skipUnless(POSIX, "POSIX shell quoting rules")
    def test_string_command_is_split_without_a_shell(self):
        switch = self._switch(onCommand="{} argv.py \"two words\" '$HOME' ; $HOME > out".format(PY))
        self.assertTrue(switch.powerOn())
        with open(os.path.join(self.dir.name, "argv")) as f:
            self.assertEqual(f.read().split("\n"), ["two words", "$HOME", ";", "$HOME", ">", "out"])
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "out")))

    def test_list_command_is_passed_as_is(self):
        switch = self._switch(onCommand=[sys.executable, "argv.py", "a b", "$HOME", "|"], timeout=10)
        self.assertTrue(switch.powerOn())
        with open(os.path.join(self.dir.name, "argv")) as f:
            self.assertEqual(f.read().split("\n"), ["a b", "$HOME", "|"])

    def test_unbalanced_quotes_return_false(self):
        self.assertFalse(self._switch(onCommand="echo \"oops").powerOn())

    def test_missing_program_returns_false(self):
        self.assertFalse(self._switch(onCommand="./no-such-program up").powerOn())

    # Process group: nothing the command started outlives a timeout.

    @unittest.skipUnless(POSIX, "POSIX process groups")
    def test_timeout_kills_the_commands_children(self):
        switch = self._switch(onCommand="sh -c 'sleep 60 & echo $! > child.pid; wait'", timeout=1)
        result = switch.powerOn()
        pid = self._child_pid()
        self.assertFalse(result)
        deadline = time.monotonic() + 2
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(_alive(pid), "child of the timed-out command is still running")

    @unittest.skipUnless(POSIX, "POSIX process groups")
    def test_no_power_on_after_a_timeout(self):
        switch = self._switch(onCommand="sh -c '(sleep 2; \"{}\" record.py on) & wait'".format(sys.executable),
                              timeout=1)
        self.assertFalse(switch.powerOn())
        time.sleep(2.5)
        self.assertFalse(os.path.exists(self.state), "a child powered on after the timeout")

    @unittest.skipUnless(POSIX, "POSIX background jobs")
    def test_background_child_does_not_hold_up_success(self):
        switch = self._switch(onCommand="sh -c 'sleep 30 & echo $! > child.pid'", timeout=10)
        start = time.monotonic()
        result = switch.powerOn()
        elapsed = time.monotonic() - start
        self._child_pid()
        self.assertTrue(result)
        self.assertLess(elapsed, 5)


def _power_control():
    """powerControlClass and logModule, or None without framework.core's dependencies."""
    sys.path.insert(0, repo_path)
    try:
        from framework.core.powerControl import powerControlClass
        from framework.core.logModule import logModule
        from framework.core.powerModules.command import powerCommand as dispatched
    except ImportError as error:
        return None, None, None, str(error)
    return powerControlClass, logModule, dispatched, None


powerControlClass, logModule, dispatchedCommand, _import_error = _power_control()


@unittest.skipIf(powerControlClass is None, "framework.core dependencies not installed: {}".format(_import_error))
class TestPowerControlDispatch(unittest.TestCase):
    """powerControlClass builds a powerCommand for type: command."""

    @classmethod
    def setUpClass(cls):
        cls.log = logModule("powerCommandTest")
        cls.log.setLevel(cls.log.CRITICAL)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = os.path.join(self.dir.name, "state")
        with open(os.path.join(self.dir.name, "record.py"), "w") as f:
            f.write(RECORD)

    def _read_state(self):
        with open(self.state) as f:
            return f.read().split()

    def test_power_control_dispatches_type_command(self):
        control = powerControlClass(self.log, {
            "type": "command",
            "onCommand": "{} record.py on".format(PY),
            "offCommand": "{} record.py off".format(PY),
            "cwd": self.dir.name,
        })
        self.assertIsInstance(control.powerSwitch, dispatchedCommand)
        self.assertTrue(control.powerOn())
        self.assertTrue(control.powerOnState)
        self.assertTrue(control.powerOff())
        self.assertFalse(control.powerOnState)
        self.assertEqual(self._read_state(), ["on", "off"])

    def test_power_control_from_rack_yaml(self):
        """The rack config is YAML: the keys must survive yaml.safe_load."""
        import yaml
        config = yaml.safe_load(f"""
powerSwitch:
  type: "command"
  onCommand:  '{PY} record.py on'
  offCommand: '{PY} record.py off'
  cwd: "{self.dir.name}"
  timeout: 30
""")["powerSwitch"]
        control = powerControlClass(self.log, config)
        self.assertIsInstance(control.powerSwitch, dispatchedCommand)
        self.assertTrue(control.powerOn())
        self.assertTrue(control.powerOff())
        self.assertEqual(self._read_state(), ["on", "off"])


if __name__ == "__main__":
    unittest.main()
