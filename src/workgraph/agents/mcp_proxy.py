# SPDX-License-Identifier: Apache-2.0
"""Read-only stdio proxy for MCP servers (product plan C4).

The proxy sits between an MCP client (our stdin/stdout) and the real server
(a child process). For every message:

- ``tools/list`` replies are filtered to the allow-list. Each page is filtered
  on its own and ``nextCursor`` is kept, so paginated listings still work.
- ``tools/call`` for a tool that is not allow-listed, or whose arguments fail
  the check for the server kind, is answered here with a JSON-RPC error and
  never reaches the server. Kinds: ``sql`` (exactly one read-only statement),
  ``mongo`` (no ``$out``/``$merge`` stages, no server-side JavaScript),
  ``aws`` (only read operations of ``aws <service> <op>``) plus the
  ``deny_args`` regex list of any profile.
- With a query-cost guard (E16, ADR-0072), a call that passed the allow-list
  is then checked for how much work it does (``query_guard``), maybe after a
  planner-only pre-flight sent under an internal id; refusals come back as
  ``isError`` tool results.
- Notifications, other requests and server-to-client requests pass through.

It fails closed: an unparsable call, unknown tool or unparsable SQL is
refused. Refusals are logged (server, tool, reason; never argument values)
to ``~/.mcp/readonly-audit.log``, or to the gate's audit when the gate (C3)
runs in the same relay.

Allow-lists ship as data (``readonly_allowlists.json``); users add or extend
profiles in ``~/.agents/readonly-allowlists.json``.

The relay reads and writes raw file descriptors (``os.read``/``os.write``),
never ``sys.stdin``: a thread blocked inside ``sys.stdin.buffer`` holds the
buffer lock and made interpreter shutdown abort ("could not acquire lock for
<stdin>") in the field version.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import selectors
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.result_shaping import Shaper

if TYPE_CHECKING:
    from workgraph.agents.mcp_gate import GateSession, Ticket
    from workgraph.agents.query_guard.guard import QueryGuard, Verdict

REFUSED_CODE = -32001
GATE_ERROR_CODE = -32003
GUARD_ID_PREFIX = "wg-query-guard-"
NO_WORKAROUND = (
    "Do not try to get this another way (another server, a shell client or a "
    "script); ask the developer instead."
)

# ---- argument checks -----------------------------------------------------------------
SQL_READ_KEYWORDS = {"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "WITH"}
# Clauses and functions that make a read write a file, take locks, change
# state or stall the server. This is a second layer: give the server a
# read-only database account or read-only session where one exists (the
# proxy cannot see every side-effecting function of every dialect).
SQL_SIDE_EFFECTS = re.compile(
    r"\b(INTO\s+(OUT|DUMP)FILE|FOR\s+UPDATE|FOR\s+SHARE|LOCK\s+IN\s+SHARE\s+MODE"
    r"|LOAD_FILE|SLEEP|PG_SLEEP\w*|BENCHMARK|GET_LOCK|RELEASE_LOCK|RELEASE_ALL_LOCKS"
    r"|PG_TERMINATE_BACKEND|PG_CANCEL_BACKEND|SET_CONFIG|LO_IMPORT|LO_EXPORT"
    r"|PG_READ_FILE|PG_READ_BINARY_FILE|PG_LS_DIR|DBLINK\w*|NEXTVAL|SETVAL"
    r"|PG_ADVISORY\w*|PG_RELOAD_CONF|PG_ROTATE_LOGFILE|COPY|CALL|DO)\b",
    re.IGNORECASE,
)
# Dialect differences the stripper cannot settle safely; refused outright.
SQL_AMBIGUOUS = re.compile(
    r"/\*[!+]"  # MySQL executable comments, optimizer hints
    r"|\$[A-Za-z_0-9]*\$",  # PostgreSQL dollar quoting
)
# ``WITH cte AS (...) UPDATE ...`` is valid SQL, so a WITH must not carry DML.
SQL_DML = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|MERGE|DROP|ALTER|CREATE|TRUNCATE|GRANT)\b",
    re.IGNORECASE,
)
SQL_INTO = re.compile(r"\bINTO\b", re.IGNORECASE)
MONGO_FORBIDDEN = re.compile(r"\$(out|merge|where|function|accumulator)\b")
AWS_READ_OPS = (
    "describe",
    "get",
    "list",
    "lookup",
    "search",
    "head",
    "batch-get",
    "filter-log-events",
    "tail",
    "start-query",
    "stop-query",
    "wait",
)


def strip_sql_comments_and_literals(sql: str) -> str:
    """Remove comments and quoted literals so keywords inside them do not count."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        # "-- " is a comment in every dialect. "--x" is a comment in PostgreSQL
        # but "minus minus x" in MySQL, and "#" is a comment only in MySQL: both
        # stay as text here, so anything they could hide is still checked.
        if sql.startswith("--", i) and (i + 2 >= n or sql[i + 2].isspace()):
            j = sql.find("\n", i)
            i = n if j < 0 else j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated comment")
            i = j + 2
            out.append(" ")
        elif c in ("'", '"', "`"):
            j = i + 1
            while j < n:
                if sql[j] == "\\":
                    # A backslash escapes a quote in MySQL but not in standard
                    # SQL, so the string's end is dialect-dependent: refuse.
                    raise ValueError("backslash inside a quoted string")
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:  # doubled-quote escape
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise ValueError("unterminated quoted string")
            out.append(" '' " if c != "`" else " x ")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def sql_refusal(sql: Any) -> str:
    """'' when ``sql`` is exactly one read-only statement, else the reason."""
    if not isinstance(sql, str) or not sql.strip():
        return "SQL argument missing or not text"
    ambiguous = SQL_AMBIGUOUS.search(sql)
    if ambiguous:
        return f"SQL uses {ambiguous.group(0)!r}, which reads differently per dialect"
    try:
        body = strip_sql_comments_and_literals(sql)
    except ValueError as exc:
        return f"SQL not parsable ({exc})"
    body = body.strip().rstrip(";").strip()
    if ";" in body:
        return "more than one SQL statement"
    words = body.split()
    if not words:
        return "empty SQL statement"
    first = words[0].upper().lstrip("(")
    if first not in SQL_READ_KEYWORDS:
        return f"SQL statement type {first!r} is not read-only"
    rest = " ".join(words[1:])
    # EXPLAIN ANALYZE/ANALYSE runs the statement; only explain reads.
    explain = first in ("EXPLAIN", "DESCRIBE", "DESC")
    if explain and SQL_DML.search(rest):
        return "EXPLAIN of a write statement is not allowed"
    match = SQL_SIDE_EFFECTS.search(body)
    if match:
        return f"SQL contains forbidden clause {match.group(0).upper()!r}"
    if first == "WITH":
        match = SQL_DML.search(body)
        if match:
            return f"WITH statement contains {match.group(0).upper()!r}"
        if not re.search(r"\bSELECT\b", body, re.IGNORECASE):
            return "WITH statement without SELECT"
    if first == "SELECT" and SQL_INTO.search(body):
        return "SELECT ... INTO is not read-only"
    return ""


