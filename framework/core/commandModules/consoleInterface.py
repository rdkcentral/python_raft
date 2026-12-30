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
#*   ** @brief : wrapper for consoleInterface None
#*   **
#/* ******************************************************************************

from abc import ABCMeta, abstractmethod
from dataclasses import dataclass

from os import path
import sys
MY_PATH = path.realpath(__file__)
MY_DIR = path.dirname(MY_PATH)
sys.path.append(path.join(MY_DIR, '../../../'))
from framework.core.logModule import logModule
from framework.core.commandModules.consoleStream import consoleStream


class consoleError(Exception):
    """A console could not do what was asked."""


class consoleOpenError(consoleError):
    """A console could not be opened. The message says why."""


class consoleTimeoutError(consoleError, TimeoutError):
    """A command did not finish in time.

    Args:
        message (str): What happened.
        stdout (str): What the command had written to its output by then.
        stderr (str): What the command had written to its errors by then.
    """

    def __init__(self, message: str, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


@dataclass(frozen=True)
class commandResult:
    """What a command run on a console gave back.

    Attributes:
        exit_code (int): Exit code, or -1 if the command ended without one, as on a signal.
        stdout (str): What the command wrote to its output.
        stderr (str): What the command wrote to its errors.
    """
    exit_code: int
    stdout: str
    stderr: str


class consoleInterface(metaclass=ABCMeta):

    def __init__(self, log: logModule, prompt:str=None):
        self.log = log
        self.prompt = prompt
        self._timeout = 10

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, new_timeout):
        self._timeout = new_timeout

    @abstractmethod
    def open(self, raise_on_error: bool = False) -> bool:
        """Abstract method. Define how to open the console session.

        Args:
            raise_on_error (bool): If True, raises consoleOpenError with the reason when the
                console cannot be opened. Defaults to False.

        Returns:
            bool: True if the console session opened successfully, False otherwise.
        """
        raise NotImplementedError('users must define open() to use this base class')

    @abstractmethod
    def close(self) -> bool:
        """Close the console session.

        Returns:
            bool: True if the console session was closed successfully, False otherwise.
        """
        raise NotImplementedError('users must define close() to use this base class')

    @abstractmethod
    def read_until(self, value, timeout: int = 10) -> str:
        """Abstract method. Define how to read all the information displayed in the console,
            upto the point a defined string appears.

        Args:
            value (str): Message to wait for in the console.
            timeout (int): Time limit before timing out, in seconds. Defaults to 10.

        Returns:
            str: The data read up to the specified value.
        """
        raise NotImplementedError('users must define read_until() to use this base class')

    @abstractmethod
    def read_all(self) -> str:
        """Abstract method. Define how to read all information displayed in the console.
        
        Returns:
            str: The data read from the console.
        """
        raise NotImplementedError('users must define read_all() to use this base class')
   
    @abstractmethod
    def write(self, message:list|str, lineFeed: str="\n", wait_for_prompt:bool=False) -> bool:
        """Abstract method. Define how to write to the console.
        This method by default is to always send newLine

        Args:
            message (list|str): String or list to write into the console.
            lineFeed (str): Linefeed extension
            wait_for_prompt (bool): If True, waits for the prompt before writing.
        Returns:
            bool: True if the message was written successfully, False otherwise.
        """
        raise NotImplementedError('users must define write() to use this base class')

    def run(self, command: str, timeout: float = 60, on_output=None, end_command: bool = False,
            terminal: tuple = None) -> commandResult:
        """Run one command and wait for it to end. Only an SSH console can.

        Args:
            command (str): Command to run.
            timeout (float): Time limit in seconds, or None for no limit. Defaults to 60.
            on_output (callable): Called with "stdout" or "stderr" and the bytes, as they come.
                The result then holds no output.
            end_command (bool): If True, a command that is not waited for to its end is ended on
                the box too. Defaults to False.
            terminal (tuple): Columns, rows and type of a terminal to give the command. Defaults
                to none.

        Returns:
            commandResult: The exit code, output and errors of the command.
        """
        raise NotImplementedError(f'{type(self).__name__} cannot tell how a command ended')

    def attach(self, columns: int = 80, rows: int = 24, term: str = "xterm") -> consoleStream:
        """Join the console as raw bytes, for a person at a terminal or a program.

        Args:
            columns (int): Width of the terminal, used by SSH only. Defaults to 80.
            rows (int): Height of the terminal, used by SSH only. Defaults to 24.
            term (str): Terminal type, used by SSH only. Defaults to "xterm".

        Returns:
            consoleStream: The stream. Close it when done.

        Raises:
            consoleOpenError: The console could not be opened.
        """
        raise NotImplementedError(f'{type(self).__name__} cannot be attached to')

    def copy_to(self, local: str, remote: str, changed_only: bool = False, timeout: float = None,
                progress=None) -> list:
        """Copy a file or a folder to the box. Only an SSH console can.

        Args:
            local (str): File or folder to copy.
            remote (str): What it is to be on the box, or, with "/" at the end, the folder to put
                it in.
            changed_only (bool): If True, a file with the same content is not sent again.
                Defaults to False.
            timeout (float): Time limit in seconds. Defaults to no limit.
            progress (callable): Called with the bytes copied so far and the bytes in all.

        Returns:
            list: The paths on the box of the files that were sent.
        """
        raise NotImplementedError(f'{type(self).__name__} cannot copy files: use an SSH console')

    def copy_from(self, remote: str, local: str, changed_only: bool = False, timeout: float = None,
                  progress=None) -> list:
        """Copy a file or a folder from the box. Only an SSH console can.

        Args:
            remote (str): File or folder on the box.
            local (str): What it is to be here, or, with "/" at the end, the folder to put it in.
            changed_only (bool): If True, a file with the same content is not fetched again.
                Defaults to False.
            timeout (float): Time limit in seconds. Defaults to no limit.
            progress (callable): Called with the bytes copied so far and the bytes in all, which
                is None for a folder.

        Returns:
            list: The paths here of the files that were written.
        """
        raise NotImplementedError(f'{type(self).__name__} cannot copy files: use an SSH console')

    def waitForPrompt(self, prompt:str=None, timeout:int=10) -> bool:
        """Wait for a specific prompt to appear in the console.
        
        Args:
            prompt (str, optional): The prompt to wait for. Defaults to the instance's prompt.
            timeout (int): Time limit before timing out, in seconds. Defaults to 10.

        Returns:
            bool: True if the prompt was found, False otherwise.
        """
        prompt = prompt or self.prompt
        if not prompt:
            self.log.error('No prompt specified for waitForPrompt.')
            return False
        output = self.read_until(prompt, timeout)
        return prompt in output