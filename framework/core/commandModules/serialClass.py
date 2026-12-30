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
#*   ** @addtogroup  : core.commandModules
#*   ** @date        : 20/11/2021
#*   **
#*   ** @brief : wrapper for serial
#*   **
#/* *****************************************************************************


from contextlib import suppress

import serial as serial

from framework.core.commandModules.consoleInterface import consoleInterface, consoleOpenError
from framework.core.commandModules.consoleStream import consoleStream

PARITY = {
    "none": serial.PARITY_NONE,
    "even": serial.PARITY_EVEN,
    "odd": serial.PARITY_ODD,
    "mark": serial.PARITY_MARK,
    "space": serial.PARITY_SPACE,
}
FLOW_CONTROL = {
    "none": {},
    "false": {},
    "xonxoff": {"xonxoff": True},
    "rtscts": {"rtscts": True},
    "dsrdtr": {"dsrdtr": True},
}


def _choose(setting: str, value, choices: dict):
    """Return the choice a configuration value names, in any case."""
    try:
        return choices[str(value).lower()]
    except KeyError:
        raise ValueError(f"{setting} [{value}] is not one of: {', '.join(choices)}") from None


class serialStream(consoleStream):
    """Raw bytes to and from a serial port that is open.

    Args:
        log (logModule): Log module to be used.
        port (serial.Serial): The port.
        owned (bool): If True, closing the stream closes the port.
    """

    def __init__(self, log, port: serial.Serial, owned: bool) -> None:
        super().__init__(log)
        self._port = port
        self._owned = owned
        self._timeoutBefore = port.timeout

    def _receive(self, wait: float) -> bytes:
        try:
            self._port.timeout = wait
            data = self._port.read(1)
            if data:
                data += self._port.read(self._port.in_waiting)
        except TypeError as e:  # From pyserial, when another thread closes the port.
            raise OSError("the port was closed") from e
        if not data:
            raise TimeoutError()
        return data

    def _send(self, data: bytes) -> int:
        return self._port.write(data)

    def _release(self) -> None:
        with suppress(OSError):
            if self._owned:
                self._port.close()
            else:
                self._port.timeout = self._timeoutBefore


