# SPDX-License-Identifier: Apache-2.0
"""Can an MCP server reach the hosts it was configured for?

A database MCP server (``mcp-server-mysql`` and many like it) answers
``initialize`` and then exits 1, printing nothing, when its database host
cannot be reached: VPN off, Wi-Fi switching, DNS not ready after wake.
Measured 2026-12-17: 25 such exits in one day, all around network changes.
That is the network, not a broken server, so :mod:`mcp_wrap` asks this
module before it records the exit as a failure.

Endpoints come only from the server's environment, the way its launcher
configured it: ``<P>_HOST`` (with ``<P>_PORT`` when set) and connection URLs
(``scheme://[user:pass@]host[:port]``). Checks are a DNS lookup plus, when a
port is known, one TCP connect with a short timeout. Nothing is sent.
"""

from __future__ import annotations

import re
import socket
import urllib.parse
from collections.abc import Callable, Mapping

TIMEOUT_S = 3.0
MAX_ENDPOINTS = 4
DEFAULT_PORTS = {
    "http": 80,
    "https": 443,
    "mysql": 3306,
    "mariadb": 3306,
    "postgres": 5432,
    "postgresql": 5432,
    "mongodb": 27017,
    "redis": 6379,
    "rediss": 6379,
    "amqp": 5672,
    "amqps": 5671,
}
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
_LOCAL = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}

Endpoint = tuple[str, int | None]  # (host, port or None for DNS only)
Probe = Callable[[str, int | None], str]  # "" = reachable, else why not


def _port(text: str | None) -> int | None:
    try:
        n = int(str(text or "").strip())
    except ValueError:
        return None
    return n if 0 < n < 65536 else None


def _from_url(value: str) -> Endpoint | None:
    if not _URL.match(value):
        return None
    try:
        parts = urllib.parse.urlsplit(value)
        scheme = parts.scheme.lower().split("+")[0]
        # mongodb://a:1,b:2/ — the first host is enough to tell "unreachable"
        hostport = parts.netloc.rsplit("@", 1)[-1].split(",")[0]
        first = urllib.parse.urlsplit(f"//{hostport}")
        host = first.hostname or ""
        port = first.port or DEFAULT_PORTS.get(scheme)
    except ValueError:
        return None
    return (host, port) if host else None


def endpoints(env: Mapping[str, str]) -> list[Endpoint]:
    """Remote hosts named in ``env``; local ones are skipped (a local
    server that is down is a real failure, not the network)."""
    found: list[Endpoint] = []
    for key in sorted(env):
        value = str(env[key] or "").strip()
        up = key.upper()
        ep: Endpoint | None = None
        if up.endswith("_HOST") and value and "/" not in value and " " not in value:
            host, _, p = (
                value.partition(":") if value.count(":") == 1 else (value, "", "")
            )
            ep = (host, _port(p) or _port(env.get(key[: -len("_HOST")] + "_PORT")))
        elif up.endswith(("_URL", "_URI", "_DSN", "_CONNECTION_STRING")):
            ep = _from_url(value)
        if ep and ep[0].lower() not in _LOCAL and ep not in found:
            found.append(ep)
        if len(found) >= MAX_ENDPOINTS:
            break
    return found


def probe(host: str, port: int | None, timeout: float = TIMEOUT_S) -> str:
    """ "" when ``host`` resolves (and accepts a TCP connect on ``port``)."""
    try:
        if port is None:
            socket.getaddrinfo(host, None)
        else:
            socket.create_connection((host, port), timeout=timeout).close()
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return ""


def unreachable(env: Mapping[str, str], check: Probe | None = None) -> str:
    """Why the first unreachable endpoint in ``env`` failed, or "" when every
    endpoint answered (or none is named)."""
    check = check or probe
    for host, port in endpoints(env):
        why = check(host, port)
        if why:
            where = f"{host}:{port}" if port else host
            return f"host {where} was not reachable ({why}): network or VPN"
    return ""
