# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents preflight``: what evidence sources can I reach right now?

Plan v4 E12, ADR-0066. Before an agent gathers evidence it needs one fast,
honest answer, so a run never finds a dead source halfway through.

A *source* is an MCP server in the registry (``~/.mcp/servers.json``) or a data
connection (``~/.agents/connections.json``). For each one the checks are, in
order, cheapest first:

1. **Command** (stdio servers): the launcher exists.
2. **Credentials**: every ``env_from`` reference of a server, or the ordered
   ``secrets`` of a connection (D10.1), is present. Presence only: no Keychain
   value is read and no ``cmd:`` provider is run.
3. **Route**: a ``requires: [{"route": "CIDR"}]`` entry must be covered by the
   routing table (``netstat -rn``, read once). Instant.
4. **DNS** for each target host, with its own timeout.
5. **TCP**: one bounded connect per target. Targets are the ``requires``
   ``tcp`` entries, a remote server's URL, URLs found in a server's ``env`` and
   ``args``, and a connection's hosts and URL.
6. **Command checks**: ``requires: [{"command": [argv], "fix": "..."}]``, a
   user-owned check such as "is the VPN up" or "is my login still valid". Its
   output is classified as ``401``, ``login expired`` or ``check failed``.

All sources run concurrently, so the total time is about the slowest check.
Nothing here starts an MCP server or calls a tool: a production source is only
connected to at the TCP level, never queried. ``--ensure`` runs each blocked
source's ``ensure`` command once (for example "connect the VPN"), then checks
those sources again.
"""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from workgraph.agents import credentials as creds
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_clients import _expand, load_registry

DEFAULT_TIMEOUT = 3.0
MAX_WORKERS = 16
SCHEME_PORTS = {
    "https": 443, "http": 80, "wss": 443, "ws": 80, "mongodb": 27017,
    "mongodb+srv": 27017, "redis": 6379, "rediss": 6379, "mysql": 3306,
    "postgres": 5432, "postgresql": 5432, "kafka": 9092, "amqp": 5672,
    "amqps": 5671,
}  # fmt: skip
_URL_RE = re.compile(r"\b([a-z][a-z0-9+.-]*)://([^\s\"'/?#]+)", re.I)

# Reasons (stable strings; scripts match on them).
NO_ROUTE = "no route"
DNS = "dns"
TIMEOUT = "timeout"
REFUSED = "refused"
UNAUTHORIZED = "401"
LOGIN_EXPIRED = "login expired"
MISSING_CREDENTIAL = "missing credential"
NO_COMMAND = "command not found"
CHECK_FAILED = "check failed"


@dataclass
class Source:
    name: str
    kind: str  # "mcp" | "connection"
    targets: list[tuple[str, int]] = field(default_factory=list)
    routes: list[tuple[str, str]] = field(default_factory=list)  # (cidr, label)
    commands: list[dict[str, Any]] = field(default_factory=list)
    credential_sources: list[str] = field(default_factory=list)
    credential_groups: dict[str, list[str]] = field(default_factory=dict)
    launcher: str = ""
    network: str = ""  # human label, e.g. "corporate VPN"
    ensure: list[list[str]] = field(default_factory=list)


@dataclass
class Result:
    name: str
    kind: str
    usable: bool
    reason: str = ""
    detail: str = ""
    fix: str = ""
    ms: int = 0
    credentials_tried: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    network_checked: bool = True

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"usable": self.usable, "reason": self.reason,
                               "ms": self.ms, "kind": self.kind}  # fmt: skip
        if self.detail:
            out["detail"] = self.detail
        if self.fix:
            out["fix"] = self.fix
        if self.credentials_tried:
            out["credentials_tried"] = self.credentials_tried
        if self.warnings:
            out["warnings"] = self.warnings
        if not self.network_checked:
            out["network_checked"] = False
        return out


# ---- collecting sources -------------------------------------------------------------
def _url_target(text: str) -> tuple[str, int] | None:
    match = _URL_RE.search(text)
    if not match:
        return None
    scheme = match.group(1).lower()
    netloc = match.group(2).rpartition("@")[2]
    if "," in netloc:  # a replica-set list: the first host is enough
        netloc = netloc.split(",")[0]
    try:
        parts = urlsplit(f"{scheme}://{netloc}")
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or "$" in host or "{" in host or "<" in host:
        return None
    port = port or SCHEME_PORTS.get(scheme)
    return (host, port) if port else None


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _add_target(src: Source, target: tuple[str, int] | None) -> None:
    if target and target not in src.targets:
        src.targets.append(target)


def _apply_requires(src: Source, requires: Any) -> None:
    for req in requires if isinstance(requires, list) else []:
        if not isinstance(req, dict):
            continue
        if req.get("network") and not src.network:
            src.network = str(req["network"])
        if "tcp" in req:
            host, _, port = str(req["tcp"]).rpartition(":")
            if host and port.isdigit():
                _add_target(src, (host, int(port)))
        if "route" in req:
            src.routes.append((str(req["route"]), str(req.get("network", ""))))
        if isinstance(req.get("command"), list) and req["command"]:
            src.commands.append(req)
        if isinstance(req.get("ensure"), list) and req["ensure"]:
            src.ensure.append([str(a) for a in req["ensure"]])


def mcp_sources(paths: HubPaths) -> list[Source]:
    out = []
    for name, entry in sorted(load_registry(paths).servers.items()):
        if name.startswith("_") or not isinstance(entry, dict):
            continue
        src = Source(name, "mcp")
        if "url" in entry:
            _add_target(src, _url_target(str(entry["url"])))
        else:
            src.launcher = str(_expand(entry.get("command", ""), paths.home))
            for text in _strings([entry.get("env", {}), entry.get("args", [])]):
                _add_target(src, _url_target(text))
        _apply_requires(src, entry.get("requires"))
        env_from = entry.get("env_from") or {}
        if isinstance(env_from, dict):
            for var, spec in env_from.items():
                ref = spec if isinstance(spec, str) else str(spec.get("from", ""))
                src.credential_groups[str(var)] = [ref]
        out.append(src)
    return out


def connection_sources(paths: HubPaths) -> list[Source]:
    from workgraph.agents.connections import _port, load_connections

    out = []
    for name, conn in sorted(load_connections(paths).items()):
        src = Source(name, "connection")
        port = _port(conn) if conn.get("hosts") else 0
        for host in conn.get("hosts") or []:
            h, _, p = str(host).partition(":")
            _add_target(src, (h, int(p) if p.isdigit() else port))
        if conn.get("url"):
            _add_target(src, _url_target(str(conn["url"])))
        _apply_requires(src, conn.get("requires"))
        src.credential_sources = creds.sources(conn)
        out.append(src)
    return out


def collect(paths: HubPaths, only: list[str] | None = None) -> list[Source]:
    sources = mcp_sources(paths) + connection_sources(paths)
    if only:
        known = {s.name for s in sources}
        unknown = sorted(set(only) - known)
        if unknown:
            raise ValueError(f"not a known source: {', '.join(unknown)}")
        sources = [s for s in sources if s.name in only]
    return sources


# ---- routing table ----------------------------------------------------------------
def _parse_destination(dest: str) -> ipaddress.IPv4Network | None:
    """netstat's abbreviated destinations: ``10.1/16``, ``127``, ``10.2.3.4``."""
    if dest == "default":
        return None
    addr, _, bits = dest.partition("/")
    octets = addr.split(".")
    if not all(o.isdigit() for o in octets) or len(octets) > 4:
        return None
    prefix = int(bits) if bits.isdigit() else 8 * len(octets)
    padded = ".".join(octets + ["0"] * (4 - len(octets)))
    try:
        return ipaddress.IPv4Network(f"{padded}/{prefix}", strict=False)
    except ValueError:
        return None


