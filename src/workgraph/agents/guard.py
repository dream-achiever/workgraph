# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (regex rule tables read better unwrapped)
"""Production-safety guard: a pre-tool hook for every client that has hooks (ADR-0045).

Run as ``python -m workgraph.agents.guard --client <name>``. The client pipes
the tool call as JSON on stdin. The guard classifies it with fixed rules (no
network, no LLM) and answers allow, ask or deny.

Severity:

- ``deny``: irreversible or production-touching (destructive SQL, mutating
  kubectl/aws/terraform against anything that looks like prod, force-push to a
  protected branch, ``rm -rf`` of home).
- ``ask``: mutating but reversible or not clearly prod (git push, curl POST,
  publish, MCP tools that create/update/delete/merge/comment).
- Self-protection: edits to the hub's own safety files and the human-only hub
  commands (``lessons promote``, ``approve``) are asked about, so an agent
  cannot approve its own lesson or switch the guard off unseen.

Only Claude Code can ask. For a client that cannot, a ``strict`` ask (prod or
self-protection) becomes deny and any other ask becomes allow with a notice.

A broken guard must never brick an agent: any internal error allows the call
and the error goes to ``~/.agents/guard/errors.log`` (``agents doctor`` reads
it). Denials are logged without secrets to ``~/.agents/guard/audit.jsonl`` and
recorded as lessons (generated text only, never the command) so recurring
mistakes show up in ``agents lessons list``.

User policy: ``~/.agents/guard.json`` ``{"enabled": true, "allow": [regex],
"extra_prod_words": [str], "extra_deny": [regex]}``. ``allow`` only lifts a
``deny`` or ``ask`` for commands that match it. Agents are asked before editing
that file.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from workgraph.agents.guard_reads import unproven_match
from workgraph.agents.guard_rules import _AWS_READ_OPS as _AWS_READ_OPS
from workgraph.agents.guard_rules import _AWS_READ_PREFIX as _AWS_READ_PREFIX
from workgraph.agents.guard_rules import _AWS_SECRET_OPS as _AWS_SECRET_OPS
from workgraph.agents.guard_rules import _AWS_VALUE_OPTS as _AWS_VALUE_OPTS
from workgraph.agents.guard_rules import _DB_WRITE_RE as _DB_WRITE_RE
from workgraph.agents.guard_rules import _DIRECT_CLIENTS as _DIRECT_CLIENTS
from workgraph.agents.guard_rules import _HTTP_WRITE_RE as _HTTP_WRITE_RE
from workgraph.agents.guard_rules import _MUT_VERBS as _MUT_VERBS
from workgraph.agents.guard_rules import _PROD_READ_FIRST as _PROD_READ_FIRST
from workgraph.agents.guard_rules import _PROD_READ_TOOLS as _PROD_READ_TOOLS
from workgraph.agents.guard_rules import _RANK as _RANK
from workgraph.agents.guard_rules import _READ_FIRST as _READ_FIRST
from workgraph.agents.guard_rules import ALLOW as ALLOW
from workgraph.agents.guard_rules import ASK as ASK
from workgraph.agents.guard_rules import DENY as DENY
from workgraph.agents.guard_rules import PROD_RE as PROD_RE
from workgraph.agents.guard_rules import PROTECTED_PATHS as PROTECTED_PATHS
from workgraph.agents.guard_rules import SHELL_RULES as SHELL_RULES
from workgraph.agents.guard_rules import Decision as Decision
from workgraph.agents.guard_rules import Rule as Rule
from workgraph.agents.guard_rules import _aws_cli as _aws_cli
from workgraph.agents.guard_rules import _direct_client as _direct_client
from workgraph.agents.guard_rules import _r as _r
from workgraph.agents.guard_rules import _short as _short
from workgraph.agents.guard_rules import aws_access as aws_access
from workgraph.agents.guard_rules import aws_operation as aws_operation
from workgraph.agents.guard_rules import load_mcp_risk as load_mcp_risk
from workgraph.agents.guard_rules import load_policy as load_policy
from workgraph.agents.guard_rules import load_prod_hosts as load_prod_hosts
from workgraph.agents.guard_rules import prod_read_only as prod_read_only
from workgraph.agents.guard_shell import _ASSIGN_RE as _ASSIGN_RE
from workgraph.agents.guard_shell import _DATA_PROGRAMS as _DATA_PROGRAMS
from workgraph.agents.guard_shell import _ECHO as _ECHO
from workgraph.agents.guard_shell import _GREP_VALUE_OPTS as _GREP_VALUE_OPTS
from workgraph.agents.guard_shell import _KEYWORDS as _KEYWORDS
from workgraph.agents.guard_shell import _MAX_DEPTH as _MAX_DEPTH
from workgraph.agents.guard_shell import _MESSAGE_OPTS as _MESSAGE_OPTS
from workgraph.agents.guard_shell import _NEEDS_QUOTE_RE as _NEEDS_QUOTE_RE
from workgraph.agents.guard_shell import _REDIR_RE as _REDIR_RE
from workgraph.agents.guard_shell import _RUNS_FILE_RE as _RUNS_FILE_RE
from workgraph.agents.guard_shell import _SHELL_VALUE_OPTS as _SHELL_VALUE_OPTS
from workgraph.agents.guard_shell import _SHELLS as _SHELLS
from workgraph.agents.guard_shell import _SSH_VALUE_OPTS as _SSH_VALUE_OPTS
from workgraph.agents.guard_shell import _SUB as _SUB
from workgraph.agents.guard_shell import _UNMODELLED_RE as _UNMODELLED_RE
from workgraph.agents.guard_shell import _WRAPPER_POSITIONALS as _WRAPPER_POSITIONALS
from workgraph.agents.guard_shell import _WRAPPERS as _WRAPPERS
from workgraph.agents.guard_shell import _WRITES_RE as _WRITES_RE
from workgraph.agents.guard_shell import ShellParseError as ShellParseError
from workgraph.agents.guard_shell import _analyse as _analyse
from workgraph.agents.guard_shell import _base as _base
from workgraph.agents.guard_shell import _Cmd as _Cmd
from workgraph.agents.guard_shell import _drop_grep_pattern as _drop_grep_pattern
from workgraph.agents.guard_shell import _drop_messages as _drop_messages
from workgraph.agents.guard_shell import _expansions as _expansions
from workgraph.agents.guard_shell import _join as _join
from workgraph.agents.guard_shell import _Lexer as _Lexer
from workgraph.agents.guard_shell import _q as _q
from workgraph.agents.guard_shell import _Seg as _Seg
from workgraph.agents.guard_shell import _shell_script as _shell_script
from workgraph.agents.guard_shell import _split as _split
from workgraph.agents.guard_shell import _ssh_remote as _ssh_remote
from workgraph.agents.guard_shell import _unmodelled as _unmodelled
from workgraph.agents.guard_shell import _unwrap as _unwrap

SHELL_TOOLS = {
    "bash", "shell", "run_shell_command", "execute_bash", "run_terminal_cmd",
    "terminal", "execute_command", "run_in_terminal",
}  # fmt: skip
# MCP tools that run code in a local subprocess on this Mac (context-mode's
# sandbox). Their code is checked like a shell command, not as an MCP mutation.
LOCAL_RUNNERS = {"ctx_execute", "ctx_execute_file", "ctx_batch_execute"}
_STRINGS = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'")
FILE_TOOLS = {
    "write", "edit", "multiedit", "notebookedit", "write_file", "replace",
    "create_file", "edit_file", "str_replace_editor",
    # VS Code agent tools (ADR-0068)
    "replace_string_in_file", "multi_replace_string_in_file",
    "insert_edit_into_file",
}  # fmt: skip
# Clients whose pre-tool hook can ask the developer (ADR-0068 verified VS Code
# agent hooks and Junie CLI hooks; Cursor and Gemini cannot ask).
CAN_ASK = {"claude", "vscode", "junie"}
# Clients that read Claude Code's hookSpecificOutput JSON (VS Code's chat hook
# service parses the same shape).
CLAUDE_JSON = {"claude", "vscode"}

_PROTECTED_RE = re.compile(PROTECTED_PATHS)


_MCP_SAFE_SERVERS = {
    "memory", "sequential-thinking", "time", "context7", "codegraph", "workgraph",
    "filesystem", "playwright", "aws-knowledge", "fetch",
}  # fmt: skip
_MUTATING = {
    "save", "create", "update", "delete", "remove", "add", "write", "edit", "move",
    "merge", "accept", "push", "commit", "reset", "send", "post", "publish",
    "transition", "assign", "comment", "fork", "link", "upload", "execute",
    "approve", "set", "append", "batch", "drop", "deploy", "trigger", "start",
    "stop", "cancel", "retry", "run", "put", "patch", "rename", "close", "reopen",
}  # fmt: skip
_GIT_ASK = {"reset", "push", "delete"}
# Verbs that can trigger a deploy or lose data: strict, so a client that cannot
# ask (Gemini, Cursor) blocks them instead of letting them through.
_DESTRUCTIVE = {
    "delete", "remove", "merge", "accept", "push", "deploy", "drop", "reset",
    "trigger", "approve", "cancel", "execute",
}  # fmt: skip
# Exact tool names that only read but contain a mutating word (diagnose_dag_run
# reads a DAG run and its task instances; "run" is a noun here). Keep this list
# exact: a prefix or word match would also let real writes through.
_READ_TOOLS = {"diagnose_dag_run"}


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[_\-.]+", name.lower()) if t}


def classify_mcp(tool_name: str) -> tuple[str, str] | None:
    """``(severity, why)`` for an ``mcp__<server>__<tool>`` name, or None."""
    parts = tool_name.split("__")
    if len(parts) < 3 or parts[0] != "mcp":
        return None
    server, tool = parts[1].lower(), "__".join(parts[2:]).lower()
    if tool == "call_readonly_tool" or tool in _READ_TOOLS:
        return None
    if tool == "call_tool":
        return ASK, "generic MCP call_tool can run any mutating tool"
    tokens = _tokens(tool)
    first = re.split(r"[_\-.]+", tool)[0]
    if first in _READ_FIRST:  # get_merge_request reads; it does not merge
        return None
    if server == "git":
        return (ASK, "git MCP reset/push/delete") if tokens & _GIT_ASK else None
    if server in _MCP_SAFE_SERVERS or server.startswith("claude_ai_claude_docs"):
        return None
    hit = tokens & _MUTATING
    return (ASK, f"MCP tool changes data ({', '.join(sorted(hit))})") if hit else None


def _prod_re(policy: dict[str, Any]) -> re.Pattern[str]:
    extra = [re.escape(str(w).lower()) for w in policy.get("extra_prod_words", [])]
    if not extra:
        return PROD_RE
    return re.compile(
        PROD_RE.pattern + "|(?<![a-z0-9])(" + "|".join(extra) + ")(?![a-z0-9])"
    )


# ---- shell splitting (B1) ------------------------------------------------------
# The guard matches rules against the commands that will actually run, not the
# raw text: heredoc bodies written to files, echo/printf arguments, grep
# patterns and commit messages are data. Substitutions and ``bash -c`` /
# ``eval`` / ``ssh host CMD`` strings run, so they are split again. Anything the
# splitter cannot read falls back to whole-text matching (never more lenient).


_GREP_VALUE_OPTS |= {
    "egrep": _GREP_VALUE_OPTS["grep"],
    "fgrep": _GREP_VALUE_OPTS["grep"],
    "ack": _GREP_VALUE_OPTS["ag"],
}


def executed_commands(command: str) -> list[str]:
    """The commands that will run, each as normalised text with data removed.

    Split on ``;``, ``&&``, ``||``, ``|``, ``&``, newlines and subshells; the
    bodies of ``$(...)``, backticks, ``<(...)``, ``bash -c``, ``eval``,
    ``ssh host CMD``, ``watch`` and ``find -exec`` are split again. Heredoc
    bodies are dropped when they go to a file or a text tool (``cat > f``), run
    when they go to a shell, and stay attached to any other program (SQL into
    ``psql``). Comments, ``echo``/``printf`` arguments, grep patterns and commit
    messages are data. When the text cannot be split, the whole text is
    returned as one command, so a rule never matches less than before.
    """
    return [cmd.text for cmd in _split(command)[0]]


def _inherited_prod(prod_re: re.Pattern[str]) -> bool:
    """An AWS profile or kube context inherited from the agent's environment."""
    import os

    vals = (os.environ.get(k, "") for k in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"))
    return any(prod_re.search(v.lower()) for v in vals if v)


# Programs some shell rule or client check guards (kubectl, git, psql, ...).
_GUARDED_PROGRAMS = _DIRECT_CLIENTS.union(*(r.programs for r in SHELL_RULES))


# curl's own upper-case short options that lower case would turn into a write:
# -D (dump headers) is not -d (send data). Inside a curl command only.
_CURL_SPAN_RE = re.compile(r"(?<![\w.-])curl(?![\w.-])[^;&|]*")
_CURL_DUMP_RE = re.compile(r"(?<=\s)-D(?=\s|$)")


def _curl_case(text: str) -> str:
    """``text`` with curl's ``-D`` written ``--dump-header``, which lowers safely."""
    if "-D" not in text:
        return text
    return _CURL_SPAN_RE.sub(
        lambda m: _CURL_DUMP_RE.sub("--dump-header", m.group(0)), text
    )


def _aws_is_read(words: list[str]) -> bool:
    """An ``aws`` command whose operation reads (guard_reads' cloud-mutate proof)."""
    found = aws_operation(words)
    return found is not None and aws_access(*found, words=words) == "read"


def classify_shell(
    command: str, policy: dict[str, Any], mode: str = "shell"
) -> Decision:
    cmds, assigns, whole_text = _split(command, mode)
    prod_re = _prod_re(policy)
    env = " ".join(assigns).lower()
    hosts = [str(h).lower() for h in policy.get("_prod_hosts") or []]
    best = Decision()
    # Splitting may lower false positives, never the severity: a prod word
    # anywhere in the command line (cd prod-x, export ENV=prod) still counts.
    prod_anywhere = bool(prod_re.search(" ".join(command.lower().split())))
    for cmd in cmds:
        text = " ".join(cmd.text.lower().split())
        prod = prod_anywhere or bool(
            prod_re.search(text) or prod_re.search(f"{cmd.context} {env}".lower())
        )
        # Program rules need the program to run: interpreter code that cannot
        # start a process (a Python heredoc editing a doc that names mysql) is
        # taken out for them. Rules on text still see everything.
        pcmd = cmd.programs_view()
        raws = {False: _curl_case(cmd.text), True: _curl_case(pcmd.text)}
        lows = {k: " ".join(v.lower().split()) for k, v in raws.items()}
        for rule in SHELL_RULES:
            if rule.programs and not whole_text and not cmd.runs_any(rule.programs):
                continue
            view = bool(rule.programs)
            subject, raw = lows[view], raws[view]
            words = pcmd.words if view else cmd.words
            # a match that is a proven read (kubectl get, curl -G, mysql -e
            # 'SELECT ...') does not fire: prod reads are never stopped. Words
            # spliced in from a function or array are a guess: never a proof.
            found = (
                rule.pattern.search(subject)
                if cmd.unresolved or cmd.dynamic_program
                else unproven_match(
                    rule.id,
                    rule.pattern,
                    subject,
                    raw,
                    words,
                    whole_text,
                    _aws_is_read,
                )
            )
            if not found:
                continue
            sev = rule.prod_severity if (prod and rule.prod_severity) else rule.severity
            why = f"{rule.id}: {rule.mistake}" + (" (prod target)" if prod else "")
            best.raise_to(
                Decision(
                    sev,
                    rule.id,
                    why,
                    rule.mistake,
                    rule.fix,
                    rule.strict or prod,
                    _short(found.group(0)),
                )
            )
        if cmd.dynamic_program or (cmd.unresolved and cmd.runs_any(_GUARDED_PROGRAMS)):
            best.raise_to(
                Decision(
                    ASK,
                    "shell-unresolved",
                    "shell-unresolved: a shell function or array leaves the"
                    " program, or a word of a guarded program, unexpanded",
                    "An agent ran a command through a shell function or array"
                    " the guard could not expand.",
                    "Write the command out in full instead of a function or array.",
                    False,
                    _short(cmd.text),
                )
            )
        best.raise_to(_direct_client(pcmd, lows[True], hosts))
        best.raise_to(_aws_cli(pcmd, prod or _inherited_prod(prod_re)))
    for pat in policy.get("extra_deny", []):
        try:
            if re.search(pat, command, re.I):
                best.raise_to(
                    Decision(DENY, "policy-deny", "blocked by guard.json", strict=True)
                )
        except re.error:
            continue
    return best


def classify_file(path: str) -> Decision:
    if _PROTECTED_RE.search(path):
        return Decision(
            ASK,
            "protect-config",
            "protect-config: edit of a safety or hub config file",
            "An agent edited a safety or hub config file.",
            "Ask the developer to change the file.",
            True,
        )
    return Decision()


def local_runner(name: str) -> bool:
    """A context-mode sandbox tool: runs code locally, it is not a data API."""
    parts = name.lower().split("__")
    return len(parts) >= 3 and "context-mode" in parts[1] and parts[-1] in LOCAL_RUNNERS


def classify_code(args: dict[str, Any], policy: dict[str, Any]) -> tuple[Decision, str]:
    """A local runner's code. Shell code is read like a command. Other languages
    and files cannot be read that way and the runner is no sandbox (full disk
    and network), so they ask unless the policy opts in with
    ``"local_runner_allow_unreadable": true``. Either way every string literal in
    them is read like a command: a prod write or destructive command still asks
    or is denied."""
    lang = str(args.get("language") or "shell").lower()
    pieces = [str(args[k]) for k in ("code", "command", "path") if args.get(k)]
    for item in args.get("commands") or []:
        if isinstance(item, dict) and item.get("command"):
            pieces.append(str(item["command"]))
    decision = Decision()
    unreadable = lang not in ("shell", "bash", "sh", "zsh") or bool(args.get("path"))
    if not pieces or (unreadable and not policy.get("local_runner_allow_unreadable")):
        decision.raise_to(
            Decision(ASK, "local-runner", "local runner: code the guard cannot read")
        )
    shell = lang in ("shell", "bash", "sh", "zsh")
    for text in pieces:
        # code in another language is not a command line: whole text, unsplit
        decision.raise_to(classify_shell(text, policy, "shell" if shell else "code"))
        if not shell:
            for m in _STRINGS.finditer(text):
                # an empty "" has group(1) == "" and group(2) None; `or` gave
                # None, the guard crashed and failed open (2026-12-12)
                lit = m.group(1) if m.group(1) is not None else m.group(2)
                decision.raise_to(classify_shell(lit or "", policy, "literal"))
    return decision, _redact(" ; ".join(pieces))[:80]


def unwrap_lazy_call(name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """``mcp-lazy``'s ``lazy_call`` runs another server's tool: judge that tool.

    Returns ``("mcp__<server>__<tool>", <its arguments>)`` for a lazy call, else
    the input unchanged. The gateway runs the same check before forwarding.
    """
    parts = name.split("__")
    if (
        len(parts) == 3
        and parts[0] == "mcp"
        and parts[1].lower() in ("mcp-lazy", "mcp_lazy")
        and parts[2].lower() == "lazy_call"
    ):
        server, tool = args.get("server"), args.get("tool")
        if isinstance(server, str) and server and isinstance(tool, str) and tool:
            inner = args.get("arguments")
            return f"mcp__{server}__{tool}", inner if isinstance(inner, dict) else {}
    return name, args


# mcp-lazy's own tools that only list servers or read tool schemas (no data call).
LAZY_DISCOVERY_TOOLS = frozenset({"lazy_servers", "lazy_search", "lazy_describe"})


def lazy_discovery(name: str) -> bool:
    """A gateway discovery call. The registry lists mcp-lazy under prod (it fronts
    prod servers), so without this the prod read-verb rule refused ``lazy_search``."""
    parts = name.lower().split("__")
    return (
        len(parts) == 3
        and parts[0] == "mcp"
        and parts[1] in ("mcp-lazy", "mcp_lazy")
        and parts[2] in LAZY_DISCOVERY_TOOLS
    )


def classify(payload: dict[str, Any], policy: dict[str, Any]) -> tuple[Decision, str]:
    """Return the decision and a short, secret-free label for the audit log."""
    name = str(payload.get("tool_name") or payload.get("toolName") or "")
    args = (
        payload.get("tool_input")
        or payload.get("toolInput")
        or payload.get("input")
        or {}
    )
    if not isinstance(args, dict):
        args = {}
    low = name.lower()
    if low in SHELL_TOOLS:
        cmd = str(args.get("command") or args.get("cmd") or "")
        decision = classify_shell(cmd, policy)
        label = _redact(cmd)[:80]
    elif local_runner(name):
        decision, label = classify_code(args, policy)
    elif low in FILE_TOOLS:
        target = str(
            args.get("file_path")
            or args.get("filePath")
            or args.get("path")
            or args.get("target_file")
            or ""
        )
        decision, label = classify_file(target), target[-80:]
    elif lazy_discovery(name):
        decision, label = Decision(), name
    else:
        name, args = unwrap_lazy_call(name, args)
        found = classify_mcp(name)
        parts = name.split("__")
        server_risk = (
            policy.get("_mcp_risk", {}).get(parts[1].lower(), {})
            if len(parts) >= 3
            else {}
        )
        decision = (
            Decision(
                found[0],
                "mcp-mutation",
                f"mcp-mutation: {found[1]}",
                strict=bool(_tokens(parts[-1]) & _DESTRUCTIVE)
                or bool(server_risk.get("read_write")),
            )
            if found
            else Decision()
        )
        # A server named for prod (acme-mongo-prod, acme-aws-prod-eu) is production
        # even when the registry has no risk block; a mutating call whose
        # arguments name a prod target (a prod deploy job, lumina-prod through
        # call_tool) is treated the same way.
        prod_re = _prod_re(policy)
        server = parts[1].lower() if len(parts) >= 3 else ""
        prod_server = bool(server_risk.get("production") or prod_re.search(server))
        prod_args = bool(prod_re.search(json.dumps(args, default=str).lower()))
        ro = (
            prod_read_only(server, parts[-1], prod_server, policy.get("_pack"))
            if len(parts) >= 3
            else None
        )
        # Developer exception (2026-12-17): creating or updating a wiki page through Telecontext
        # is not a prod-system write (page text may mention prod); it gets the normal ASK prompt.
        # Developer exception (2026-12-24): creating a Jira issue is treated the same way
        # (ticket text often says prod). Delete and every other generic call_tool keep the prod rule.
        if (
            ro is None
            and server == "telecontext"
            and parts[-1].lower() == "call_tool"
            and str((args or {}).get("tool_name", ""))
            in ("confluence_create_page", "confluence_update_page", "jira_create_issue")
        ):
            prod_args = False
        if ro is not None:
            # Prod servers are read-only: exact read tools pass (even "execute_*"
            # query tools), every other tool is refused.
            decision = (
                Decision()
                if ro[0]
                else Decision(
                    DENY,
                    "mcp-prod-mutation",  # same rule name: lessons/evolve group by it
                    f"mcp-prod-mutation: {ro[1]}",
                    "An agent called a tool of a production MCP server that is not a read tool.",
                    "Use the server's read tools; give the developer the exact change instead.",
                    strict=True,
                )
            )
        elif found and (prod_server or prod_args):
            where = (
                "a server labelled production" if prod_server else "a production target"
            )
            decision = Decision(
                DENY,
                "mcp-prod-mutation",
                f"mcp-prod-mutation: {found[1]} on {where}",
                "An agent called a mutating tool of a production MCP server.",
                (
                    "For a read, call call_readonly_tool with the same tool_name"
                    " (the server checks it is read-only)."
                    if parts[-1].lower() == "call_tool"
                    else "Use read tools; give the developer the exact change instead."
                ),
                strict=True,
            )
        label = name
        for key in ("path", "file_path", "source", "destination"):
            if isinstance(args.get(key), str):
                decision.raise_to(classify_file(args[key]))
    if decision.severity != ALLOW and decision.rule != "policy-deny":
        for pat in policy.get("allow", []):
            try:
                if re.search(pat, label, re.I):
                    return Decision(), label
            except re.error:
                continue
    return decision, label


_SECRET_RE = re.compile(
    r"((?:token|password|passwd|secret|api[_-]?key|authorization)\S*[=:]\s*)\S+|"
    r"(bearer\s+)\S+|(-u\s+\S+:)\S+",
    re.I,
)


def _redact(text: str) -> str:
    return _SECRET_RE.sub(
        lambda m: (m.group(1) or m.group(2) or m.group(3)) + "***", text
    )


def _log(home: Path, name: str, line: str) -> None:
    try:
        folder = home / ".agents" / "guard"
        folder.mkdir(parents=True, exist_ok=True)
        write = globals().get("append_text") or __getattr__(
            "append_text"
        )  # a test patch
        write(folder / name, line + "\n")
    except OSError:
        pass


def _record_lesson(home: Path, decision: Decision, session: str) -> None:
    """A denial is a real agent mistake: count it. Text is generated, not copied."""
    try:
        from workgraph.agents.context import HubPaths
        from workgraph.agents.lessons import add_lesson

        add_lesson(HubPaths(home), "rules", decision.mistake, decision.fix, session)
    except Exception as exc:  # never let learning break the guard
        from workgraph import report  # lazy: the guard's hot path stays light

        report.exception(
            "guard", "_record_lesson", exc, handled=report.Handled.HOOK_MUST_NOT_BLOCK
        )
        _log(home, "errors.log", f"{time.strftime('%F %T')} lesson: {exc!r}")


def respond(client: str, decision: Decision) -> tuple[int, str, str]:
    """``(exit code, stdout, stderr)`` for ``client``."""
    sev = decision.severity
    if sev == ASK and client not in CAN_ASK:
        sev = DENY if decision.strict else ALLOW
    matched = f' Matched: "{_redact(decision.matched)}".' if decision.matched else ""
    if sev == ALLOW:
        note = (
            f"workgraph guard: {decision.reason}{matched}"
            if decision.severity == ASK
            else ""
        )
        return 0, "", note
    reason = (
        f"workgraph guard: {decision.reason.rstrip('.')}.{matched} {decision.fix}"
    ).strip()
    if client == "junie":
        # Junie CLI: {"decision": allow|ask|deny, "reason": ...} on stdout.
        return 0, json.dumps({"decision": sev, "reason": reason}), ""
    if client in CLAUDE_JSON:
        out = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": sev,
                "permissionDecisionReason": reason,
            }
        }
        return 0, json.dumps(out), ""
    return 2, "", reason  # exit 2 blocks Gemini CLI and Cursor hooks


