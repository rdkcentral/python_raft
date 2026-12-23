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
#*   ** @addtogroup  : core.networkModules
#*   ** @file        : wol.py
#*   ** @brief : Wake-on-LAN network module. wake() sends a magic packet to
#*   **          wake a sleeping / soft-off device on the same broadcast domain.
#*   **
#* ******************************************************************************

import ipaddress
import socket


class networkWol():
    """Wake-on-LAN network module.

    A magic packet wakes a device that is asleep or in a Wake-on-LAN soft-off
    state, provided the host sending it shares the target's layer-2 broadcast
    domain (or a directed subnet broadcast reaches it). Wake-on-LAN is a
    network (layer-2) action, not a power action: it can only wake a device, so
    the module exposes a single ``wake()`` verb.

    Rack-config fields (under a device's ``network:``)::

        network:
            type: "wol"
            mac: "b0:3e:51:ff:f6:bc"       # required - target NIC MAC
            broadcast: "255.255.255.255"   # optional - subnet broadcast for directed WoL
            port: 9                        # optional - 9 (default) or 7
    """

    def __init__(self, log, mac, broadcast="255.255.255.255", port=9):
        """
        Args:
            log: The log module.
            mac (str): Target NIC MAC address (":" / "-" separated or bare hex).
            broadcast (str): Broadcast address the magic packet is sent to.
            port (int): UDP port for the magic packet (typically 7 or 9).
        """
        self.log = log
        if not mac:
            raise ValueError("networkWol requires a 'mac' address")
        self.mac = mac
        # Validate/normalise the MAC up front so a misconfiguration fails at
        # construction with a clear error, rather than silently at wake() time.
        self._hex_mac = self._normalise_mac(mac)
        self.broadcast = self._validate_broadcast(broadcast)
        self.port = self._validate_port(port)
        self.log.info("networkWol(mac={}, broadcast={}, port={})".format(
            self.mac, self.broadcast, self.port))

    @staticmethod
    def _normalise_mac(mac):
        """Strip separators/whitespace and validate the MAC as 12 hex digits.

        Raises:
            ValueError: with a clear, field-named message if the MAC is not
                twelve hexadecimal digits.
        """
        hex_mac = (
            mac.strip().replace(":", "").replace("-", "").replace(".", "")
            if isinstance(mac, str) else ""
        )
        if len(hex_mac) != 12 or any(c not in "0123456789abcdefABCDEF" for c in hex_mac):
            raise ValueError(
                "Invalid Wake-on-LAN 'mac' address: {!r} "
                "(expected 12 hex digits, e.g. aa:bb:cc:dd:ee:ff)".format(mac))
        return hex_mac

    @staticmethod
    def _validate_broadcast(broadcast):
        """Validate the broadcast address as a dotted-quad IPv4 address.

        ``None`` or an empty string selects the limited broadcast
        255.255.255.255.

        Raises:
            ValueError: with a clear, field-named message if the address is
                not a valid IPv4 address.
        """
        if broadcast is None or broadcast == "":
            return "255.255.255.255"
        try:
            if not isinstance(broadcast, str):
                raise ValueError
            return str(ipaddress.IPv4Address(broadcast.strip()))
        except ValueError:
            raise ValueError(
                "Invalid Wake-on-LAN 'broadcast' address: {!r} "
                "(expected an IPv4 address, e.g. 192.168.1.255)".format(broadcast)) from None

    @staticmethod
    def _validate_port(port):
        """Validate the UDP port as an integer in the range 1-65535.

        ``None`` or an empty string selects the default port 9. Integers and
        decimal strings (as YAML may supply) are accepted; anything else,
        including booleans and floats, is rejected.

        Raises:
            ValueError: with a clear, field-named message if the port is not
                an integer from 1 to 65535.
        """
        if port is None or port == "":
            return 9
        value = None
        if isinstance(port, int) and not isinstance(port, bool):
            value = port
        elif isinstance(port, str) and port.strip().isdigit():
            value = int(port.strip())
        if value is None or not 1 <= value <= 65535:
            raise ValueError(
                "Invalid Wake-on-LAN 'port': {!r} "
                "(expected an integer from 1 to 65535, typically 7 or 9)".format(port))
        return value

    def _magic_packet(self):
        """Build the Wake-on-LAN magic packet: 6x 0xFF followed by the MAC x16."""
        return b"\xff" * 6 + bytes.fromhex(self._hex_mac) * 16

    def wake(self):
        """Send the Wake-on-LAN magic packet.

        Returns:
            bool: True if the packet was sent, False on error.
        """
        try:
            packet = self._magic_packet()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(packet, (self.broadcast, self.port))
            self.log.info("networkWol().wake: magic packet for {} sent to {}:{}".format(
                self.mac, self.broadcast, self.port))
            return True
        except Exception as error:
            self.log.error("networkWol().wake failed: {}".format(error))
            return False
