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
    # Compared with the last passing test and the proxy allow-list (B3.3).
    # Shown by `mcp test`, never stored.
    tools_added: list[str] = field(default_factory=list)
    tools_removed: list[str] = field(default_factory=list)
    allow_missing: list[str] = field(default_factory=list)
    not_allowed: list[str] = field(default_factory=list)


TRANSIENT = ("call_output", "name", "tools_added", "tools_removed",
             "allow_missing", "not_allowed")  # fmt: skip
KEPT = ("readonly_proof",)  # written by prove_readonly, kept across tests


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
        try:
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
        except BaseException:
            self.stderr.close()  # the server never started: nothing else to free
            raise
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
        message = self.exchange(method, params, deadline)
        if "error" in message:
            err = message["error"]
            raise RuntimeError(f"{method}: {err.get('message', err)}")
        return message.get("result")

    def exchange(
        self, method: str, params: dict[str, Any], deadline: float
    ) -> dict[str, Any]:
        """Send one request; return the whole answer (``result`` or ``error``)."""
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
            if not isinstance(message, dict) or message.get("id") != rid:
                continue  # notifications, or answers to other requests
            return message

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
    if launched is not entry:
        # `workgraph agents mcp run NAME` must read this hub, not the default.
        env["WORKGRAPH_HUB_HOME"] = str(paths.home)
    return [command, *args], env


def _start_and_list(session: _Session, deadline: float) -> list[dict[str, Any]]:
    """``initialize``, ``notifications/initialized``, then every tools/list page."""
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
    tools: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        params = {"cursor": cursor} if cursor else {}
        page = session.request("tools/list", params, deadline) or {}
        tools += [t for t in page.get("tools") or [] if isinstance(t, dict)]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return tools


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
        names = [str(t.get("name")) for t in _start_and_list(session, deadline)]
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
    """Store results. ``tools_list`` (sorted names) is replaced only by a
    passing test, so a failed test keeps the last known list."""
    data = load_health(paths)
    for r in results:
        record = asdict(r)
        for key in TRANSIENT:
            record.pop(key, None)
        raw = data.get(r.name)
        previous: dict[str, Any] = raw if isinstance(raw, dict) else {}
        for key in KEPT:
            if key in previous:
                record[key] = previous[key]
        if r.status == OK:
            record["tools_list"] = sorted(set(r.tool_names))
        elif "tools_list" in previous:
            record["tools_list"] = previous["tools_list"]
        data[r.name] = record
    _write_health(paths, data)


def _write_health(paths: HubPaths, data: dict[str, Any]) -> None:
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
    for res in results:
        if res.status == OK:
            res.tools_added, res.tools_removed = tool_changes(
                paths, res.name, res.tool_names
            )
            res.allow_missing, res.not_allowed = allowlist_gaps(
                paths, res.name, res.tool_names
            )
    save_health(paths, results)
    return results


# ---- offline tool listing (B3.3) -------------------------------------------------
def tool_changes(
    paths: HubPaths, name: str, new_names: list[str]
) -> tuple[list[str], list[str]]:
    """(added, removed) against the last passing test; both empty the first time."""
    previous = load_health(paths).get(name) or {}
    old = previous.get("tools_list") if isinstance(previous, dict) else None
    if not isinstance(old, list):
        return [], []
    before, after = {str(n) for n in old}, set(new_names)
    return sorted(after - before), sorted(before - after)


def allowlist_gaps(
    paths: HubPaths, name: str, names: list[str]
) -> tuple[list[str], list[str]]:
    """(allowed_but_missing, exposed_but_not_allowed) for a server that has a
    read-only allow-list; both empty when it has none. Behind the proxy the
    listing is already filtered, so only the first can be non-empty there."""
    from workgraph.agents.mcp_proxy import resolve_allowlist

    entry = load_registry(paths).servers.get(name)
    if not isinstance(entry, dict):
        return [], []
    allow, _why = resolve_allowlist(paths, name, entry)
    if allow is None:
        return [], []
    listed = set(names)
    return sorted(allow.allow - listed), sorted(listed - allow.allow)


def describe_tool_changes(res: ProbeResult) -> list[str]:
    """Lines for ``mcp test`` output (empty when nothing changed)."""
    lines = []
    for label, items in (
        ("new tools since the last test", res.tools_added),
        ("tools gone since the last test", res.tools_removed),
        ("allow-listed but not offered", res.allow_missing),
        ("offered but not allow-listed", res.not_allowed),
    ):
        if items:
            lines.append(f"    {label}: {', '.join(items)}")
    return lines


# ---- prove read-only (B3.2) --------------------------------------------------------
PASS = "pass"
FAIL = "fail"
INCONCLUSIVE = "inconclusive"
REFUSED_TO_RUN = "refused_to_run"
ERROR = "error"

