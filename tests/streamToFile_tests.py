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
#*   ** @brief : Unit tests for captureStandardStreams (console log capture).
#*   **          Runs under `python3 -m unittest` -- no device/rack config
#*   **          required.
#* ******************************************************************************

import importlib.util
import io
import logging
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

# Loaded by file path because framework/core/__init__.py imports every module (and paramiko); import normally once #256 lands.
_SPEC = importlib.util.spec_from_file_location(
    "streamToFile",
    os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "framework", "core", "streamToFile.py"))
streamToFile = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(streamToFile)
captureStandardStreams = streamToFile.captureStandardStreams


class TestCaptureStandardStreams(unittest.TestCase):
    """captureStandardStreams appends console output to the test log."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logPath = os.path.join(self.tmp.name, "test.log")
        with open(self.logPath, "w", encoding="utf-8") as log:
            log.write("start\n")
        # Stand-ins for the console, installed as sys.stdout / sys.stderr.
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self._redirects = [redirect_stdout(self.stdout), redirect_stderr(self.stderr)]
        for redirect in self._redirects:
            redirect.__enter__()
        # A console logger, as logModule sets up: a StreamHandler on stdout.
        self.logger = logging.getLogger("streamToFileTests.console")
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        self.consoleHandler = logging.StreamHandler(sys.stdout)
        self.consoleHandler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        self.logger.addHandler(self.consoleHandler)
        self.fileHandler = None

    def tearDown(self):
        self.logger.removeHandler(self.consoleHandler)
        if self.fileHandler is not None:
            self.logger.removeHandler(self.fileHandler)
            self.fileHandler.close()
        for redirect in reversed(self._redirects):
            redirect.__exit__(None, None, None)
        self.tmp.cleanup()

    def readLog(self):
        with open(self.logPath, encoding="utf-8") as log:
            return log.read()

    def test_stdout_reaches_log_and_console(self):
        """print() output is appended to the log and still reaches stdout."""
        with captureStandardStreams(self.logPath):
            print("hello stdout")
        self.assertEqual(self.readLog(), "start\nhello stdout\n")
        self.assertEqual(self.stdout.getvalue(), "hello stdout\n")

    def test_stderr_reaches_log_and_console(self):
        """stderr output is appended to the log and still reaches stderr."""
        with captureStandardStreams(self.logPath):
            print("hello stderr", file=sys.stderr)
        self.assertEqual(self.readLog(), "start\nhello stderr\n")
        self.assertEqual(self.stderr.getvalue(), "hello stderr\n")

    def test_console_logging_reaches_log_and_console(self):
        """Console logging output is appended to the log, formatted, and still reaches the console."""
        with captureStandardStreams(self.logPath):
            self.logger.info("hello logging")
        self.assertEqual(self.readLog(), "start\nINFO hello logging\n")
        self.assertEqual(self.stdout.getvalue(), "INFO hello logging\n")

    def test_nothing_after_block_reaches_log(self):
        """Output after the with block reaches the console but not the log."""
        with captureStandardStreams(self.logPath):
            print("inside")
        print("after")
        print("after stderr", file=sys.stderr)
        self.logger.info("after logging")
        self.assertEqual(self.readLog(), "start\ninside\n")
        self.assertIn("after\n", self.stdout.getvalue())
        self.assertIn("INFO after logging\n", self.stdout.getvalue())
        self.assertIs(sys.stdout, self.stdout)
        self.assertIs(sys.stderr, self.stderr)

    def test_filters_removed_on_exit(self):
        """The capture filter is added inside the block and removed on exit."""
        with captureStandardStreams(self.logPath):
            self.assertEqual(len(self.consoleHandler.filters), 1)
        self.assertEqual(self.consoleHandler.filters, [])

    def test_filters_removed_when_body_raises(self):
        """Filters and streams are restored even when the body raises."""
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with captureStandardStreams(self.logPath):
                print("before boom")
                raise RuntimeError("boom")
        self.assertEqual(self.consoleHandler.filters, [])
        self.assertIs(sys.stdout, self.stdout)
        self.assertIs(sys.stderr, self.stderr)
        self.logger.info("after raise")
        self.assertEqual(self.readLog(), "start\nbefore boom\n")

    def test_missing_log_raises(self):
        """A missing log file raises FileNotFoundError and creates nothing."""
        missing = os.path.join(self.tmp.name, "missing.log")
        with self.assertRaises(FileNotFoundError):
            with captureStandardStreams(missing):
                pass
        self.assertFalse(os.path.exists(missing))
        self.assertEqual(self.consoleHandler.filters, [])

    def test_no_double_write_for_logger_writing_to_log(self):
        """A logger that already writes to the log file is not written twice."""
        self.fileHandler = logging.FileHandler(self.logPath, encoding="utf-8")
        self.fileHandler.setFormatter(logging.Formatter("FILE %(message)s"))
        self.logger.addHandler(self.fileHandler)
        with captureStandardStreams(self.logPath):
            self.logger.info("once")
        self.fileHandler.flush()
        log = self.readLog()
        self.assertEqual(log.count("once"), 1, log)
        self.assertIn("FILE once\n", log)
        self.assertEqual(self.stdout.getvalue(), "INFO once\n")


if __name__ == "__main__":
    unittest.main()