def _walk_keys(value: Any) -> list[str]:
    if isinstance(value, dict):
        out = [str(k) for k in value]
        for v in value.values():
            out.extend(_walk_keys(v))
        return out
    if isinstance(value, list):
        return [k for v in value for k in _walk_keys(v)]
    return []


def mongo_refusal(args: dict[str, Any]) -> str:
    """'' unless the arguments carry a write stage or server-side JavaScript.

    Keys are checked structurally; string values too, because some servers
    take the pipeline as a JSON string.
    """
    for key in _walk_keys(args):
        if MONGO_FORBIDDEN.fullmatch(key):
            return f"pipeline operator {key!r} is not read-only"
    match = MONGO_FORBIDDEN.search(json.dumps(args))
    if match:
        return f"pipeline operator {match.group(0)!r} is not read-only"
    return ""


# Read-named operations that hand out secrets or credentials.
AWS_SECRET_OPS = frozenset(
    {
        ("secretsmanager", "get-secret-value"),
        ("secretsmanager", "batch-get-secret-value"),
        ("ssm", "get-parameter"),
        ("ssm", "get-parameters"),
        ("ssm", "get-parameters-by-path"),
        ("ssm", "get-parameter-history"),
        ("ecr", "get-login-password"),
        ("ecr", "get-authorization-token"),
        ("ecr-public", "get-login-password"),
        ("ecr-public", "get-authorization-token"),
        ("sts", "get-session-token"),
        ("sts", "get-federation-token"),
        ("codeartifact", "get-authorization-token"),
        ("rds", "generate-db-auth-token"),
        ("redshift", "get-cluster-credentials"),
        ("redshift", "get-cluster-credentials-with-iam"),
        ("eks", "get-token"),
        ("lambda", "get-function"),  # returns a presigned code download URL
        ("cognito-identity", "get-credentials-for-identity"),
        ("cognito-identity", "get-open-id-token"),
        ("sso", "get-role-credentials"),
    }
)


