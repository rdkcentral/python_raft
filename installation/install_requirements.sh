#!/usr/bin/env bash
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

MY_PATH="`dirname \"${BASH_SOURCE[0]}\"`"
PYTHON_VENV=$MY_PATH/VENV
SUDO=0
# With --python-only, no system package is installed.
PYTHON_ONLY=0
if [[ "$1" == "--python-only" ]];then
    PYTHON_ONLY=1
fi

NO_COLOR="\033[0m"
RED="\033[0;31m"
CYAN="\033[0;36m"
YELLOW="\033[1;33m"
GREEN="\033[0;32m"
RED_BOLD="\033[1;31m"
BLUE_BOLD="\033[1;34m"
YELLOW_BOLD="\033[1;33m"

DEBUG_FLAG=0
function ECHO()
{
    echo -e "$*"
}

function DEBUG()
{
    # if set -x is in use debug messages are useless as whole stript will be shown
    if [[ "$-" =~ "x" ]]; then
        return
    fi
  if [[ "${DEBUG_FLAG}" == "1" ]];then
      ECHO "${BLUE_BOLD}DEBUG: ${CYAN}$*${NO_COLOR}" > /dev/stderr
  fi
}

function INFO()
{
    ECHO "${GREEN}$*${NO_COLOR}"
}

function WARNING()
{
    ECHO "${YELLOW_BOLD}Warning: ${YELLOW}$*${NO_COLOR}" > /dev/stderr
}

function ERROR()
{
    ECHO "${RED_BOLD}ERROR: ${RED}$*${NO_COLOR}" 
    exit 1
}

function check_package_installed()
{
# Check if a given package is installed.
#
# Arguments:
#   $1: package_name: The package to check.
#
# Returns:
#   0: If package is installed.
#   1: If package is not installed.
#
    DEBUG "BEGIN: ${FUNCNAME} [$*]"
    local package_name="$1"
    DEBUG "command -v ${package_name}"
    local package_check="$(command -v ${package_name})"
    if [[ -n "${package_check}" ]]; then
        # If package check isn't empty
        return 0
    fi
    return 1
}

##### MAIN #####

# Check for sudo rights.
if [[ -n "$(groups | grep sudo)" ]]; then
    # If sudo is in groups.
    DEBUG "SUDO=1"
    SUDO=1
fi

# Find a Python that is new enough. Where python3 is too old, as on macOS, one may be beside it.
PYTHON=""
for candidate in python3 python3.13 python3.12 python3.11 python3.10
do
    if "${candidate}" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null;then
        PYTHON="${candidate}"
        break
    fi
done
if [[ -z "${PYTHON}" ]];then
    check_package_installed python3
    if [[ "$?" != "0" ]];then
        ERROR "Python 3 not found.\nPlease install python 3.10+"
    fi
    ERROR "Python version installed is too old. Version 3.10+ required"
fi

if [ -d "${PYTHON_VENV}" ] && [ -e "${PYTHON_VENV}"/bin/activate ];then
    . "${PYTHON_VENV}/bin/activate"
    pip install -qr "${MY_PATH}/requirements.txt"
    PIP_RESULT="$?"
else
    rm -rf "${PYTHON_VENV}"
    mkdir -p "${PYTHON_VENV}"
    "${PYTHON}" -m venv "${PYTHON_VENV}"
    if [ "$?" != "0" ];then
        ERROR "The python virtual environment could not be created"
    fi
    . "${PYTHON_VENV}/bin/activate"
    pip install -qr "${MY_PATH}/requirements.txt"
    PIP_RESULT="$?"
fi

if [[ "${PYTHON_ONLY}" == "1" ]];then
    exit "${PIP_RESULT}"
fi

check_package_installed "cec-client"
if [[ "$?" != "0" ]];then
    if [[ "${SUDO}" == "1" ]];then
        sudo apt update && sudo apt install -y cec-client
    else
        WARNING "cec-client is not installed"
        WARNING "You will not be able to use the CECClient module"
    fi
fi
