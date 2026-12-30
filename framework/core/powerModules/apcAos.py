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
#*   ** @addtogroup  : core.powerModules
#*   ** @date        : 08/03/2022
#*   **
#*   ** @brief : wrapper for apcAos power
#*   **
#* *****************************************************************************

import re
import time
from framework.core.commandModules.telnetClass import telnet

CMD_PROMPT = "apc>"
POWER_ON = "olOn"
POWER_OFF = "olOff"
REBOOT = "olReboot"
REBOOT_WAIT = 60

class powerApcAos():
    
    """Power Control module for the APC power switches
    """

    def __init__(self, log, hostName, userName, password, port=23, outletNumber=1):
        """
        Initialize the powerAPCAOS object.

        Args:
            log: Logger object for logging messages.
            hostName (str): Hostname or IP address of the APC power switch.
            userName (str): Username for accessing the APC power switch.
            password (str): Password for accessing the APC power switch.
            port (int): Port number for the Telnet connection (default is 23).
            outletNumber (int): Outlet number to control (default is 1).
        """
        self.hostName = hostName
        self.userName = userName
        self.password = password
        self.port = port
        self.outletNumber = outletNumber
        self.log = log
        self.telnet = None

    def open(self):
        """Open a Telnet connection to the APC power switch.

        Returns:
            bool: True if the switch is ready for a command, False otherwise.
        """
        self.telnet = telnet(self.log, "", self.hostName, self.userName, self.password, self.port)
        self.telnet.connect("User Name :", "Password  :")
        return self.waitForPrompt()

    def close(self):
        """Close the Telnet connection to the APC power switch.
        """
        self.telnet.disconnect()

    def waitForPrompt(self):
        """Wait for the command prompt from the APC power switch.

        Returns:
            bool: True if it came with no error (the switch has codes from E100 up for those).
        """
        data = self.telnet.read_until(CMD_PROMPT)
        self.log.info(data)
        return CMD_PROMPT in data and not re.search(r"\bE1\d\d:", data)

    def sendCommand(self, cmd):
        """
        Send a command to the APC power switch.

        Args:
            cmd (str): Command to send.

        Returns:
            bool: True if the switch took the command, False otherwise.
        """
        ready = self.open()
        result = ready and self.telnet.write(cmd) and self.waitForPrompt()
        self.close()
        return result

    def powerOn(self):
        """
        Turn on the outlet specified by the outletNumber.

        Returns:
            bool: True if the operation is successful, False otherwise.
        """
        self.log.debug("powerApcAos().powerOn")
        return self.sendCommand(POWER_ON + " " + str(self.outletNumber))

    def powerOff(self):
        """
        Turn off the outlet specified by the outletNumber.

        Returns:
            bool: True if the operation is successful, False otherwise.
        """
        self.log.debug("powerApcAos().powerOff")
        return self.sendCommand(POWER_OFF + " " + str(self.outletNumber))
        
    def reboot(self):
        """
        Reboot the outlet specified by the outletNumber.

        Returns:
            bool: True if the operation is successful, False otherwise.
        """
        result = self.powerOff()
        if result != True:
            self.log.error(" Power Failed off")
        time.sleep(1)
        result = self.powerOn()
        if result != True:
            self.log.error(" Power Failed on")
        return result