def aws_refusal(args: dict[str, Any]) -> str:
    """'' when ``cli_command`` (if present) is ``aws <service> <read op> ...``.

    The command is tokenised like a shell would (``shlex``); options before the
    service are refused, so ``aws --region x secretsmanager get-secret-value``
    cannot hide the operation from the checks.
    """
    import shlex

    cmd = args.get("cli_command")
    if cmd is None:
        return ""
    text = str(cmd)
    if any(sep in text for sep in (";", "&&", "||", "|", "`", "$(", "\n", ">", "<")):
        return "AWS command contains shell operators"
    try:
        parts = shlex.split(text)
    except ValueError:
        return "AWS command could not be parsed"
    if len(parts) < 3 or parts[0] != "aws":
        return "AWS command not in the form 'aws <service> <operation>'"
    service, operation = parts[1].lower(), parts[2].lower()
    if service.startswith("-") or operation.startswith("-"):
        return "AWS options must come after '<service> <operation>'"
    if (service, operation) in AWS_SECRET_OPS:
        return f"AWS operation {service} {operation} returns secrets or credentials"
    if not operation.startswith(AWS_READ_OPS):
        return f"AWS operation {operation!r} is not a read"
    return ""


# ---- allow-lists ---------------------------------------------------------------------
@dataclass(frozen=True)
class AllowList:
    """The read-only policy for one server."""

    name: str
    allow: frozenset[str]
    kind: str = "generic"
    deny_args: tuple[re.Pattern[str], ...] = ()
    sql_args: tuple[str, ...] = ("sql", "query")

    def refusal(self, params: Any) -> str:
        if not isinstance(params, dict):
            return "malformed tools/call"
        tool = params.get("name")
        if not isinstance(tool, str) or tool not in self.allow:
            return f"tool {tool!r} is not on the read-only allow-list"
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return "malformed tool arguments"
        blob = json.dumps(args, sort_keys=True)
        for rx in self.deny_args:
            if rx.search(blob):
                return f"arguments match forbidden pattern {rx.pattern!r}"
        if self.kind == "sql":
            present = [k for k in self.sql_args if k in args]
            for key in present:
                why = sql_refusal(args[key])
                if why:
                    return why
        if self.kind == "mongo":
            return mongo_refusal(args)
        if self.kind == "aws":
            return aws_refusal(args)
        return ""

    def filter_tools(self, result: dict[str, Any]) -> None:
        tools = result.get("tools")
        if isinstance(tools, list):
            result["tools"] = [
                t for t in tools if isinstance(t, dict) and t.get("name") in self.allow
            ]


def user_allowlists_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "readonly-allowlists.json"


def readonly_log_path(paths: HubPaths) -> Path:
    return paths.mcp_dir / "readonly-audit.log"