def read_routes(
    run: Callable[[list[str]], str] | None = None,
) -> list[ipaddress.IPv4Network]:
    """Non-default IPv4 routes. Instant: one ``netstat -rn``."""

    def _netstat(argv: list[str]) -> str:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=5, check=False
        )
        return done.stdout

    text = (run or _netstat)(["netstat", "-rn", "-f", "inet"])
    nets = []
    for line in text.splitlines():
        parts = line.split()
        if parts:
            net = _parse_destination(parts[0])
            if net is not None:
                nets.append(net)
    return nets


def route_covered(cidr: str, routes: list[ipaddress.IPv4Network]) -> bool:
    try:
        want = ipaddress.IPv4Network(cidr, strict=False)
    except ValueError:
        return False
    return any(want.overlaps(r) and r.prefixlen > 0 for r in routes)


# ---- probes (injectable for tests) ------------------------------------------------
Resolver = Callable[[str], str]
Connector = Callable[[str, int, float], None]
CommandRunner = Callable[[list[str], float], tuple[int, str]]


def _resolve(host: str) -> str:
    return str(socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)[0][4][0])


def _connect(host: str, port: int, timeout: float) -> None:
    with socket.create_connection((host, port), timeout=timeout):
        pass


def _run_command(argv: list[str], timeout: float) -> tuple[int, str]:
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 127, exc.__class__.__name__
    return done.returncode, (done.stdout + "\n" + done.stderr)[-400:]


