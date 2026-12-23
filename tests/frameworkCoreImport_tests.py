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
#*   ** @brief : Unit tests for framework.core package loading. Importing one
#*   **          framework.core module must not pull in the device
#*   **          dependencies (paramiko etc.) of every other module.
#*   **          Runs under `python3 -m unittest`.
#* ******************************************************************************

import os
import subprocess
import sys
import textwrap
import unittest

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))

# Run first in each child: make paramiko unimportable, whether installed or not.
BLOCK_PARAMIKO = textwrap.dedent("""
    import sys

    class _BlockParamiko:
        def find_spec(self, name, path=None, target=None):
            if name == "paramiko" or name.startswith("paramiko."):
                raise ModuleNotFoundError("No module named 'paramiko' (blocked)", name="paramiko")
            return None

    sys.meta_path.insert(0, _BlockParamiko())
    sys.path.insert(0, {root!r})
""").format(root=REPO_ROOT)


def run_without_paramiko(code):
    """Run code in a fresh interpreter with paramiko blocked."""
    return subprocess.run(
        [sys.executable, "-c", BLOCK_PARAMIKO + textwrap.dedent(code)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)


class TestFrameworkCoreImport(unittest.TestCase):
    """framework.core loads its modules on demand."""

    def assertRuns(self, code):
        result = run_without_paramiko(code)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_paramiko_is_blocked(self):
        """The blocker works, so the other tests prove something."""
        self.assertRuns("""
            try:
                import paramiko
            except ModuleNotFoundError:
                pass
            else:
                raise SystemExit("paramiko was not blocked")
        """)

    def test_import_stream_to_file_without_paramiko(self):
        """framework.core.streamToFile imports with only the standard library."""
        self.assertRuns("import framework.core.streamToFile")

    def test_import_network_control_without_paramiko(self):
        """framework.core.networkControl imports with only the standard library."""
        self.assertRuns("import framework.core.networkControl")

    def test_package_names_still_resolve(self):
        """`from framework.core import X` still gives the classes, not submodules."""
        self.assertRuns("""
            from framework.core import logModule, utilities, rc, DEBUG, CRITICAL
            from framework.core.logModule import logModule as logModuleClass
            from framework.core.utilities import utilities as utilitiesClass
            from framework.core.rcCodes import rcCode
            import logging
            assert logModule is logModuleClass, logModule
            assert utilities is utilitiesClass, utilities
            assert rc is rcCode, rc
            assert (DEBUG, CRITICAL) == (logging.DEBUG, logging.CRITICAL)
        """)

    def test_submodule_import_keeps_class_binding(self):
        """`import framework.core.logModule as x` gives the class, as before."""
        self.assertRuns("""
            import framework.core.logModule as logModule
            import framework.core
            from framework.core.logModule import logModule as logModuleClass
            assert logModule is logModuleClass, logModule
            assert framework.core.logModule is logModuleClass
        """)

    def test_dependency_error_raised_on_use(self):
        """A name needing paramiko fails when used, naming paramiko, not on import."""
        self.assertRuns("""
            import framework.core
            try:
                from framework.core import deviceManager
            except ModuleNotFoundError as error:
                assert error.name == "paramiko", error.name
            else:
                raise SystemExit("deviceManager loaded without paramiko")
        """)

    def test_unknown_name_raises_attribute_error(self):
        """An unknown package attribute raises AttributeError."""
        self.assertRuns("""
            import framework.core
            try:
                framework.core.noSuchThing
            except AttributeError:
                pass
            else:
                raise SystemExit("no AttributeError")
        """)


if __name__ == "__main__":
    unittest.main()