def _str_list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def load_profiles(paths: HubPaths) -> dict[str, dict[str, Any]]:
    """Shipped profiles merged with the user's file (a broken user file is
    ignored with a warning on stderr; the shipped lists still apply)."""
    text = (
        files("workgraph.agents")
        .joinpath("readonly_allowlists.json")
        .read_text("utf-8")
    )
    profiles: dict[str, dict[str, Any]] = json.loads(text)["profiles"]
    user_file = user_allowlists_path(paths)
    if not user_file.is_file():
        return profiles
    try:
        user = json.loads(user_file.read_text(encoding="utf-8")).get("profiles", {})
        if not isinstance(user, dict):
            raise ValueError("'profiles' is not an object")
    except (OSError, ValueError, AttributeError) as exc:
        print(f"workgraph: ignoring {user_file}: {exc}", file=sys.stderr)
        return profiles
    for name, prof in user.items():
        if not isinstance(prof, dict):
            continue
        base = dict(profiles.get(name, {}))
        for key in ("allow", "deny_args", "match", "sql_args"):
            merged = _str_list(base.get(key)) + _str_list(prof.get(key))
            if merged:
                base[key] = list(dict.fromkeys(merged))
        if isinstance(prof.get("kind"), str):
            base["kind"] = prof["kind"]
        profiles[name] = base
    return profiles


def find_profile(
    profiles: dict[str, dict[str, Any]], name: str, entry: dict[str, Any]
) -> str | None:
    """Profile name for a server: explicit, by server name, then by command."""
    block = entry.get("workgraph") if isinstance(entry.get("workgraph"), dict) else {}
    ro = block.get("readonly") if isinstance(block, dict) else None
    if isinstance(ro, dict) and isinstance(ro.get("profile"), str):
        return ro["profile"] if ro["profile"] in profiles else None
    if name in profiles:
        return name
    argv = [str(entry.get("command", "")), *(str(a) for a in entry.get("args") or [])]
    for pname, prof in profiles.items():
        for token in _str_list(prof.get("match")):
            if any(token in arg for arg in argv):
                return pname
    return None


def resolve_allowlist(
    paths: HubPaths, name: str, entry: dict[str, Any]
) -> tuple[AllowList | None, str]:
    """The allow-list for ``entry``, or (None, why) when there is none."""
    profiles = load_profiles(paths)
    block = entry.get("workgraph") if isinstance(entry.get("workgraph"), dict) else {}
    ro = block.get("readonly") if isinstance(block, dict) else None
    ro = ro if isinstance(ro, dict) else {}
    pname = find_profile(profiles, name, entry)
    if isinstance(ro.get("profile"), str) and pname is None:
        return None, f"unknown read-only profile {ro['profile']!r}"
    prof = profiles.get(pname, {}) if pname else {}
    allow = frozenset(_str_list(prof.get("allow")) + _str_list(ro.get("allow")))
    if not allow:
        return None, (
            "no read-only allow-list for this server; add workgraph.readonly.allow "
            "to its registry entry or a profile in "
            f"{paths.display(user_allowlists_path(paths))}"
        )
    try:
        deny = tuple(
            re.compile(p)
            for p in _str_list(prof.get("deny_args")) + _str_list(ro.get("deny_args"))
        )
    except re.error as exc:
        return None, f"bad deny_args pattern: {exc}"
    sql_args = tuple(_str_list(ro.get("sql_args")) or _str_list(prof.get("sql_args")))
    kind = str(ro.get("kind") or prof.get("kind") or "generic")
    return (
        AllowList(
            name=name,
            allow=allow,
            kind=kind,
            deny_args=deny,
            sql_args=sql_args or ("sql", "query"),
        ),
        "",
    )


def readonly_log(paths: HubPaths, server: str, tool: str | None, reason: str) -> None:
    """One JSON line per refusal. Never argument values. Never raises."""
    try:
        path = readonly_log_path(paths)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "server": server,
                "tool": tool,
                "refused": reason[:300],
            }
        )
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError as exc:
        print(f"workgraph proxy: refusal log write failed: {exc}", file=sys.stderr)


# ---- the relay -----------------------------------------------------------------------
RefusalSink = Callable[[str | None, dict[str, Any], str], None]


def _id_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


