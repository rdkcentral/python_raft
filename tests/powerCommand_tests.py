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
#*   **          required (the commands are local shell commands).
#* ******************************************************************************

import os
import sys
import tempfile
import unittest

import yaml

# Add the framework path to system
dir_path = os.path.dirname(os.path.realpath(__file__))
sys.path.append(dir_path + "/../")

from framework.core.powerControl import powerControlClass
from framework.core.powerModules.command import powerCommand
from framework.core.logModule import logModule


class TestPowerCommand(unittest.TestCase):
    """Unit tests for the command power module and its dispatch."""

    @classmethod
    def setUpClass(cls):
        cls.log = logModule("powerCommandTest")
        cls.log.setLevel(cls.log.CRITICAL)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = os.path.join(self.dir.name, "state")

    def _switch(self, **overrides):
        config = {"onCommand": "echo on > state", "offCommand": "echo off > state", "cwd": self.dir.name}
        config.update(overrides)
        return powerCommand(self.log, **config)

    def _read_state(self):
        with open(self.state) as f:
            return f.read().strip()

    def test_on_and_off_run_their_commands(self):
        switch = self._switch()
        self.assertTrue(switch.powerOn())
        self.assertEqual(self._read_state(), "on")
        self.assertTrue(switch.powerOff())
        self.assertEqual(self._read_state(), "off")

    def test_reboot_runs_off_then_on(self):
        switch = self._switch(onCommand="echo on >> state", offCommand="echo off >> state")
        self.assertTrue(switch.reboot())
        with open(self.state) as f:
            self.assertEqual(f.read().split(), ["off", "on"])

    def test_reboot_stops_when_off_fails(self):
        switch = self._switch(onCommand="echo on > state", offCommand="exit 1")
        self.assertFalse(switch.reboot())
        self.assertFalse(os.path.exists(self.state))

    def test_non_zero_exit_returns_false(self):
        switch = self._switch(onCommand="exit 3")
        self.assertFalse(switch.powerOn())

    def test_timeout_returns_false(self):
        switch = self._switch(onCommand="sleep 5", timeout=1)
        self.assertFalse(switch.powerOn())

    def test_cwd_is_honoured(self):
        switch = self._switch(onCommand="pwd > state")
        self.assertTrue(switch.powerOn())
        self.assertEqual(os.path.realpath(self._read_state()), os.path.realpath(self.dir.name))

    def test_missing_commands_are_rejected(self):
        with self.assertRaises(ValueError):
            powerCommand(self.log, onCommand="true")
        with self.assertRaises(ValueError):
            powerCommand(self.log, offCommand="true")
        with self.assertRaises(ValueError):
            powerCommand(self.log, onCommand="", offCommand="true")

    def test_power_control_dispatches_type_command(self):
        control = powerControlClass(self.log, {
            "type": "command",
            "onCommand": "echo on > state",
            "offCommand": "echo off > state",
            "cwd": self.dir.name,
        })
        self.assertIsInstance(control.powerSwitch, powerCommand)
        self.assertTrue(control.powerOn())
        self.assertTrue(control.powerOnState)
        self.assertEqual(self._read_state(), "on")
        self.assertTrue(control.powerOff())
        self.assertFalse(control.powerOnState)
        self.assertEqual(self._read_state(), "off")

    def test_power_control_from_rack_yaml(self):
        """The rack config is YAML: the keys must survive yaml.safe_load."""
        config = yaml.safe_load(f"""
powerSwitch:
  type: "command"
  onCommand:  "echo on > state"
  offCommand: "echo off > state"
  cwd: "{self.dir.name}"
  timeout: 30
""")["powerSwitch"]
        control = powerControlClass(self.log, config)
        self.assertIsInstance(control.powerSwitch, powerCommand)
        self.assertTrue(control.powerOn())
        self.assertEqual(self._read_state(), "on")
        self.assertTrue(control.powerOff())
        self.assertEqual(self._read_state(), "off")


if __name__ == "__main__":
    unittest.main()
