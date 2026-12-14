#!/usr/bin/env python3

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import IOBase, SEEK_CUR
import logging
import sys
from threading import Lock, Thread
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


class _ConsoleLogCaptureFilter(logging.Filter):
    def __init__(self, handler, log_file_path, log_file, record_marker, write_lock):
        super().__init__()
        self._handler = handler
        self._log_file_path = path.abspath(log_file_path)
        self._log_file = log_file
        self._record_marker = record_marker
        self._write_lock = write_lock

    def filter(self, record):
        logger = logging.getLogger(record.name)
        while logger is not None:
            if any(
                isinstance(handler, logging.FileHandler)
                and path.abspath(handler.baseFilename) == self._log_file_path
                for handler in logger.handlers
            ):
                return True
            if not logger.propagate:
                break
            logger = logger.parent

        if getattr(record, self._record_marker, False):
            return True

        setattr(record, self._record_marker, True)
        try:
            message = self._handler.format(record)
        except Exception:
            return True

        with self._write_lock:
            self._log_file.write(message)
            self._log_file.write(self._handler.terminator)
            self._log_file.flush()
        return True


@contextmanager
def captureStandardStreams(logFilePath):
    """Append Python stdout and stderr to the existing test log and console."""
    if not path.isfile(logFilePath):
        raise FileNotFoundError(f"Test log does not exist: {logFilePath}")

    with open(logFilePath, "a", encoding="utf-8", buffering=1) as console_log:
        added_filters = []
        handlers = []
        loggers = [logging.getLogger()]
        loggers.extend(
            logger
            for logger in logging.root.manager.loggerDict.values()
            if isinstance(logger, logging.Logger)
        )

        for logger in loggers:
            for handler in logger.handlers:
                if (
                    isinstance(handler, logging.StreamHandler)
                    and not isinstance(handler, logging.FileHandler)
                    and handler.stream in (sys.stdout, sys.stderr)
                    and handler not in handlers
                ):
                    handlers.append(handler)

        record_marker = f"_raft_console_capture_{id(console_log)}"
        write_lock = Lock()

        try:
            for handler in handlers:
                capture_filter = _ConsoleLogCaptureFilter(
                    handler,
                    logFilePath,
                    console_log,
                    record_marker,
                    write_lock,
                )
                handler.addFilter(capture_filter)
                added_filters.append((handler, capture_filter))

            with redirect_stdout(TeeStream(sys.stdout, console_log)):
                with redirect_stderr(TeeStream(sys.stderr, console_log)):
                    yield
        finally:
            for handler, capture_filter in added_filters:
                handler.removeFilter(capture_filter)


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
