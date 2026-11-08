# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents mcp test``: does a registered MCP server really work?

For a stdio server: start it exactly as a client would (the exported command,
so launch-time secret references resolve the same way), send ``initialize``,
``notifications/initialized`` and ``tools/list`` (following pagination), then
stop it. Each server runs in its own process group with a deadline; the group
is killed afterwards, so a launcher that forks cannot leave children behind.

Before starting anything, ``requires`` preconditions are checked (a TCP
connect to each ``host:port``). A server whose host cannot be reached is
reported as **unreachable** — "needs: corporate VPN" — not as broken, because
that is what the developer has to fix.

A timeout is retried once; a server that only answers on the retry is marked
**flaky**. Results go to ``~/.mcp/health.json`` (mode 0600) with a hash of the
entry, so the doctor can tell "tested" from "changed since it was tested".
Error text is redacted before it is stored or printed.

Servers held for approval (``_pending``, from repo files) are never started.
Remote (``url``) servers are reported as "not probed": their clients own the
auth flow.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_clients import Entry, _expand, load_registry
from workgraph.agents.secrets import URL_CREDENTIALS_RE, VALUE_RE

PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TIMEOUT = 30.0
MAX_PARALLEL = 4
MAX_PAGES = 20

OK = "ok"
FAILED = "failed"
UNREACHABLE = "unreachable"
NOT_PROBED = "not_probed"


@dataclass
class ProbeResult:
    name: str
    status: str
    tools: int = 0
    tool_names: list[str] = field(default_factory=list)
    seconds: float = 0.0
    error: str = ""
    flaky: bool = False
    checked_at: str = ""
    entry_sha: str = ""
    call_output: str = ""


def health_path(paths: HubPaths) -> Path:
    return paths.mcp_dir / "health.json"


def entry_sha(entry: Entry) -> str:
    """Hash of the parts that decide how the server starts."""
    keys = ("command", "args", "env", "env_from", "url", "headers", "requires")
    stable = {k: entry.get(k) for k in keys if k in entry}
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()[:16]


_INLINE_SECRET = re.compile(
    r"(?i)((?:pass(?:word)?|secret|token|api[_-]?key)\s*[:=]\s*)\S+"
)


def redact(text: str) -> str:
    text = VALUE_RE.sub("[redacted]", text)
    text = URL_CREDENTIALS_RE.sub("://[redacted]@", text)
    return _INLINE_SECRET.sub(r"\1[redacted]", text)[:300]


# ---- preconditions ---------------------------------------------------------------
def check_requires(
    entry: Entry, connect: Callable[[str, int], None] | None = None
) -> str | None:
    """None when every ``requires`` target answers, else a reason."""
    reqs = entry.get("requires") or []
    connect = connect or _tcp_connect
    for req in reqs if isinstance(reqs, list) else []:
        if not isinstance(req, dict) or "tcp" not in req:
            continue
        host, _, port = str(req["tcp"]).rpartition(":")
        try:
            connect(host, int(port))
        except (OSError, ValueError) as exc:
            need = f" (needs: {req['network']})" if req.get("network") else ""
            return f"cannot reach {req['tcp']}{need}: {exc.__class__.__name__}"
    return None


def _tcp_connect(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=3):
        pass


# ---- stdio JSON-RPC session -------------------------------------------------------
class _Session:
    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        # Closed in close(); the session outlives any single with-block.
        self.stderr = tempfile.TemporaryFile()  # noqa: SIM115
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr,
            env=env,
            start_new_session=True,  # own process group: killed as a whole
            text=True,
            bufsize=1,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.next_id = 0

    def _read(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        except (OSError, ValueError):
            pass  # pipe closed during shutdown
        self.lines.put(None)

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any], deadline: float) -> Any:
        self.next_id += 1
        rid = self.next_id
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no answer to {method}")
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty as exc:
                raise TimeoutError(f"no answer to {method}") from exc
            if line is None:
                raise RuntimeError(
                    f"server exited during {method}: {self.last_stderr()}"
                )
            try:
                message = json.loads(line)
            except ValueError:
                continue  # some servers log to stdout; ignore non-JSON lines
            if message.get("id") != rid:
                continue  # notifications, or answers to other requests
            if "error" in message:
                err = message["error"]
                raise RuntimeError(f"{method}: {err.get('message', err)}")
            return message.get("result")

    def last_stderr(self) -> str:
        self.stderr.seek(0)
        lines = [
            ln.strip()
            for ln in self.stderr.read().decode("utf-8", "replace").splitlines()
            if ln.strip()
        ]
        return lines[-1] if lines else ""

    def close(self) -> None:
        """Stop the whole process group, then release every pipe and file."""
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                # The group, not just the leader: a launcher may have forked.
                os.killpg(self.proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                self.proc.wait(timeout=2)
                break
            except subprocess.TimeoutExpired:
                continue
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=5)
        self.reader.join(timeout=5)
        if self.proc.stdout:
            self.proc.stdout.close()
        self.stderr.close()


