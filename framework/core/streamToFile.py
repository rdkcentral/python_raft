#!/usr/bin/env python3

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import IOBase, SEEK_CUR
import logging
import os
import sys
from threading import Thread
from os import path
import time


class TeeStream:
    """Write text to both an original stream and a log file."""

    def __init__(self, stream, log_file):
        self._stream = stream
        self._log_file = log_file

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def write(self, text):
        written = self._stream.write(text)
        self._log_file.write(text)
        return written

    def flush(self):
        self._stream.flush()
        self._log_file.flush()


@contextmanager
def captureStandardStreams(logPath):
    """Capture Python stdout and stderr while continuing to display them."""
    os.makedirs(logPath, exist_ok=True)
    stdout_path = path.join(logPath, "python_stdout.log")
    stderr_path = path.join(logPath, "python_stderr.log")

    with open(stdout_path, "a", encoding="utf-8") as stdout_log:
        with open(stderr_path, "a", encoding="utf-8") as stderr_log:
            original_streams = []
            loggers = [logging.getLogger()]
            loggers.extend(
                logger
                for logger in logging.root.manager.loggerDict.values()
                if isinstance(logger, logging.Logger)
            )

            for logger in loggers:
                for handler in logger.handlers:
                    if not isinstance(handler, logging.StreamHandler):
                        continue
                    stream = handler.stream
                    if stream is sys.stdout:
                        log_file = stdout_log
                    elif stream is sys.stderr:
                        log_file = stderr_log
                    else:
                        continue
                    handler.setStream(TeeStream(stream, log_file))
                    original_streams.append((handler, stream))

            try:
                with redirect_stdout(TeeStream(sys.stdout, stdout_log)):
                    with redirect_stderr(TeeStream(sys.stderr, stderr_log)):
                        yield
            finally:
                for handler, stream in original_streams:
                    handler.setStream(stream)


class StreamToFile():

    def __init__(self, outputPath):
        self._filePath = outputPath
        self._fileHandle = None
        self._activeThread = None
        self._readLine = 0
        self._stopThread = False

    def writeStreamToFile(self, inputStream: IOBase) -> None:
        """
        Starts a new thread to write the contents of an input stream to a file.

        Args:
            inputStream (IOBase): The input stream to be read from.
        """
        self._fileHandle = open(self._filePath, 'a+', encoding='utf-8')
        self._stopThread = False
        newThread = Thread(target=self._writeLogFile,
                                        args=[inputStream, self._fileHandle],
                                        daemon=True)
        self._activeThread =  newThread
        newThread.start()

    def stopStreamedLog(self) -> None:
        """
        Stops a previously started thread that is writing to a log file.

        Args:
            outFileName (str): The path of the output file associated with the thread to be stopped.

        Raises:
            AttributeError: If the specified thread cannot be found.
        """
        self._stopThread = True
        while self._activeThread.is_alive():
            self._activeThread.join()

    def _writeLogFile(self,streamIn: IOBase, ioOut: IOBase) -> None:
        """
        Writes the input stream to a log file.

        Args:
            stream_in (IOBase): The stream from a process.
            logFilePath (str): File path to write the log out to.
        """
        while self._stopThread is False:
            chunk = streamIn.readline()
            if chunk == '':
                break
            ioOut.write(chunk)

    def readUntil(self, searchString:str, retries: int = 5) -> None:
        """
        Read lines from a file until a specific search string is found, with a specified
        number of retries.

        Args:
          searchString (str): The string that will be search for.
          retries (int): The maximum number of times the method will attempt to find the `searchString`.
                          Defaults to 5

        Returns:
            list : list of strings including the search line. Empty list when search not found.
        """
        result = []
        retry = 0
        max_retries = retries
        while retry != max_retries and len(result) == 0:
            read_line = self._readLine
            self._fileHandle.seek(0)
            out_lines = self._fileHandle.readlines()
            write_line = len(out_lines)
            if read_line == write_line:
                time.sleep(1)
            else:
                while read_line < write_line and len(result) == 0:
                    if searchString in out_lines[read_line]:
                        result = out_lines[:read_line]
                    read_line+=1
            retry += 1
            self._readLine = read_line
        return result

    def __del__(self):
        self.stopStreamedLog()
        if self._fileHandle:
            self._fileHandle.close()
