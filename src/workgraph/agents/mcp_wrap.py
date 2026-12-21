# SPDX-License-Identifier: Apache-2.0
"""Run a registry server behind the read-only proxy and/or the gate (C3, C4).

``agents mcp run NAME`` calls :func:`run_wrapped` instead of ``exec`` when the
entry's risk block asks for it (:func:`needs_wrap`):

- read-only proxy: ``access: read-only`` with ``enforced_by: proxy``, or any
  production environment (``prod``, ``production``, ...);
- gate: ``gate: true``;
- query-cost guard (E16, ADR-0072): behind the read-only proxy when the
  server's profile maps to a store kind, or when the entry sets
  ``workgraph.query_guard.store``.

Both run in this one python process (``mcp_proxy.Relay``), which relays stdio
between the client and the child server.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sys
import threading
import time
from functools import partial
from types import FrameType
from typing import Any

from workgraph import featurelog
from workgraph.agents import mcp_reach
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_gate import GateSession
from workgraph.agents.mcp_gate_cli import run_cli
from workgraph.agents.mcp_proxy import (
    AllowList,
    Relay,
    find_profile,
    load_profiles,
    readonly_log,
    resolve_allowlist,
)
from workgraph.agents.mcp_risk import is_production, risk
from workgraph.agents.query_guard.guard import QueryGuard, resolve_guard
from workgraph.agents.result_shaping import Shaper


# ---- launch-time secrets ------------------------------------------------------------
def launch_entry(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    """What clients run. ``env_from`` entries and entries that need the
    read-only proxy or the gate go through ``mcp run``."""
    if "url" in entry or not (entry.get("env_from") or needs_wrap(entry)):
        return entry
    from workgraph.daemon import resolve_workgraph_executable

    exe = resolve_workgraph_executable()
    out: dict[str, Any] = {
        "command": exe[0],
        "args": [*exe[1:], "agents", "mcp", "run", name],
    }
    if entry.get("env"):
        out["env"] = entry["env"]
    return out


def wrap_modes(entry: dict[str, Any]) -> tuple[bool, bool]:
    """(read-only proxy, gate) for a registry entry."""
    block = risk(entry)
    # Production needs something that enforces read-only: the server's own
    # read-only flag (``server-flag``) or this proxy. Everything else is proxied.
    readonly = (
        block.get("access") == "read-only" and block.get("enforced_by") == "proxy"
    ) or (is_production(entry) and block.get("enforced_by") != "server-flag")
    return readonly, block.get("gate") is True


def needs_wrap(entry: dict[str, Any]) -> bool:
    # ``files_from`` (B4.2): secret files exist only while the server runs, so
    # the relay stays in this process to remove them when the server exits.
    # ``shape: true`` (E15): run through the relay so result-shaping rules apply.
    return "command" in entry and (
        any(wrap_modes(entry))
        or bool(entry.get("files_from"))
        or risk(entry).get("shape") is True
        or _guard_store(entry) not in ("", "none")
    )


def _guard_store(entry: dict[str, Any]) -> str:
    block = risk(entry).get("query_guard")
    store = block.get("store") if isinstance(block, dict) else None
    return store if isinstance(store, str) else ""


def _read_tools(paths: HubPaths, name: str, entry: dict[str, Any]) -> frozenset[str]:
    """Allow-listed tools of the matching profile count as reads for the gate."""
    profiles = load_profiles(paths)
    pname = find_profile(profiles, name, entry)
    allow = profiles.get(pname, {}).get("allow") if pname else None
    return frozenset(str(t) for t in allow) if isinstance(allow, list) else frozenset()


def run_wrapped(
    paths: HubPaths, name: str, entry: dict[str, Any], env: dict[str, str]
) -> int:
    """Relay stdio to the server with the proxy and/or gate in front of it.

    ``entry['command']`` and ``entry['args']`` must already be expanded.
    """
    readonly, gated = wrap_modes(entry)
    allow: AllowList | None = None
    if readonly:
        allow, why = resolve_allowlist(paths, name, entry)
        if allow is None:
            print(
                f"mcp run {name}: the read-only proxy is required but {why}. "
                "Not starting the server.",
                file=sys.stderr,
            )
            return 2
    guard: QueryGuard | None = None
    profile = find_profile(load_profiles(paths), name, entry)
    guard, why = resolve_guard(paths, name, entry, profile=profile, readonly=readonly)
    if why:
        print(
            f"mcp run {name}: the query-cost guard is configured but {why}. "
            "Not starting the server.",
            file=sys.stderr,
        )
        return 2
    gate: GateSession | None = None
    if gated:
        envs = [str(e) for e in risk(entry).get("environments") or []]
        reads = allow.allow if allow is not None else _read_tools(paths, name, entry)
        gate = GateSession(paths, name, envs, reads)
    sink = (
        gate.audit_refusal if gate is not None else partial(_log_refusal, paths, name)
    )
    relay = Relay(
        cmd=[str(entry["command"]), *(str(a) for a in entry.get("args") or [])],
        env=env,
        name=name,
        readonly=allow,
        gate=gate,
        on_refusal=sink,
        shaper=Shaper.load(paths, name),
        guard=guard,
    )
    return _serve(relay)


def _serve(relay: Relay) -> int:
    """Run the relay until the client or the server ends the session.

    The command is marked as a server in the feature log (its client ends
    it, often with SIGKILL: not a stall), and the server's own exit code is
    noted when the relay reports the session's end as clean."""
    featurelog.serving()
    old: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():

        def stop(_signum: int, _frame: FrameType | None) -> None:
            relay.stop()

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            old[sig] = signal.signal(sig, stop)
    started = time.monotonic()
    try:
        rc = relay.run()
        server_rc = getattr(relay, "server_rc", None)
        if server_rc not in (None, rc):
            featurelog.note(server_rc=server_rc, ended_by="client")
        elif rc != 0:  # the server ended on its own: its last words say why
            said = list(getattr(relay, "stderr_tail", ()))
            why = _unreachable(relay)
            if why:  # the network, not the server: held, not a failure
                featurelog.held(f"MCP server exited {rc}: {why}")
            featurelog.reason(
                *(said or [
                    f"MCP server exited {rc} on its own after "
                    f"{time.monotonic() - started:.0f} s and printed no error"
                ])
            )  # fmt: skip
        return rc
    finally:
        for signum, handler in old.items():
            signal.signal(signum, handler)
        with contextlib.suppress(OSError, ValueError):  # the client has gone
            sys.stdout.flush()