def _argv_env(
    name: str, entry: Entry, paths: HubPaths
) -> tuple[list[str], dict[str, str]]:
    from workgraph.agents.mcp_admin import launch_entry  # avoid an import cycle

    launched = launch_entry(name, entry)
    command = str(_expand(launched["command"], paths.home))
    args = [str(_expand(a, paths.home)) for a in launched.get("args", [])]
    env = {**os.environ, **{k: str(v) for k, v in (launched.get("env") or {}).items()}}
    return [command, *args], env


def _session_once(
    name: str,
    entry: Entry,
    paths: HubPaths,
    timeout: float,
    call: tuple[str, dict[str, Any]] | None,
) -> ProbeResult:
    argv, env = _argv_env(name, entry, paths)
    started = time.monotonic()
    deadline = started + timeout
    session = _Session(argv, env)
    try:
        session.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "workgraph-mcp-test", "version": "1"},
            },
            deadline,
        )
        session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        names: list[str] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            params = {"cursor": cursor} if cursor else {}
            page = session.request("tools/list", params, deadline) or {}
            names += [str(t.get("name")) for t in page.get("tools") or []]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        output = ""
        if call is not None:
            tool, arguments = call
            result = session.request(
                "tools/call", {"name": tool, "arguments": arguments}, deadline
            )
            texts = [
                str(c.get("text", ""))
                for c in (result or {}).get("content") or []
                if isinstance(c, dict)
            ]
            output = "\n".join(texts)[:4000]
        return ProbeResult(
            name,
            OK,
            tools=len(names),
            tool_names=sorted(names),
            seconds=round(time.monotonic() - started, 2),
            call_output=output,
        )
    finally:
        session.close()


def probe_server(
    name: str,
    entry: Entry,
    paths: HubPaths,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    call: tuple[str, dict[str, Any]] | None = None,
    connect: Callable[[str, int], None] | None = None,
) -> ProbeResult:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    sha = entry_sha(entry)
    if "url" in entry:
        return ProbeResult(name, NOT_PROBED, checked_at=stamp, entry_sha=sha,
                           error="remote server: its client handles auth")  # fmt: skip
    unreachable = check_requires(entry, connect)
    if unreachable:
        return ProbeResult(name, UNREACHABLE, checked_at=stamp, entry_sha=sha,
                           error=redact(unreachable))  # fmt: skip
    attempts = 0
    while True:
        attempts += 1
        started = time.monotonic()
        try:
            result = _session_once(name, entry, paths, timeout, call)
            result.flaky = attempts > 1
            result.checked_at, result.entry_sha = stamp, sha
            return result
        except TimeoutError as exc:
            if attempts < 2:
                continue
            error = f"timed out after {timeout:.0f}s twice ({exc})"
        except (OSError, RuntimeError, ValueError) as exc:
            error = str(exc)
        return ProbeResult(
            name,
            FAILED,
            seconds=round(time.monotonic() - started, 2),
            error=redact(error),
            checked_at=stamp,
            entry_sha=sha,
        )


# ---- health store ------------------------------------------------------------------
def load_health(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(health_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_health(paths: HubPaths, results: list[ProbeResult]) -> None:
    data = load_health(paths)
    for r in results:
        record = asdict(r)
        record.pop("call_output", None)
        record.pop("name", None)
        data[r.name] = record
    path = health_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def probe_registry(
    paths: HubPaths,
    names: list[str] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    connect: Callable[[str, int], None] | None = None,
) -> list[ProbeResult]:
    servers = load_registry(paths).servers
    unknown = sorted(set(names or []) - set(servers))
    if unknown:
        raise ValueError(f"not in the registry: {', '.join(unknown)}")
    chosen = [(n, servers[n]) for n in (names or sorted(servers))]
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        results = list(
            pool.map(
                lambda item: probe_server(
                    item[0], item[1], paths, timeout=timeout, connect=connect
                ),
                chosen,
            )
        )
    save_health(paths, results)
    return results