def classify_output(text: str) -> str:
    low = text.lower()
    if re.search(r"\b401\b|unauthori[sz]ed", low):
        return UNAUTHORIZED
    if re.search(r"expired|re-?login|sso|mfa|token.*(invalid|stale)", low):
        return LOGIN_EXPIRED
    return CHECK_FAILED


@dataclass
class Probes:
    resolve: Resolver = _resolve
    connect: Connector = _connect
    command: CommandRunner = _run_command
    which: Callable[[str], str | None] = shutil.which
    credential_run: creds.Runner = creds._run


def _with_timeout(
    pool: ThreadPoolExecutor, fn: Callable[[], Any], timeout: float
) -> Any:
    future = pool.submit(fn)
    return future.result(timeout=timeout)


def check_source(
    paths: HubPaths,
    src: Source,
    routes: list[ipaddress.IPv4Network],
    probes: Probes,
    timeout: float,
    pool: ThreadPoolExecutor,
) -> Result:
    started = time.monotonic()
    res = Result(src.name, src.kind, usable=True)

    def block(reason: str, detail: str, fix: str) -> Result:
        res.usable, res.reason, res.detail, res.fix = False, reason, detail, fix
        res.ms = int((time.monotonic() - started) * 1000)
        return res

    need = f" (needs: {src.network})" if src.network else ""
    connect_fix = f"connect {src.network}" if src.network else "check the network/VPN"

    if src.launcher:
        exe = src.launcher
        found = Path(exe).is_file() if "/" in exe else probes.which(exe) is not None
        if not found:
            return block(
                NO_COMMAND, exe, "install it, or fix 'command' in servers.json"
            )

    groups = dict(src.credential_groups)
    if src.credential_sources:
        groups[""] = src.credential_sources
    for var, items in groups.items():
        tried = creds.try_sources(paths, items, run=probes.credential_run)
        res.credentials_tried += tried.tried
        res.warnings += tried.warnings
        if not tried.ok:
            label = f"{var}: " if var else ""
            first = items[0] if items else ""
            return block(
                MISSING_CREDENTIAL, label + tried.reason(), creds.fix_hint(first)
            )

    for cidr, label in src.routes:
        if not route_covered(cidr, routes):
            want = f" (needs: {label})" if label else need
            return block(
                NO_ROUTE, f"{cidr}{want}", f"connect {label}" if label else connect_fix
            )

    for host, port in src.targets:
        try:
            ip = _with_timeout(pool, partial(probes.resolve, host), timeout)
        except (OSError, FutureTimeout):
            return block(DNS, f"{host}{need}", connect_fix)
        try:
            probes.connect(ip, port, timeout)
        except TimeoutError:
            return block(TIMEOUT, f"{host}:{port}{need}", connect_fix)
        except ConnectionRefusedError:
            return block(REFUSED, f"{host}:{port}", "is the service running?")
        except OSError as exc:
            reason = NO_ROUTE if "unreachable" in str(exc).lower() else TIMEOUT
            return block(reason, f"{host}:{port}{need}", connect_fix)

    for req in src.commands:
        argv = [str(a) for a in req["command"]]
        code, out = probes.command(argv, float(req.get("timeout", timeout * 3)))
        if code != 0:
            reason = TIMEOUT if code == 124 else classify_output(out)
            fix = str(req.get("fix") or f"run: {' '.join(argv)}")
            return block(reason, f"{argv[0]} exit {code}", fix)

    res.network_checked = bool(src.targets or src.routes or src.commands)
    res.ms = int((time.monotonic() - started) * 1000)
    return res


