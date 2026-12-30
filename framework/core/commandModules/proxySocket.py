#!/usr/bin/env python3
#/* *****************************************************************************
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
#*   ** @addtogroup  : core.commandModules
#*   ** @date        : 30/12/2026
#*   **
#*   ** @brief : connections through a SOCKS5 proxy
#*   **
#/* ******************************************************************************

import socket
from urllib.parse import unquote, urlsplit

DEFAULT_PROXY_PORT = 1080


def openProxySocket(proxy: str, host: str, port: int, timeout: float) -> socket.socket:
    """Connect to a host through a SOCKS5 proxy, which looks the host name up.

    Args:
        proxy (str): The proxy, as socks5h://[user:password@]host[:port] or host[:port].
        host (str): Host to reach from the proxy.
        port (int): Port of the host.
        timeout (float): Time limit for each step of connecting, in seconds.

    Returns:
        socket.socket: The connected socket.

    Raises:
        ValueError: The proxy is not the address of a SOCKS5 proxy.
        OSError: The proxy, or the host behind it, could not be reached.
    """
    import socks

    try:
        parts = urlsplit(proxy if "://" in proxy else f"socks5h://{proxy}")
        proxyHost, proxyPort = parts.hostname, parts.port or DEFAULT_PROXY_PORT
    except ValueError:
        parts = proxyHost = None
    if not proxyHost or parts.scheme not in ("socks5", "socks5h"):
        # The value is left out, as it can hold a password.
        raise ValueError("The proxy must be a SOCKS5 address such as socks5h://127.0.0.1:1080")
    return socks.create_connection(
        (host, int(port)),
        timeout=timeout,
        proxy_type=socks.SOCKS5,
        proxy_addr=proxyHost,
        proxy_port=proxyPort,
        proxy_rdns=True,
        proxy_username=unquote(parts.username) if parts.username else None,
        proxy_password=unquote(parts.password) if parts.password else None,
    )
