# SPDX-License-Identifier: Apache-2.0
"""Lazy MCP gateway (registry name ``mcp-lazy``).

Servers named in ``"lazy"`` of ``~/.agents/mcp-scopes.json`` are no longer started
by every client at launch (sync holds them back, see mcp_scopes.py). Clients get
this one small server instead, with four tools:

- ``lazy_servers``  which on-demand servers exist and which are running
- ``lazy_search``   find a tool by words in its name or description
- ``lazy_describe`` one tool's description and input schema
- ``lazy_call``     run one tool

A real server starts on the first call that needs it (same launch command the
clients used: ``mcp run``, MCP gate and prod read-only proxy included) and stops
after ``lazy_idle_s`` seconds without a call (default 600). Before a call is
forwarded the guard classifies the real ``mcp__<server>__<tool>`` name, so a
client without a guard hook gets the same read-only decision as one with it.
Tool lists are cached in ``~/.mcp/lazy-catalog.json`` so search works without
starting anything. Standard library only; run with
``<workgraph python> -m workgraph.agents.mcp_lazy``.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

PROTOCOL = "2025-06-18"
START_TIMEOUT_S = 180.0  # prod launchers fetch secrets and open VPN-only hosts
CALL_TIMEOUT_S = float(os.environ.get("MCP_LAZY_CALL_TIMEOUT_S") or 1800)
REAP_EVERY_S = 15.0

Json = dict[str, Any]


class ServerError(RuntimeError):
    pass


class Downstream:
    """One real MCP server, started on demand, spoken to over stdio."""

    def __init__(self, name: str, argv: list[str], env: dict[str, str]) -> None:
        self.name, self.argv, self.env = name, argv, env
        self.proc: subprocess.Popen[bytes] | None = None
        self.lock = threading.Lock()  # swaps self.proc
        self.start_lock = threading.Lock()  # one start + handshake at a time
        self.write_lock = threading.Lock()
        self.count_lock = threading.Lock()
        self.ready = False
        self.reader: threading.Thread | None = None
        self.pending: dict[int, list[Any]] = {}
        self.next_id = 0
        self.in_flight = 0
        self.last_used = time.monotonic()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def ensure(self, client_info: Json, protocol: str) -> None:
        with self.start_lock:
            if self.running and self.ready:
                return
            self.stop()  # a half-started or exited process
            with self.lock:
                self.pending.clear()
                self.proc = subprocess.Popen(
                    self.argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    env=self.env,
                    # own group: stop() ends launcher, gate, proxy and server
                    start_new_session=True,
                )
                self.reader = threading.Thread(
                    target=self._read, args=(self.proc,), daemon=True
                )
                self.reader.start()
            try:
                self.request(
                    "initialize",
                    {
                        "protocolVersion": protocol,
                        "capabilities": {},
                        "clientInfo": client_info,
                    },
                    START_TIMEOUT_S,
                )
                self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except ServerError:
                self.stop()
                raise
            self.ready = True

    def busy(self, delta: int) -> None:
        with self.count_lock:
            self.in_flight += delta

    def _send(self, msg: Json) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise ServerError(f"{self.name} is not running")
        with self.write_lock:
            try:
                proc.stdin.write((json.dumps(msg) + "\n").encode())
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise ServerError(f"{self.name} closed its input: {exc}") from exc

    def request(self, method: str, params: Json, timeout: float) -> Json:
        with self.write_lock:
            self.next_id += 1
            rid = self.next_id
        slot: list[Any] = [threading.Event(), None]
        self.pending[rid] = slot
        try:
            self._send(
                {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            )
            if not slot[0].wait(timeout):
                raise ServerError(
                    f"{self.name}: no answer to {method} in {timeout:.0f} s"
                )
        finally:
            self.pending.pop(rid, None)
        reply = slot[1] or {}
        if "error" in reply:
            err = reply["error"] or {}
            raise ServerError(f"{self.name}: {err.get('message') or err}")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    def _read(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue  # a server that logs to stdout
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:  # server -> client request
                reply: Json = {"jsonrpc": "2.0", "id": msg["id"]}
                if msg["method"] == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {
                        "code": -32601,
                        "message": "not supported by mcp-lazy",
                    }
                with contextlib.suppress(ServerError):
                    self._send(reply)
                continue
            rid = msg.get("id")
            slot = self.pending.get(rid) if isinstance(rid, int) else None
            if slot is not None:
                slot[1] = msg
                slot[0].set()
        for slot in list(self.pending.values()):  # EOF: fail whoever waits
            slot[1] = {"error": {"message": f"{self.name} exited"}}
            slot[0].set()

    def stop(self) -> None:
        with self.lock:
            proc, self.proc = self.proc, None
            self.ready = False
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    proc.wait(3)
                    break
                except (OSError, subprocess.TimeoutExpired):
                    continue
        if self.reader is not None:
            self.reader.join(3)  # it ends at the child's EOF
        if proc.stdout:
            proc.stdout.close()


def _check_guard(
    paths: HubPaths, server: str, tool: str, arguments: Json
) -> str | None:
    """Refusal text, or None when the guard allows the real call."""
    try:
        from workgraph.agents import guard

        decision, _ = guard.classify(
            {"tool_name": f"mcp__{server}__{tool}", "tool_input": arguments},
            guard.load_policy(paths.home),
        )
    except Exception as exc:  # fail closed: no guard, no call
        report.exception(
            "guard", "_check_guard", exc, handled=report.Handled.FAIL_CLOSED
        )
        return f"guard unavailable ({exc.__class__.__name__}); call refused"
    if decision.severity == guard.ALLOW:
        return None
    fix = (
        decision.fix
        or "Every MCP server is read-only for agents: "
        "give the developer the exact action."
    )
    return f"refused: {decision.reason}. {fix}"


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 1}


def _summary(text: str, n: int = 160) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= n else line[: n - 1] + "…"


class Gateway:
    def __init__(
        self,
        paths: HubPaths,
        out: Callable[[Json], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.paths, self.out, self.clock = paths, out, clock
        self.client_info: Json = {"name": "mcp-lazy", "version": "1"}
        self.protocol = PROTOCOL
        self.servers: dict[str, Downstream] = {}
        self.notes: dict[str, str] = {}
        self.catalog_path = paths.mcp_dir / "lazy-catalog.json"
        self.catalog: dict[str, Json] = {}
        self.cat_lock = threading.Lock()
        self.idle_s = 600
        self.load()

    # ---- configuration -----------------------------------------------------
    def load(self) -> None:
        from workgraph.agents.mcp_clients import _expand, load_registry
        from workgraph.agents.mcp_scopes import lazy_idle_s, lazy_names
        from workgraph.agents.mcp_wrap import launch_entry

        registry = load_registry(self.paths)
        self.idle_s = lazy_idle_s(self.paths)
        home = self.paths.home
        for name in sorted(lazy_names(self.paths, registry)):
            if name in self.servers:
                continue
            entry = registry.servers[name]
            launch = launch_entry(name, entry)
            argv = [_expand(launch["command"], home)] + [
                _expand(a, home) for a in launch.get("args", [])
            ]
            env = {
                **os.environ,
                **{k: str(v) for k, v in (launch.get("env") or {}).items()},
            }
            self.servers[name] = Downstream(name, argv, env)
            self.notes[name] = _summary(str(entry.get("_note") or ""), 120)
        self.catalog = self._read_catalog()

    def _read_catalog(self) -> dict[str, Json]:
        try:
            data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        cat = data if isinstance(data, dict) else {}
        try:  # names only, from `workgraph agents mcp test`
            health = json.loads(
                (self.paths.mcp_dir / "health.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            health = {}
        for name in self.servers:
            names = (
                (health.get(name) or {}).get("tool_names")
                if isinstance(health, dict)
                else None
            )
            if name not in cat and names:
                cat[name] = {"tools": [{"name": n} for n in names], "partial": True}
        return cat

    def _write_catalog(self) -> None:
        full = {k: v for k, v in self.catalog.items() if not v.get("partial")}
        with contextlib.suppress(OSError):  # a cache: losing it costs a server start
            write_text_atomic(self.catalog_path, json.dumps(full, indent=1) + "\n")

    # ---- server lifecycle ----------------------------------------------------
    def _server(self, name: str) -> Downstream:
        if name not in self.servers:
            self.load()
        if name not in self.servers:
            known = ", ".join(sorted(self.servers)) or "none"
            raise ServerError(f"unknown on-demand server {name!r}; known: {known}")
        return self.servers[name]

    def _started(self, name: str) -> Downstream:
        ds = self._server(name)
        ds.last_used = self.clock()
        ds.ensure(self.client_info, self.protocol)
        return ds

    def tools_of(self, name: str) -> list[Json]:
        with self.cat_lock:
            entry = self.catalog.get(name)
            if entry and not entry.get("partial"):
                return list(entry.get("tools") or [])
        ds = self._started(name)
        tools: list[Json] = []
        cursor: str | None = None
        while True:
            page = ds.request(
                "tools/list", {"cursor": cursor} if cursor else {}, START_TIMEOUT_S
            )
            tools += [t for t in page.get("tools") or [] if isinstance(t, dict)]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        keep: list[Json] = [
            {k: t.get(k) for k in ("name", "description", "inputSchema") if k in t}
            for t in tools
        ]
        with self.cat_lock:
            self.catalog[name] = {
                "tools": keep,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self._write_catalog()
        return keep

    def reap(self) -> list[str]:
        """Stop servers idle longer than idle_s; returns their names."""
        now = self.clock()
        stopped = []
        for name, ds in self.servers.items():
            if ds.running and ds.in_flight == 0 and now - ds.last_used >= self.idle_s:
                ds.stop()
                stopped.append(name)
        return stopped

    def stop_all(self) -> None:
        for ds in self.servers.values():
            ds.stop()

    # ---- tools ------------------------------------------------------------
    def t_servers(self, _args: Json) -> str:
        lines = [f"idle stop after {self.idle_s // 60} min"]
        for name, ds in sorted(self.servers.items()):
            n = len((self.catalog.get(name) or {}).get("tools") or [])
            state = "running" if ds.running else "stopped"
            lines.append(
                f"{name} [{state}, {n} tools] {self.notes.get(name, '')}".rstrip()
            )
        return "\n".join(lines)

    def t_search(self, args: Json) -> str:
        query = _words(str(args.get("query") or ""))
        pattern = str(args.get("server") or "*")
        limit = max(1, min(int(args.get("limit") or 15), 50))
        names = [n for n in sorted(self.servers) if fnmatch.fnmatchcase(n, pattern)]
        if pattern in self.servers:  # one named server: load its full list
            self.tools_of(pattern)
        hits: list[tuple[int, str, Json]] = []
        uncached = []
        for name in names:
            entry = self.catalog.get(name)
            if not entry:
                uncached.append(name)
                continue
            for tool in entry.get("tools") or []:
                name_w = _words(str(tool.get("name", "")))
                desc_w = _words(str(tool.get("description", "")))
                score = (
                    3 * len(query & name_w)
                    + len(query & desc_w)
                    + len(query & _words(name))
                )
                if score or not query:
                    hits.append((score, name, tool))
        hits.sort(key=lambda h: (-h[0], h[1], str(h[2].get("name"))))
        rows = [
            {
                "server": s,
                "tool": t.get("name"),
                "summary": _summary(str(t.get("description") or "")),
            }
            for _, s, t in hits[:limit]
        ]
        out: Json = {"tools": rows}
        if uncached:
            out["not_cached"] = uncached
            out["hint"] = "lazy_search with server=<name> loads that server's tool list"
        return json.dumps(out, indent=1)

    def t_describe(self, args: Json) -> str:
        server, tool = str(args.get("server") or ""), str(args.get("tool") or "")
        for t in self.tools_of(server):
            if t.get("name") == tool:
                return json.dumps({"server": server, **t}, indent=1)
        raise ServerError(f"{server} has no tool {tool!r}")

    def _missing_required(self, server: str, tool: str, arguments: Json) -> Json | None:
        """Error with the tool's input schema when a required argument is absent.

        Uses the cached tool list only (never starts a server); a tool that is not
        fully cached is forwarded unchanged. Saves the agent a failed round trip
        plus a separate lazy_describe.
        """
        with self.cat_lock:
            entry = self.catalog.get(server) or {}
            if entry.get("partial"):
                return None
            spec = next(
                (t for t in entry.get("tools") or [] if t.get("name") == tool), None
            )
        schema = (spec or {}).get("inputSchema") or {}
        required = schema.get("required") if isinstance(schema, dict) else None
        missing = [
            r for r in required or [] if isinstance(r, str) and r not in arguments
        ]
        if not missing:
            return None
        text = (
            f"{server} {tool}: missing required argument(s) {', '.join(missing)}; "
            "nothing was sent. Input schema: "
            + json.dumps(schema, separators=(",", ":"))
        )
        return {"content": [{"type": "text", "text": text}], "isError": True}

    def t_call(self, args: Json) -> Json:
        server, tool = str(args.get("server") or ""), str(args.get("tool") or "")
        arguments = args.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise ServerError("arguments must be an object")
        ds = self._server(server)
        refusal = _check_guard(self.paths, server, tool, arguments)
        if refusal:
            return {"content": [{"type": "text", "text": refusal}], "isError": True}
        missing = self._missing_required(server, tool, arguments)
        if missing:
            return missing
        ds.busy(1)
        try:
            self._started(server)
            result = ds.request(
                "tools/call", {"name": tool, "arguments": arguments}, CALL_TIMEOUT_S
            )
        finally:
            ds.busy(-1)
            ds.last_used = self.clock()
        return result

    # ---- MCP server side ---------------------------------------------------
    def tool_specs(self) -> list[Json]:
        idle = f"{self.idle_s // 60} idle minutes"
        srv = {"type": "string", "description": "server name, e.g. acme-mongo-qa"}
        return [
            {
                "name": "lazy_servers",
                "description": "List the on-demand MCP servers and whether each runs. "
                f"They start on first use and stop after {idle}.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "lazy_search",
                "description": "Find tools of the on-demand servers by words in "
                "their name or description.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "server": {
                            "type": "string",
                            "description": "name or glob, e.g. acme-mongo-*",
                        },
                        "limit": {"type": "integer"},
                    },
                },
            },
            {
                "name": "lazy_describe",
                "description": "Description and input schema of one tool of an "
                "on-demand server.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"server": srv, "tool": {"type": "string"}},
                    "required": ["server", "tool"],
                },
            },
            {
                "name": "lazy_call",
                "description": "Run one tool of an on-demand server (starts it if "
                "needed). Read-only: the guard refuses write tools.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "server": srv,
                        "tool": {"type": "string"},
                        "arguments": {"type": "object"},
                    },
                    "required": ["server", "tool"],
                },
            },
        ]

    def instructions(self) -> str:
        names = ", ".join(sorted(self.servers)) or "none"
        return (
            f"On-demand MCP servers (not started until used): {names}. "
            "Find a tool with lazy_search, read its arguments with lazy_describe, "
            "run it with lazy_call. Same guardrails as calling the server directly "
            "(MCP gate, prod read-only)."
        )

    def call_tool(self, name: str, args: Json) -> Json:
        handlers: dict[str, Callable[[Json], Any]] = {
            "lazy_servers": self.t_servers,
            "lazy_search": self.t_search,
            "lazy_describe": self.t_describe,
            "lazy_call": self.t_call,
        }
        if name not in handlers:
            return {
                "content": [{"type": "text", "text": f"unknown tool {name}"}],
                "isError": True,
            }
        try:
            result = handlers[name](args or {})
        except ServerError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        if isinstance(result, dict):
            return result
        return {"content": [{"type": "text", "text": str(result)}]}

    def handle(self, msg: Json) -> Json | None:
        """Answer one client message; None for notifications."""
        method, rid = msg.get("method"), msg.get("id")
        if rid is None:
            return None
        params = msg.get("params") or {}
        if method == "initialize":
            info = params.get("clientInfo")
            if isinstance(info, dict) and info.get("name"):
                # Keep the client's name: the MCP gate budgets and audits per client.
                self.client_info = {
                    "name": str(info["name"]),
                    "version": f"{info.get('version', '')}+mcp-lazy",
                }
            self.protocol = str(params.get("protocolVersion") or PROTOCOL)
            result: Json = {
                "protocolVersion": self.protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mcp-lazy", "version": "1"},
                "instructions": self.instructions(),
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.tool_specs()}
        elif method == "tools/call":
            result = self.call_tool(
                str(params.get("name")), params.get("arguments") or {}
            )
        else:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"{method} not supported"},
            }
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve(paths: HubPaths | None = None, stdin: Any = None, stdout: Any = None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    lock = threading.Lock()

    def out(msg: Json) -> None:
        with lock:
            stdout.write((json.dumps(msg) + "\n").encode())
            stdout.flush()

    gw = Gateway(paths or HubPaths.default(), out)
    done = threading.Event()

    def reaper() -> None:
        while not done.wait(REAP_EVERY_S):
            gw.reap()

    threading.Thread(target=reaper, daemon=True).start()

    def answer(msg: Json) -> None:
        reply = gw.handle(msg)
        if reply is not None:
            out(reply)

    try:
        for raw in stdin:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("method") == "tools/call":  # slow: never block other requests
                threading.Thread(target=answer, args=(msg,), daemon=True).start()
            else:
                answer(msg)
    finally:
        done.set()
        gw.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