def run_checks(
    paths: HubPaths,
    sources: list[Source],
    *,
    probes: Probes | None = None,
    routes: list[ipaddress.IPv4Network] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[Result]:
    probes = probes or Probes()
    if routes is None:
        try:
            routes = read_routes()
        except (OSError, subprocess.SubprocessError):
            routes = []
    workers = max(1, min(MAX_WORKERS, len(sources)))
    with (
        ThreadPoolExecutor(max_workers=workers) as outer,
        ThreadPoolExecutor(max_workers=workers) as inner,
    ):
        futures = [
            outer.submit(check_source, paths, s, routes, probes, timeout, inner)
            for s in sources
        ]
        return [f.result() for f in futures]


def preflight(
    paths: HubPaths,
    *,
    only: list[str] | None = None,
    ensure: bool = False,
    probes: Probes | None = None,
    routes: list[ipaddress.IPv4Network] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    ensure_wait: float = 60.0,
) -> list[Result]:
    probes = probes or Probes()
    sources = collect(paths, only)
    results = run_checks(paths, sources, probes=probes, routes=routes, timeout=timeout)
    if not ensure:
        return results
    by_name = {s.name: s for s in sources}
    blocked = [
        by_name[r.name] for r in results if not r.usable and by_name[r.name].ensure
    ]
    if not blocked:
        return results
    ran: set[tuple[str, ...]] = set()
    for src in blocked:
        for argv in src.ensure:
            if tuple(argv) not in ran:
                ran.add(tuple(argv))
                probes.command(argv, ensure_wait)
    again = {
        r.name: r
        for r in run_checks(
            paths, blocked, probes=probes, routes=routes, timeout=timeout
        )
    }
    return [again.get(r.name, r) for r in results]


# ---- output ------------------------------------------------------------------------
def render(results: list[Result]) -> list[str]:
    blockers = [r for r in results if not r.usable]
    usable = [r for r in results if r.usable]
    lines = []
    if blockers:
        lines.append(f"BLOCKERS ({len(blockers)})")
        for r in sorted(blockers, key=lambda r: (r.reason, r.name)):
            lines.append(f"  {r.name:28} {r.reason:18} {r.detail}")
            if r.fix:
                lines.append(f"  {'':28} fix: {r.fix}")
    checked = [r for r in usable if r.network_checked]
    unchecked = [r for r in usable if not r.network_checked]
    lines.append(f"USABLE ({len(checked)})")
    for r in sorted(checked, key=lambda r: r.name):
        note = f"  via {r.credentials_tried[-1]}" if r.credentials_tried else ""
        lines.append(f"  {r.name:28} {r.kind:10} {r.ms:>5} ms{note}")
    if unchecked:
        lines.append(
            f"NOT CHECKED ({len(unchecked)}): launcher found, but no network target "
            "is declared; add requires: [{tcp|route|command}] to check it"
        )
        lines.append("  " + ", ".join(sorted(r.name for r in unchecked)))
    for r in results:
        for w in r.warnings:
            lines.append(f"warning: {r.name}: {w}")
    return lines


def add_preflight_parser(asub: Any) -> None:
    p = asub.add_parser(
        "preflight",
        help="Which MCP servers and connections are usable now (blockers first)",
    )
    p.add_argument(
        "--only",
        action="append",
        default=[],
        help="source names (repeatable or comma-separated)",
    )
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--ensure",
        action="store_true",
        help="run each blocked source's 'ensure' command, then recheck",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="seconds per DNS/TCP check (default 3)",
    )


def cmd_preflight(args: Any, paths: HubPaths) -> int:
    only = [n.strip() for item in args.only for n in item.split(",") if n.strip()]
    results = preflight(
        paths, only=only or None, ensure=args.ensure, timeout=args.timeout
    )
    if args.json:
        print(
            json.dumps({r.name: r.to_json() for r in results}, indent=2, sort_keys=True)
        )
    else:
        print("\n".join(render(results)))
    return 1 if any(not r.usable for r in results) else 0