@dataclass
class Relay:
    """One stdio relay: client fds <-> child server, with optional read-only
    allow-list and optional gate. One python process, no exec."""

    cmd: list[str]
    env: dict[str, str] | None = None
    name: str = "mcp"
    readonly: AllowList | None = None
    gate: GateSession | None = None
    on_refusal: RefusalSink | None = None
    shaper: Shaper | None = None
    guard: QueryGuard | None = None
    in_fd: int = 0
    out_fd: int = 1
    grace_s: float = 5.0
    child: subprocess.Popen[bytes] | None = field(default=None, init=False)
    server_rc: int | None = field(default=None, init=False)  # the server's own
    stderr_tail: deque[str] = field(  # the server's last stderr lines
        default_factory=lambda: deque(maxlen=4), init=False
    )
    _out_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _in_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _state_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _list_ids: set[str] = field(default_factory=set, init=False)
    _call_tools: dict[str, str] = field(default_factory=dict, init=False)
    _pending: dict[str, Ticket] = field(default_factory=dict, init=False)
    _workers: list[threading.Thread] = field(default_factory=list, init=False)
    _client_gone: bool = field(default=False, init=False)
    _stopping: bool = field(default=False, init=False)
    _guard_seq: int = field(default=0, init=False)
    _guard_waiting: dict[str, list[Any]] = field(default_factory=dict, init=False)
    _guard_notes: dict[str, str] = field(default_factory=dict, init=False)

    # -- io
    def _write(self, fd: int, data: bytes) -> bool:
        view = memoryview(data)
        while view:
            try:
                n = os.write(fd, view)
            except InterruptedError:
                continue
            except OSError:
                return False
            view = view[n:]
        return True

    def to_client(self, obj: Any) -> None:
        if self._client_gone:
            return
        data = (json.dumps(obj) + "\n").encode()
        with self._out_lock:
            if not self._write(self.out_fd, data):
                self._client_gone = True

    def to_child(self, obj: Any) -> None:
        child = self.child
        if child is None or child.stdin is None:
            return
        data = (json.dumps(obj) + "\n").encode()
        with self._in_lock:
            if child.stdin.closed:
                return
            self._write(child.stdin.fileno(), data)

    def _close_child_stdin(self) -> None:
        child = self.child
        if child is not None and child.stdin is not None:
            with self._in_lock, contextlib.suppress(OSError):
                child.stdin.close()

    # -- client -> server
    def _refuse(self, msg: dict[str, Any], tool: str | None, reason: str) -> None:
        params = msg.get("params")
        args = params.get("arguments") if isinstance(params, dict) else None
        sink = self.on_refusal
        if sink is not None:
            sink(tool, args if isinstance(args, dict) else {}, reason)
        if "id" in msg:
            self.to_client(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {
                        "code": REFUSED_CODE,
                        "message": (
                            f"Refused by the workgraph read-only proxy ({self.name}): "
                            f"{reason}. {NO_WORKAROUND}"
                        ),
                    },
                }
            )

    def on_client(self, msg: Any) -> Any | None:
        """Return the message to forward, or None when handled here."""
        if not isinstance(msg, dict):
            return msg
        method = msg.get("method")
        raw = msg.get("params")
        params: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if method == "initialize" and self.gate is not None:
            self.gate.set_client(params.get("clientInfo"))
        elif method == "tools/list" and "id" in msg and self.readonly is not None:
            with self._state_lock:
                self._list_ids.add(_id_key(msg["id"]))
        elif method == "notifications/cancelled" and self.gate is not None:
            with self._state_lock:
                ticket = self._pending.pop(_id_key(params.get("requestId")), None)
            if ticket is not None:
                self.gate.finish(ticket, None, cancelled=True)
        elif method == "tools/call":
            tool_name = params.get("name")
            if (
                self.shaper is not None
                and "id" in msg
                and isinstance(tool_name, str)
                and self.shaper.rule_for(tool_name) is not None
            ):
                with self._state_lock:
                    self._call_tools[_id_key(msg["id"])] = tool_name
            if self.readonly is not None:
                why = self.readonly.refusal(msg.get("params"))
                if why:
                    tool = params.get("name")
                    self._refuse(msg, tool if isinstance(tool, str) else None, why)
                    return None
            if self.guard is not None:
                if "id" in msg:  # a call without an id cannot get a refusal: drop it
                    self._spawn(self._guarded_call, msg)
                return None
            if self.gate is not None:
                self._spawn(self._gated_call, msg)
                return None
        return msg

    def _spawn(self, target: Callable[[dict[str, Any]], None], msg: Any) -> None:
        worker = threading.Thread(target=target, args=(msg,), daemon=True)
        with self._state_lock:
            self._workers = [w for w in self._workers if w.is_alive()]
            self._workers.append(worker)
        worker.start()

    # -- query-cost guard (E16, ADR-0072)
    def _guarded_call(self, msg: dict[str, Any]) -> None:
        guard = self.guard
        assert guard is not None
        raw = msg.get("params")
        params: dict[str, Any] = raw if isinstance(raw, dict) else {}
        tool = params.get("name")
        args = params.get("arguments")
        try:
            verdict = guard.decide(tool, {} if args is None else args, self._preflight)
        except Exception as exc:  # fail closed, never forward unchecked
            report.exception(
                "guard", "_guarded_call", exc, handled=report.Handled.FAIL_CLOSED
            )
            verdict = _guard_verdict(f"guard error ({type(exc).__name__})")
        if verdict.refusal:
            self._guard_refuse(msg, tool if isinstance(tool, str) else None, verdict)
            return
        if verdict.arguments is not None:
            msg = {**msg, "params": {**params, "arguments": verdict.arguments}}
        if verdict.note:
            with self._state_lock:
                self._guard_notes[_id_key(msg["id"])] = verdict.note
        if self.gate is not None:
            self._gated_call(msg)
        else:
            self.to_child(msg)

    def _preflight(
        self, tool: str, arguments: dict[str, Any], timeout: float
    ) -> tuple[Any, str]:
        """Send a planner-only call to the server and wait for its reply."""
        slot: list[Any] = [threading.Event(), None]
        with self._state_lock:
            self._guard_seq += 1
            rid = f"{GUARD_ID_PREFIX}{self._guard_seq}"
            self._guard_waiting[rid] = slot
        self.to_child(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        done = slot[0].wait(timeout)
        with self._state_lock:
            self._guard_waiting.pop(rid, None)
        if not done:
            return None, "the planner pre-flight timed out, so the cost is unknown"
        reply = slot[1] if isinstance(slot[1], dict) else {}
        if "error" in reply:
            err = reply.get("error")
            text = err.get("message", err) if isinstance(err, dict) else err
            return None, (
                f"the planner pre-flight failed ({str(text)[:200]}), so the cost is "
                "unknown"
            )
        return reply.get("result"), ""

    def _guard_refuse(
        self, msg: dict[str, Any], tool: str | None, verdict: Verdict
    ) -> None:
        params = msg.get("params")
        args = params.get("arguments") if isinstance(params, dict) else None
        sink = self.on_refusal
        if sink is not None:
            sink(
                tool,
                args if isinstance(args, dict) else {},
                f"query-guard {verdict.rule}",
            )
        self.to_client(
            {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {
                    "isError": True,
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"Refused by the workgraph query-cost guard "
                                f"({self.name}, rule {verdict.rule}): "
                                f"{verdict.refusal}. Change the query (narrower "
                                "filter, smaller limit) instead of retrying it "
                                f"unchanged. {NO_WORKAROUND}"
                            ),
                        }
                    ],
                },
            }
        )

    def _gated_call(self, msg: dict[str, Any]) -> None:
        gate = self.gate
        assert gate is not None
        try:
            admission = gate.admit(msg)
            if admission.reply is not None:
                self.to_client(self._shape(admission.reply))
                return
            ticket = admission.ticket
            assert ticket is not None
            if "id" in msg:
                with self._state_lock:
                    self._pending[_id_key(msg["id"])] = ticket
            self.to_child(msg)
            if "id" not in msg:
                gate.finish(ticket, None)
        except Exception as exc:  # never wedge the client: fail closed, say so
            report.exception(
                "guard", "_gated_call", exc, handled=report.Handled.FAIL_CLOSED
            )
            if "id" in msg:
                self.to_client(
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {
                            "code": GATE_ERROR_CODE,
                            "message": "workgraph gate internal error (call not "
                            f"forwarded): {type(exc).__name__}",
                        },
                    }
                )
            gate.record_error(exc)

    def handle_client_line(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return  # never forward what could not be inspected
        if isinstance(msg, list):
            forward = [f for f in (self.on_client(m) for m in msg) if f is not None]
            if forward:
                self.to_child(forward)
            return
        out = self.on_client(msg)
        if out is not None:
            self.to_child(out)

    # -- server -> client
    def on_server(self, msg: Any) -> Any:
        if not (
            isinstance(msg, dict)
            and "id" in msg
            and "method" not in msg
            and ("result" in msg or "error" in msg)
        ):
            return msg
        rid = msg["id"]
        if isinstance(rid, str) and rid.startswith(GUARD_ID_PREFIX):
            with self._state_lock:
                slot = self._guard_waiting.get(rid)
            if slot is not None:
                slot[1] = msg
                slot[0].set()
            return None  # pre-flight replies never reach the client
        key = _id_key(rid)
        with self._state_lock:
            is_list = key in self._list_ids
            self._list_ids.discard(key)
            ticket = None if is_list else self._pending.pop(key, None)
        if (
            is_list
            and self.readonly is not None
            and isinstance(msg.get("result"), dict)
        ):
            self.readonly.filter_tools(msg["result"])
        if ticket is not None and self.gate is not None:
            self.gate.finish(ticket, msg)
        return self._shape(msg)

    def _shape(self, msg: Any) -> Any:
        """Apply the shaping rule of the call this reply answers (E15) and
        the query guard's note on rewritten arguments (E16)."""
        if not isinstance(msg, dict) or "id" not in msg:
            return msg
        key = _id_key(msg["id"])
        with self._state_lock:
            tool = self._call_tools.pop(key, None)
            note = self._guard_notes.pop(key, None)
        result = msg.get("result")
        if self.shaper is not None and tool is not None and isinstance(result, dict):
            self.shaper.apply(tool, result)
        if (
            note
            and isinstance(result, dict)
            and isinstance(result.get("content"), list)
        ):
            result["content"].append(
                {"type": "text", "text": f"[workgraph query guard: {note}]"}
            )
        return msg

    def handle_server_line(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            print(
                f"workgraph relay {self.name}: dropped a non-JSON line from the server",
                file=sys.stderr,
            )
            return
        if isinstance(msg, list):
            out = [r for r in (self.on_server(m) for m in msg) if r is not None]
            if out:
                self.to_client(out)
        else:
            reply = self.on_server(msg)
            if reply is not None:
                self.to_client(reply)

    # -- lifecycle
    def stop(self) -> None:
        """Ask the child to exit (safe from a signal handler)."""
        self._stopping = True
        child = self.child
        if child is not None and child.poll() is None:
            with contextlib.suppress(OSError):
                child.terminate()

    def _reap_timeouts(self) -> None:
        gate = self.gate
        if gate is None:
            return
        limit = gate.call_timeout_s()
        now = time.time()
        with self._state_lock:
            stale = [k for k, t in self._pending.items() if now - t.started > limit]
            tickets = [self._pending.pop(k) for k in stale]
        for ticket in tickets:
            gate.finish(ticket, None, timeout=True)

    def run(self) -> int:
        try:
            self.child = subprocess.Popen(
                self.cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self.env,
            )
        except OSError as exc:
            print(
                f"workgraph relay {self.name}: cannot start server: {exc}",
                file=sys.stderr,
            )
            return 127
        child = self.child
        assert child.stdout is not None
        errs = threading.Thread(target=self._copy_stderr, daemon=True)
        errs.start()
        if self.gate is not None:
            self.gate.session_start()
        sel = selectors.DefaultSelector()
        server_fd = child.stdout.fileno()
        sel.register(self.in_fd, selectors.EVENT_READ, "client")
        sel.register(server_fd, selectors.EVENT_READ, "server")
        buffers = {"client": b"", "server": b""}
        client_eof_at: float | None = None
        last_reap = time.time()
        try:
            while True:
                events = sel.select(timeout=0.25)
                server_done = False
                for key, _ in events:
                    side = key.data
                    try:
                        chunk = os.read(key.fd, 65536)
                    except InterruptedError:
                        continue
                    except OSError:
                        chunk = b""
                    if not chunk:
                        sel.unregister(key.fd)
                        if side == "client":
                            client_eof_at = time.time()
                            self._close_child_stdin()
                        else:
                            server_done = True
                        continue
                    buffers[side] += chunk
                    *lines, buffers[side] = buffers[side].split(b"\n")
                    for line in lines:
                        if not line.strip():
                            continue
                        if side == "client":
                            self.handle_client_line(line)
                        else:
                            self.handle_server_line(line)
                if server_done:
                    break
                now = time.time()
                if not events and child.poll() is not None:
                    break  # exited; a grandchild may still hold its stdout
                if self._stopping and client_eof_at is None:
                    # a stop signal already sent SIGTERM: SIGKILL follows
                    # after one grace period if the server ignores it
                    client_eof_at = now - self.grace_s
                if client_eof_at is not None and child.poll() is None:
                    if now - client_eof_at > 2 * self.grace_s:
                        child.kill()
                    elif now - client_eof_at > self.grace_s:
                        child.terminate()
                if now - last_reap > 1.0:
                    last_reap = now
                    self._reap_timeouts()
        finally:
            # who ended the session: the client (stdin closed or a stop
            # signal) or the server (exited or closed its stdout first)
            by_client = self._stopping or client_eof_at is not None
            sel.close()
            self._close_child_stdin()
            rc = self._wait_child()
            errs.join(timeout=1.0)  # the server's last words reach the log
            # a grandchild may still hold the pipe: closing it under a
            # reading thread could block, so the daemon thread keeps it
            if child.stderr is not None and not errs.is_alive():
                with contextlib.suppress(OSError):
                    child.stderr.close()
            self._finish_all()
        self.server_rc = rc
        if by_client and rc != 0:
            # The relay stopped the server (143/137) or it failed to flush
            # to a client that had gone (Python: 120): a normal end of the
            # session, not a failure of the server.
            return 0
        return rc

    def _copy_stderr(self) -> None:
        """Pass the server's stderr on to our fd 2 unchanged and keep its last
        lines in :attr:`stderr_tail` (why a server exited on its own).

        Raw ``os.write``, never ``sys.stderr``: a caller that does not read
        our stderr fills the pipe, and a thread blocked inside a Python
        stream holds its lock, so the relay's own exit would hang (seen
        2026-12-16: SIGTERM, then SIGKILL after 10 s)."""
        child = self.child
        if child is None or child.stderr is None:
            return
        try:
            for raw in iter(child.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self.stderr_tail.append(line[:300])
                with contextlib.suppress(OSError):  # stderr gone: keep draining
                    self._write(2, raw)
        except (OSError, ValueError):
            pass
        finally:  # EOF (a grandchild may have held it past run()): close it here
            with contextlib.suppress(OSError, ValueError):
                child.stderr.close()

    def _wait_child(self) -> int:
        child = self.child
        assert child is not None
        try:
            rc = child.wait(timeout=self.grace_s)
        except subprocess.TimeoutExpired:
            child.terminate()
            try:
                rc = child.wait(timeout=self.grace_s)
            except subprocess.TimeoutExpired:
                child.kill()
                rc = child.wait()
        if child.stdout is not None:
            with contextlib.suppress(OSError):
                child.stdout.close()
        if rc < 0:  # killed by a signal
            rc = 128 - rc
        return rc

    def _finish_all(self) -> None:
        self._stopping = True
        with self._state_lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join(timeout=15)
        gate = self.gate
        if gate is None:
            return
        with self._state_lock:
            tickets = list(self._pending.values())
            self._pending.clear()
        for ticket in tickets:
            gate.finish(ticket, None, cancelled=True)
        gate.session_end()


def _guard_verdict(reason: str) -> Verdict:
    from workgraph.agents.query_guard.guard import Verdict

    return Verdict(refusal=reason, rule="guard.error")
