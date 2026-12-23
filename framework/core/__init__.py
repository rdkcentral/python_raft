#!/usr/bin/env python3
#** *****************************************************************************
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
#*   ** @addtogroup  : core
#*   ** @file        : __init__.py
#*   ** @date        : 17/01/2019
#*   **
#*   **
#* ******************************************************************************
#!/usr/bin/env python3

# Expose only the components required for the upper classes to operate.
#
# Each name is loaded on first use (PEP 562 module __getattr__), not when the
# package is imported. Importing one module, e.g. framework.core.streamToFile,
# therefore needs only that module's own dependencies, not paramiko, selenium
# or the other device dependencies of every module listed here.

import importlib
import sys
import types

# Public name -> (submodule, attribute in that submodule)
_LAZY_ATTRIBUTES = {
    "capture": ("capture", "capture"),
    "commonRemoteClass": ("commonRemote", "commonRemoteClass"),
    "deviceManager": ("deviceManager", "deviceManager"),
    "logModule": ("logModule", "logModule"),
    "DEBUG": ("logModule", "DEBUG"),
    "INFO": ("logModule", "INFO"),
    "WARNING": ("logModule", "WARNING"),
    "ERROR": ("logModule", "ERROR"),
    "CRITICAL": ("logModule", "CRITICAL"),
    "testController": ("testControl", "testController"),
    "webpageController": ("webpageController", "webpageController"),
    "rc": ("rcCodes", "rcCode"),
    "utilities": ("utilities", "utilities"),
}

__all__ = list(_LAZY_ATTRIBUTES)


def _missing_capture(error):
    """Stand-in for capture when its optional image dependencies are absent."""
    class _CaptureMissingDependency:
        def __call__(self, *args, **kwargs):
            raise ImportError(
                "Image capture functionality is unavailable because optional "
                "dependencies (cv2, pytesseract, PIL) are not installed."
            ) from error
    return _CaptureMissingDependency()


def _load(name):
    """Import the submodule behind a public name and return the attribute."""
    module_name, attribute = _LAZY_ATTRIBUTES[name]
    try:
        module = importlib.import_module("." + module_name, __name__)
    except ModuleNotFoundError as error:
        # Only known optional dependencies are tolerated; anything else (e.g.
        # a bug inside the module) is not hidden.
        if name == "capture" and error.name in {"cv2", "pytesseract", "PIL"}:
            return _missing_capture(error)
        if name == "webpageController" and error.name == "selenium":
            return None
        raise
    return getattr(module, attribute)


def __getattr__(name):
    if name not in _LAZY_ATTRIBUTES:
        raise AttributeError("module {!r} has no attribute {!r}".format(__name__, name))
    value = _load(name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_ATTRIBUTES))


class _LazyPackage(types.ModuleType):
    """Keep public names bound to their classes, not same-named submodules.

    Importing a submodule binds it as an attribute of this package. Several
    submodules share a name with the class they define (logModule,
    deviceManager, utilities, capture, webpageController), and the package
    has always exposed the class under that name, so that binding is skipped
    and the name is resolved through __getattr__ instead.
    """

    def __setattr__(self, name, value):
        if (name in _LAZY_ATTRIBUTES and isinstance(value, types.ModuleType)
                and value.__name__ == "{}.{}".format(self.__name__, name)):
            return
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _LazyPackage
