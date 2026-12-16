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
#*   ** Project      : RAFT
#*   ** @addtogroup  : core
#*   ** @file        : networkControl.py
#*   **
#*   ** @brief : Network-level device control (e.g. Wake-on-LAN wake) for a DUT.
#*   **
#* ******************************************************************************

import math

from framework.core.networkModules.wol import networkWol
from framework.core.utilities import utilities

from framework.core.logModule import logModule

class networkControlClass():

    def __init__(self, log:logModule, config:dict):
        """Initialise the network controller.

        Args:
            log (logModule): log module class
            config (dict): configuration from the .yml file (a device ``network:`` block)
        """
        self.log = log
        self.utils = utilities(log)
        # Fall back to the type so logs read e.g. "wake (wol)" rather than "wake (None)".
        self.name = config.get("name") or config.get("type")

        # If variables are not passed in the config they will be defaulted to retryCount: [1], retryDelay: [30]
        self.retryCount = self._validate_retry_count(config.get("retryCount", 1))
        self.retryDelay = self._validate_retry_delay(config.get("retryDelay", 30))

        self.networkModule = None
        type = config.get("type")
        if type == "wol":
            self.networkModule = networkWol(log, config.get("mac"), config.get("broadcast", "255.255.255.255"), config.get("port", 9))
        else:
            self.log.error("Network controller type [{}] unknown".format(type))
        return

    @staticmethod
    def _validate_retry_count(value):
        """Validate ``retryCount`` as an integer >= 1 (YAML digit strings accepted).

        Raises:
            ValueError: naming ``retryCount`` if the value is invalid.
        """
        count = None
        if isinstance(value, int) and not isinstance(value, bool):
            count = value
        elif isinstance(value, str) and value.strip().isdigit():
            count = int(value.strip())
        if count is None or count < 1:
            raise ValueError(
                "Invalid network 'retryCount': {!r} "
                "(expected an integer of 1 or more)".format(value))
        return count

    @staticmethod
    def _validate_retry_delay(value):
        """Validate ``retryDelay`` as a number of seconds >= 0 (YAML numeric strings accepted).

        Raises:
            ValueError: naming ``retryDelay`` if the value is invalid.
        """
        delay = None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            delay = value
        elif isinstance(value, str):
            try:
                delay = float(value.strip())
            except ValueError:
                delay = None
        if delay is None or not math.isfinite(delay) or delay < 0:
            raise ValueError(
                "Invalid network 'retryDelay': {!r} "
                "(expected a number of seconds, 0 or more)".format(value))
        return delay

    def wake(self):
        """Wake the device over the network (e.g. Wake-on-LAN magic packet).

        Returns:
            bool: True if the wake was successfully sent.
        """
        if self.networkModule is None:
            self.log.error("wake ({}): no network module configured (check 'type')".format(self.name))
            return False
        self.log.info("wake ({})".format(self.name))
        return self.networkRetry(self.networkModule.wake)

    def networkRetry(self, networkMethod):
        """Perform the passed networkMethod and retry it if it fails.

        Retries on both a raised exception and a falsy return, up to
        ``retryCount`` times with a fixed ``retryDelay`` between attempts
        (Wake-on-LAN either lands or it does not -- no exponential backoff).

        Args:
            networkMethod (Method): The networkMethod to perform.

        Returns:
            boolean: True if any attempt succeeded, otherwise False.
        """
        result = False
        for attempt in range(self.retryCount + 1):
            try:
                result = networkMethod()
            except Exception as error:
                self.log.error("{} raised: {}".format(networkMethod.__name__, error))
                result = False
            if result:
                break
            if attempt < self.retryCount:
                self.log.info("{} failed, retry [{}] of [{}] after [{}]s".format(
                    networkMethod.__name__, attempt + 1, self.retryCount, self.retryDelay))
                self.utils.wait(self.retryDelay)
        return result