def _unreachable(relay: Relay) -> str:
    """Why a host from the server's environment could not be reached, or ""."""
    try:
        env = getattr(relay, "env", None)
        return mcp_reach.unreachable(env if env is not None else dict(os.environ))
    except Exception:  # c) a check must never change how the session ends
        from workgraph import report

        report.exception(
            "mcp-wrap",
            "check host reachability",
            handled=report.Handled.HOOK_MUST_NOT_BLOCK,
        )
        return ""


def run_gated_command(
    paths: HubPaths,
    name: str,
    environments: list[str],
    cmd: list[str],
    env: dict[str, str] | None = None,
) -> int:
    """Relay stdio to any server command behind the gate only.

    For launcher scripts that build their own command line (and may chain
    their own read-only proxy): ``agents mcp wrap --name N --env E -- CMD``.
    The gate's budget, breaker, stored results and audit are shared with
    every other gated server through ``~/.mcp/gate``.
    """
    if not cmd:
        print(f"mcp wrap {name}: no server command after --", file=sys.stderr)
        return 2
    gate = GateSession(paths, name, [e for e in environments if e])
    relay = Relay(
        cmd=cmd,
        env=env,
        name=name,
        gate=gate,
        on_refusal=gate.audit_refusal,
        shaper=Shaper.load(paths, name),
    )
    return _serve(relay)


def cmd_wrap(args: argparse.Namespace, paths: HubPaths) -> int:
    cmd = list(args.server_cmd or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    return run_gated_command(paths, args.name, list(args.env or []), cmd)


def _log_refusal(
    paths: HubPaths, name: str, tool: str | None, _args: dict[str, Any], reason: str
) -> None:
    readonly_log(paths, name, tool, reason)


# ---- CLI: workgraph agents gate ... --------------------------------------------------
def add_gate_parser(asub: Any) -> argparse.ArgumentParser:
    gate: argparse.ArgumentParser = asub.add_parser(
        "gate", help="MCP gate: shared budget, breaker and audit trail"
    )
    gsub = gate.add_subparsers(dest="gate_command", required=True)
    gsub.add_parser("status", help="Policy, buckets, running calls, breakers")
    report = gsub.add_parser("report", help="Decisions per client, server, env")
    report.add_argument("--since", default="24h", help="30m, 24h, 7d ...")
    gsub.add_parser("verify", help="Check the hash chain of the audit trail")
    tail = gsub.add_parser("tail", help="Last audit records")
    tail.add_argument("-n", type=int, default=20)
    gsub.add_parser("policy", help="Print the effective policy")
    reset = gsub.add_parser("reset-breaker", help="Close a server's circuit breaker")
    reset.add_argument("name")
    return gate


def cmd_gate(args: argparse.Namespace, paths: HubPaths) -> int:
    return run_cli(args, paths)
