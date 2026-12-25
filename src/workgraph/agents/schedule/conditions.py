# SPDX-License-Identifier: Apache-2.0
"""Preconditions: network, host, route, a user command, power, idle time.

Each check is fast and bounded. Probes that touch the system are injectable
(:class:`Probes`) so tests never open sockets or run ``pmset``.
"""

from __future__ import annotations

import ipaddress
import shlex
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.context import HubPaths

CHECK_TIMEOUT_S = 5.0


def _run(argv: list[str], timeout: float = 30) -> int:
    try:
        return subprocess.run(
            argv, capture_output=True, timeout=timeout, check=False
        ).returncode
    except (OSError, subprocess.SubprocessError):
        return 127


def _route_table() -> str:
    if sys.platform != "darwin":
        return ""
    try:
        return subprocess.run(
            ["/usr/sbin/netstat", "-rn", "-f", "inet"],
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_S,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _tcp(host: str, port: int) -> str:
    """``""`` when a TCP connect works, else a short reason."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return "dns"
    for family, kind, proto, _, addr in infos[:3]:
        try:
            with socket.socket(family, kind, proto) as sock:
                sock.settimeout(CHECK_TIMEOUT_S)
                sock.connect(addr)
                return ""
        except OSError:
            continue
    return "unreachable"


# public names that always resolve while the internet works
DNS_NAMES = ("one.one.one.one", "dns.google")


def _dns() -> str:
    """``""`` when any of :data:`DNS_NAMES` resolves within
    ``CHECK_TIMEOUT_S``, else ``"no DNS answer"``. A wake brings the route up
    before DNS answers: career-presence ran at 03:04 on 2026-12-25 with a
    default route and got ``nodename nor servname provided``."""
    import threading

    got: list[bool] = []

    def ask() -> None:
        for name in DNS_NAMES:
            try:
                socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)
            except OSError:
                continue
            got.append(True)
            return

    t = threading.Thread(target=ask, daemon=True)
    t.start()
    t.join(CHECK_TIMEOUT_S)
    return "" if got else "no DNS answer"


def _power() -> tuple[bool, bool]:
    from workgraph.agents.hub.model_policy import power_state

    p = power_state()
    return p.ac, p.low_power


def _memory() -> int | None:
    from workgraph.agents.hub.model_policy import free_bytes

    return free_bytes()


def _idle() -> float | None:
    from workgraph.agents.hub.macos import idle_seconds

    return idle_seconds()


@dataclass
class Probes:
    routes: Callable[[], str] = _route_table
    tcp: Callable[[str, int], str] = _tcp
    command: Callable[[list[str]], int] = field(default=_run)
    power: Callable[[], tuple[bool, bool]] = _power  # (ac, low_power)
    idle: Callable[[], float | None] = _idle
    memory: Callable[[], int | None] = _memory  # bytes free now; None = unknown
    # "" when names resolve; looked up at call time so tests can stub _dns
    dns: Callable[[], str] = field(default=lambda: _dns())


def _route_networks(table: str) -> list[ipaddress.IPv4Network]:
    """Destinations from ``netstat -rn``; ``10.1/16`` style is padded."""
    nets = []
    for line in table.splitlines():
        parts = line.split()
        if not parts or not parts[0][0].isdigit():
            continue
        dest = parts[0]
        addr, _, bits = dest.partition("/")
        octets = addr.split(".")
        if not all(o.isdigit() for o in octets) or len(octets) > 4:
            continue
        prefix = int(bits) if bits.isdigit() else 8 * len(octets)
        padded = ".".join(octets + ["0"] * (4 - len(octets)))
        try:
            nets.append(ipaddress.IPv4Network(f"{padded}/{prefix}", strict=False))
        except ValueError:
            continue
    return nets


def has_default_route(table: str) -> bool:
    return any(line.split()[:1] == ["default"] for line in table.splitlines())


def check(req: str, probes: Probes) -> str:
    """``""`` when ``req`` holds, else the reason it does not."""
    kind, _, arg = req.partition(":")
    if kind == "network":
        table = probes.routes()
        if table and not has_default_route(table):
            return "no default route"
        # a route is not the internet: right after a wake DNS may not answer
        return probes.dns() if table else ""
    if kind == "route":
        want = ipaddress.IPv4Network(arg, strict=False)
        for net in _route_networks(probes.routes()):
            if net.prefixlen and (net.overlaps(want)):
                return ""
        return f"no route to {arg}"
    if kind == "host":
        host, _, port = arg.partition(":")
        why = probes.tcp(host, int(port or 443))
        return f"{arg}: {why}" if why else ""
    if kind == "command":
        rc = probes.command(shlex.split(arg))
        return "" if rc == 0 else f"`{arg}` exited {rc}"
    if kind == "ac-power":
        return "" if probes.power()[0] else "on battery"
    if kind == "not-low-power":
        return "" if not probes.power()[1] else "low power mode"
    if kind == "memory":  # memory[:GB]: at least that much free (default 2 GB)
        need_gb = float(arg or 2)
        free = probes.memory()
        if free is None or free >= need_gb * 1e9:
            return ""
        return f"{free / 1e9:.1f} GB free, wants {need_gb:g} GB"
    if kind == "idle-minutes":
        idle = probes.idle()
        if idle is None or idle >= 60 * int(arg):
            return ""
        return f"user active ({int(idle)}s idle, wants {arg} min)"
    return f"unknown precondition {req}"


def failing(requires: list[str], probes: Probes) -> list[str]:
    """Reasons for every precondition that does not hold (blockers)."""
    out = []
    for req in requires:
        why = check(req, probes)
        if why:
            out.append(f"{req}: {why}")
    return out


def _models_on_battery(paths: HubPaths) -> bool:
    """``models.json`` ``"battery": "normal"``: the developer lets local models
    run at full size on battery (ADR-0061), so a model job need not wait for
    mains power. The default (``small``) and ``off`` keep waiting."""
    from workgraph.agents.hub.model_policy import load_settings

    try:
        return load_settings(paths, ram_bytes=0).battery == "normal"
    except (OSError, ValueError):
        return False


def requires_for(paths: HubPaths, job: Any) -> list[str]:
    """``job.requires`` as the run checks it: ``ac-power`` relaxed to
    ``not-low-power`` for a model job when local models may run on battery
    (Low Power Mode still holds the job back); a bare ``memory`` given the
    configured headroom (``memory:GB``, models.json ``memory.headroom_gb``)."""
    out = list(job.requires)
    if job.models and "ac-power" in out and _models_on_battery(paths):
        out = [r for r in out if r != "ac-power"]
        out = out if "not-low-power" in out else [*out, "not-low-power"]
    if "memory" in out:
        from workgraph.agents.hub.model_policy import memory_settings

        gb = memory_settings(paths).headroom_gb
        out = [f"memory:{gb:g}" if r == "memory" else r for r in out]
    return out