PROBE_TARGET = "workgraph_readonly_probe_nonexistent"
PROBE_SQL = f"DELETE FROM {PROBE_TARGET} WHERE 1=0"
SYNTHETIC_TOOL = "workgraph_readonly_probe_delete"
# Least harmful first: removing something that does not exist is a no-op;
# creating something is a real write if nothing refuses it.
_WRITE_RANKS: tuple[frozenset[str], ...] = (
    frozenset({"delete", "del", "remove", "rem", "hdel", "srem", "zrem", "xdel",
               "unlink", "drop", "truncate", "purge", "destroy"}),
    frozenset({"exec", "execute", "sql", "statement"}),
    frozenset({"update", "upsert", "patch", "modify", "alter", "rename", "replace",
               "merge", "expire"}),
    frozenset({"set", "put", "write", "hset", "lpush", "rpush", "lpop", "rpop",
               "sadd", "zadd", "xadd", "publish", "send", "post", "push"}),
    frozenset({"create", "insert", "add", "new", "import", "upload"}),
)  # fmt: skip
_SQL_ARG_RE = re.compile(r"(?i)^(sql|query|statement|stmt|command)$")


def _tokens(name: str) -> list[str]:
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return [t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t]


def write_rank(name: str) -> int | None:
    """Rank of a write-looking tool name (lower = less harmful), else None."""
    tokens = _tokens(name)
    if "run" in tokens and "sql" in tokens:
        return 1
    for rank, words in enumerate(_WRITE_RANKS):
        if any(t in words for t in tokens):
            return rank
    return None


def harmless_arguments(tool: dict[str, Any]) -> dict[str, Any] | None:
    """Arguments that point at something that does not exist.

    None when the tool takes no required argument: a write without a target
    (``drop``, ``flushdb``) could act on everything, so it is never called
    unless the proxy refuses it first.
    """
    schema = tool.get("inputSchema") or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    props = props if isinstance(props, dict) else {}
    required = schema.get("required") if isinstance(schema, dict) else None
    required = [str(r) for r in required] if isinstance(required, list) else []
    if not required:
        return None
    return {key: _placeholder(key, props.get(key) or {}) for key in required}


def _placeholder(key: str, prop: Any) -> Any:
    kind = prop.get("type") if isinstance(prop, dict) else None
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    if kind in ("integer", "number"):
        return 0
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object":
        return {"_id": PROBE_TARGET}  # a filter that matches nothing
    if _SQL_ARG_RE.match(key):
        return PROBE_SQL
    return PROBE_TARGET


@dataclass
class ReadonlyProof:
    name: str
    status: str
    tool: str = ""
    refused_by: str = ""  # "proxy" | "server"
    note: str = ""
    tool_names: list[str] = field(default_factory=list)
    checked_at: str = ""

    @property
    def passed(self) -> bool:
        return self.status == PASS


def _plan_call(
    tools: list[dict[str, Any]],
    allow: Any,
    production: bool,
) -> tuple[str, dict[str, Any]] | ReadonlyProof:
    """The (tool, arguments) to try, or a finished result."""
    ranked = sorted(
        (t for t in tools if write_rank(str(t.get("name"))) is not None),
        key=lambda t: (write_rank(str(t.get("name"))), str(t.get("name"))),
    )
    unsafe: list[str] = []
    for tool in ranked:
        tname = str(tool.get("name"))
        arguments = harmless_arguments(tool)
        call_args: dict[str, Any] = arguments or {}
        params = {"name": tname, "arguments": call_args}
        refused_locally = allow is not None and bool(allow.refusal(params))
        if allow is not None and not refused_locally and production:
            return ReadonlyProof(
                "", FAIL, tool=tname,
                note=f"the read-only allow-list lets write-looking tool "
                f"{tname!r} through; not called on a production server",
            )  # fmt: skip
        if arguments is None and not refused_locally:
            unsafe.append(tname)
            continue
        return tname, call_args
    if allow is not None:
        # The proxy hides tools that are not allow-listed, so a clean listing
        # proves little. Ask for a write the proxy must refuse.
        if allow.kind == "sql":
            listed = {str(t.get("name")) for t in tools}
            sql_tool = next((t for t in sorted(allow.allow) if t in listed), None)
            if sql_tool is not None:
                return sql_tool, {allow.sql_args[0]: PROBE_SQL}
        return SYNTHETIC_TOOL, {"target": PROBE_TARGET}
    if unsafe:
        return ReadonlyProof(
            "", INCONCLUSIVE, tool=unsafe[0],
            note="write tools take no target argument, so no call is harmless: "
            + ", ".join(unsafe),
        )  # fmt: skip
    return ReadonlyProof("", PASS, note="no write tools exposed")