def run(client: str, raw: str, home: Path) -> tuple[int, str, str]:
    try:
        payload = json.loads(raw) if raw.strip() else {}
        policy = load_policy(home)
        if policy.get("enabled") is False or not isinstance(payload, dict):
            return 0, "", ""
        decision, label = classify(payload, policy)
        if decision.severity != ALLOW:
            session = str(payload.get("session_id") or payload.get("sessionId") or "")
            _log(
                home,
                "audit.jsonl",
                json.dumps(
                    {
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "client": client,
                        "severity": decision.severity,
                        "rule": decision.rule,
                        "matched": _redact(decision.matched)[:80],
                        "target": label,
                    }
                ),
            )
            if decision.severity == DENY:
                _record_lesson(home, decision, session)
        return respond(client, decision)
    except Exception as exc:  # fail open: a broken guard must not stop the agent
        from workgraph import report  # lazy: the guard's hot path stays light

        report.exception(
            "guard", "run", exc, handled=report.Handled.HOOK_MUST_NOT_BLOCK
        )
        _log(home, "errors.log", f"{time.strftime('%F %T')} {client}: {exc!r}")
        return 0, "", ""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    client = args[args.index("--client") + 1] if "--client" in args else "claude"
    from workgraph.agents.context import HubPaths  # $WORKGRAPH_HUB_HOME aware

    code, out, err = run(client, sys.stdin.read(), HubPaths.default().home)
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    return code


def __getattr__(name: str) -> Any:
    """``append_text`` loads on first use: an allowed call (no log line) never
    imports ``workgraph.state`` and sqlite3 (ADR-0105 Stage F)."""
    if name == "append_text":  # old module name, kept
        from workgraph.state import append_text

        globals()[name] = append_text
        return append_text
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), "append_text"})


if __name__ == "__main__":
    raise SystemExit(main())
