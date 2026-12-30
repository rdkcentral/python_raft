#!/bin/sh
# * *****************************************************************************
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

# Runs framework/tools/box.py for raft.xts, with the Python environment that "setup" makes, or
# with the Python that RAFT_PYTHON names. "help run" shows the options of run.

here="$(cd "$(dirname "$0")" && pwd)"
installation="$here/../installation"

if [ "$1" = "setup" ]; then
    if [ "$2" != "--json" ]; then
        exec bash "$installation/install_requirements.sh" --python-only
    fi
    bash "$installation/install_requirements.sh" --python-only >&2
    code=$?
    if [ "$code" = 0 ]; then
        echo '{"ok": true}'
    else
        echo '{"ok": false, "error": "the Python environment could not be made"}'
    fi
    exit "$code"
fi

if [ "$1" = "help" ]; then
    shift
    set -- "$@" --help
fi

python="${RAFT_PYTHON:-$installation/VENV/bin/python}"
if [ -z "$RAFT_PYTHON" ] && [ ! -x "$python" ]; then
    python=python3
fi
if ! command -v "$python" >/dev/null; then
    echo "raft: there is no Python environment: run xts raft setup" >&2
    exit 127
fi
exec "$python" "$here/../framework/tools/box.py" "$@"