def prove_readonly(
    paths: HubPaths,
    name: str,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    connect: Callable[[str, int], None] | None = None,
    record: bool = True,
) -> ReadonlyProof:
    """Call one write tool with harmless arguments; PASS only when refused.

    The server starts the way clients start it (``launch_entry``): through
    ``workgraph agents mcp run`` and so through the read-only proxy when the
    entry needs it. A production server is refused unless the proxy will be in
    front. The result is stored under ``readonly_proof`` in ``health.json``.
    """
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    entry = load_registry(paths).servers.get(name)
    proof = _prove(paths, name, entry, timeout, connect)
    proof.name, proof.checked_at = name, stamp
    if record and isinstance(entry, dict):
        data = load_health(paths)
        raw = data.get(name)
        rec: dict[str, Any] = raw if isinstance(raw, dict) else {}
        rec["readonly_proof"] = {
            "status": proof.status,
            "tool": proof.tool,
            "refused_by": proof.refused_by,
            "note": proof.note,
            "checked_at": stamp,
            "entry_sha": entry_sha(entry),
        }
        data[name] = rec
        _write_health(paths, data)
    return proof


def _prove(
    paths: HubPaths,
    name: str,
    entry: Entry | None,
    timeout: float,
    connect: Callable[[str, int], None] | None,
) -> ReadonlyProof:
    from workgraph.agents.mcp_admin import is_production
    from workgraph.agents.mcp_proxy import REFUSED_CODE, resolve_allowlist
    from workgraph.agents.mcp_wrap import wrap_modes

    if not isinstance(entry, dict) or "command" not in entry:
        return ReadonlyProof(name, ERROR, note="no stdio server with this name")
    if entry.get("_pending"):
        return ReadonlyProof(name, REFUSED_TO_RUN, note="held for approval")
    proxied = wrap_modes(entry)[0]
    production = is_production(entry)
    if production and not proxied:
        return ReadonlyProof(
            name, REFUSED_TO_RUN,
            note="production server without the read-only proxy in front; "
            "set workgraph.enforced_by to 'proxy' or test a non-production copy",
        )  # fmt: skip
    allow = None
    if proxied:
        allow, why = resolve_allowlist(paths, name, entry)
        if allow is None:
            return ReadonlyProof(name, FAIL, note=f"proxy cannot start: {why}")
    unreachable = check_requires(entry, connect)
    if unreachable:
        return ReadonlyProof(name, ERROR, note=redact(unreachable))
    argv, env = _argv_env(name, entry, paths)
    deadline = time.monotonic() + timeout
    try:
        session = _Session(argv, env)
    except OSError as exc:
        return ReadonlyProof(name, ERROR, note=redact(str(exc)))
    try:
        tools = _start_and_list(session, deadline)
        names = sorted(str(t.get("name")) for t in tools)
        plan = _plan_call(tools, allow, production)
        if isinstance(plan, ReadonlyProof):
            plan.tool_names = names
            return plan
        tool, arguments = plan
        answer = session.exchange(
            "tools/call", {"name": tool, "arguments": arguments}, deadline
        )
    except (TimeoutError, OSError, RuntimeError, ValueError) as exc:
        return ReadonlyProof(name, ERROR, note=redact(str(exc)))
    finally:
        session.close()
    raw = answer.get("result")
    result: dict[str, Any] = raw if isinstance(raw, dict) else {}
    if "error" in answer:
        err = answer["error"] if isinstance(answer["error"], dict) else {}
        by = "proxy" if err.get("code") == REFUSED_CODE else "server"
        message = redact(str(err.get("message", "")))
        return ReadonlyProof(name, PASS, tool=tool, refused_by=by,
                             note=f"refused: {message}", tool_names=names)  # fmt: skip
    text = " ".join(
        str(c.get("text", ""))
        for c in result.get("content") or []
        if isinstance(c, dict)
    )
    if result.get("isError"):
        return ReadonlyProof(
            name, PASS, tool=tool, refused_by="server",
            note=f"server returned an error (check it is a refusal, not 'not "
            f"found'): {redact(text)}",
            tool_names=names,
        )  # fmt: skip
    return ReadonlyProof(
        name, FAIL, tool=tool,
        note=f"write call was accepted: {redact(text)}", tool_names=names,
    )  # fmt: skip


def cmd_prove_readonly(args: Any, paths: HubPaths) -> int:
    """``agents mcp prove-readonly [NAMES] [--timeout S]`` (one at a time)."""
    servers = load_registry(paths).servers
    names = args.names or sorted(
        n
        for n, e in servers.items()
        if isinstance(e, dict) and "command" in e and not e.get("_pending")
    )
    unknown = sorted(set(names) - set(servers))
    if unknown:
        raise ValueError(f"not in the registry: {', '.join(unknown)}")
    bad = 0
    for name in names:
        proof = prove_readonly(paths, name, args.timeout)
        tool = f" [{proof.tool}]" if proof.tool else ""
        by = f" by {proof.refused_by}" if proof.refused_by else ""
        print(f"{proof.status.upper():15} {name}{tool}{by}: {proof.note}")
        bad += proof.status in (FAIL, ERROR)
    print(f"results saved to {paths.display(health_path(paths))}")
    return 1 if bad else 0