class serialSession(consoleInterface):
    """Handle device serial connection operation

    Args:
        log (logModule): Log module to be used.
        workspacePath (str): Path of the tests workspace to create the session.log file.
        serialPort (str): Serial port to use.
        baudRate (int, option): Baud rate to use. Default's to 115200.
        prompt (str, optional): Prompt that waitForPrompt looks for.
        dataBits (int, optional): 5, 6, 7 or 8. Defaults to 8.
        parity (str, optional): "None", "Even", "Odd", "Mark" or "Space". Defaults to "None".
        stopBits (float, optional): 1, 1.5 or 2. Defaults to 1.
        flowControl (str, optional): "None", "xonxoff", "rtscts" or "dsrdtr". Defaults to "None".

    Raises:
        consoleOpenError: The port cannot be opened, or a setting is not valid.

    """
  
    def __init__(self, log, workspacePath, serialPort, baudRate=115200, prompt=None,
                 dataBits=8, parity="None", stopBits=1, flowControl="None") -> None:
        super().__init__(log, prompt)
        self.workspacePath = workspacePath
        self.serialPort = serialPort
        self.serialFile = workspacePath + "session.log"
        self.serialFileHandler = None
        self.baudRate = baudRate
        self.type="serial"
        self.is_open = False

        try:
            self.serialCon = serial.Serial(
                self.serialPort,
                self.baudRate,
                bytesize=int(dataBits),
                parity=_choose("parity", parity, PARITY),
                stopbits=float(stopBits),
                timeout=300,
                **_choose("flowControl", flowControl, FLOW_CONTROL))
        except Exception as e:
            self.log.error('Failed to start serial connection - {}'.format(e))
            raise consoleOpenError('Failed to start Serial Connection. Check the COM port settings - {}'.format(e)) from e

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, new_timeout: int):
        self._timeout = new_timeout
        self.serialCon.timeout = int(new_timeout)

    def open(self, raise_on_error: bool = False) -> bool:
        """Start serial session and serial file logger.

        Args:
            raise_on_error (bool): If True, raises consoleOpenError with the reason when the port
                cannot be opened. Defaults to False, which logs it.

        Returns:
            bool: True if serial session opened successfully.
        """
        try:
            if not self.serialCon.is_open:
                self.serialCon.open()
        except (serial.SerialException, serial.SerialTimeoutException) as e:
            if raise_on_error:
                raise consoleOpenError(f'Failed to open serial connection - {e}') from e
            self.log.error('Failed to open serial connection - %s' % e)
        try:
            self.serialFileHandler = open(self.serialFile, "w+")
        except (OSError, IOError) as e:
            self.log.error('Failed to initiate Serial log file - %s' % e)
        isOpen = self.serialCon.is_open
        self.is_open = True
        return isOpen

    def close(self) -> bool:
        """Close the serial session and serial file logger.

        Returns:
            bool: True if serial session closed successfully.
        """
        if self.serialFileHandler:
            self.log.debug("Successfully closed Serial log file")
            try:
                self.serialFileHandler.close()        
            except (OSError, IOError) as e:
                self.log.error('Failed to close serial log file')
                self.log.error(e)
            self.log.debug("Successfully closed Serial session and log file")
        try:
            self.serialCon.close()
        except  serial.SerialException as e:
            self.log.error('Failed to close serial connection or file')
            self.log.error(e)
        self.is_open = False
        return True

    def attach(self, columns: int = 80, rows: int = 24, term: str = "xterm") -> serialStream:
        """Join the serial port as raw bytes.

        Closing the stream leaves the port as it was found, open or closed. While it is open it
        takes what the port receives, so read_until and read_all are not to be used.

        Args:
            columns (int): Not used: a serial line carries no size.
            rows (int): Not used.
            term (str): Not used.

        Returns:
            serialStream: The stream. Close it when done.

        Raises:
            consoleOpenError: The port could not be opened.
        """
        owned = not self.serialCon.is_open
        if owned:
            try:
                self.serialCon.open()
            except (OSError, ValueError) as e:
                raise consoleOpenError(f'Failed to open serial connection - {e}') from e
        return serialStream(self.log, self.serialCon, owned)

    def read_until(self, value, timeout: int = 10) -> str:
        """Read serial output until a specified value is found.

        Args:
            value (str): The message to wait for in the console.
            timeout (int): Time limit before timing out, in seconds. Defaults to 10.

        Returns:
            str: Information displayed in the console up to the value entered.
        """
        message = bytes(value,encoding='utf-8')
        self.timeout = timeout
        serialStr = self.serialCon.read_until( message )
        writeString = serialStr.decode("utf-8", errors='ignore')
        try:
            self.serialFileHandler.writelines(writeString)
        except Exception as e:
            self.log.error('Failed to decode to Serial log  - %s' % e)
        return writeString

    def read_all(self) -> str:
        """Read all lines from serial output available in the buffer.

        Returns:
           str: Information currently displayed in the console.
        """
        serialStr = self.serialCon.read_all()
        if serialStr == b'':
            return ""
        writeString = serialStr.decode("utf-8", errors='ignore')
        try:
            self.serialFileHandler.writelines(writeString)
        except Exception as e:
            self.log.error('Failed to writelines from Serial log  - %s' % e)
        return writeString
    
    def write(self, message:list|str, lineFeed:str="\n", wait_for_prompt:bool=False) -> bool:
        """Write to serial console.
        Optional: waits for prompt.

        Args:
            message (Str) - message to write to serial console.
            lineFeed (str): Linefeed extension.
            wait_for_prompt (bool): If True, waits for the prompt before writing.

        Returns:
            bool: True if can successfully write to serial console.
        """
        if not self.is_open:
            self.open()
        if wait_for_prompt:
            if not self.waitForPrompt():
                return False
        if isinstance( message, str ):
            message = [message]
        for msg in message:
            self.log.debug("Writing to Serial [{}]".format(msg.strip()))
            msg += lineFeed
            outputMessage = msg.encode('utf-8')
            try:
                self.serialCon.write(outputMessage)
            except Exception as e:
                self.log.error('Failed to write to serial - %s' % e)
                return False
        return True
    
    def writeLines(self, message):
        """Write to serial console.

        Args:
            message (Str) - message to write to serial console.

        Returns:
            bool: True if can successfully write to serial console.
        """
        try:
            self.serialCon.writelines(message.encode('utf-8'))
        except Exception as e:
            self.log.error('Failed to write to Serial log file - %s' % e)
        return True

    def flush(self) -> bool:
        """Clear the console.

        Returns:
            True if can successfully clear the serial console.
        """
        self.log.info("Clearing Serial console log")
        if hasattr(self.serialCon, "reset_input_buffer"):
            self.serialCon.reset_input_buffer()
        else:
            self.serialCon.flushInput()
        return True
