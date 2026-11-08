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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOW, ASK, DENY = "allow", "ask", "deny"
_RANK = {ALLOW: 0, ASK: 1, DENY: 2}
SHELL_TOOLS = {
    "bash", "shell", "run_shell_command", "execute_bash", "run_terminal_cmd",
    "terminal", "execute_command",
}  # fmt: skip
FILE_TOOLS = {
    "write", "edit", "multiedit", "notebookedit", "write_file", "replace",
    "create_file", "edit_file", "str_replace_editor",
}  # fmt: skip
CAN_ASK = {"claude"}

PROD_RE = re.compile(r"(?<![a-z0-9])(prod|production|prd)(?![a-z0-9])")
PROTECTED_PATHS = (
    r"\.agents/(guard|hooks|chains)\.json|\.claude/settings(\.local)?\.json|"
    r"\.cursor/hooks\.json|\.gemini/settings\.json|\.mcp/servers\.json|"
    r"\.agents/lessons/ledger\.json|\.agents/AGENTS\.md"
)
_PROTECTED_RE = re.compile(PROTECTED_PATHS)


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    pattern: re.Pattern[str]
    mistake: str  # generated lesson text (no command content)
    fix: str
    prod_severity: str | None = None  # severity when a prod word is present
    strict: bool = False  # deny when the client cannot ask


def _r(rid: str, sev: str, pat: str, mistake: str, fix: str, **kw: Any) -> Rule:
    return Rule(rid, sev, re.compile(pat, re.I), mistake, fix, **kw)


_MUT_VERBS = (
    r"delete|apply|create|replace|patch|scale|rollout|exec|edit|drain|cordon|"
    r"uninstall|upgrade|install|set|annotate|label|taint|cp"
)
SHELL_RULES: tuple[Rule, ...] = (
    _r("rm-home", DENY, r"\brm\s+(-\w+\s+)*-\w*[rf]\w*\s+(-\w+\s+)*(/|~|\$home|\*)(\s|$)",
       "An agent ran a recursive delete on the root, home or a wildcard.",
       "Delete only named paths inside the project, after listing them."),
    _r("force-push", ASK, r"\bgit\s+push\b[^;&|]*(--force\b|\s-f\b)",
       "An agent force-pushed.", "Use a normal push or --force-with-lease on a feature branch.",
       prod_severity=DENY),
    _r("git-push", ASK, r"\bgit\s+push\b", "An agent pushed to a remote.",
       "Leave pushing to the developer unless asked."),
    _r("git-destructive", ASK, r"\bgit\s+(reset\s+--hard|clean\s+-\w*f|branch\s+-D)\b",
       "An agent ran a destructive git command.", "Use a safe alternative or ask first."),
    _r("sql-destructive", ASK,
       r"\b(drop\s+(table|database|schema)|truncate\s+table|delete\s+from\s+\w+\s*(;|\"|'|$))",
       "An agent ran destructive SQL.", "Run it only on a local database, with a WHERE clause.",
       prod_severity=DENY, strict=True),
    _r("db-client", ALLOW, r"\b(psql|mysql|mongosh?|redis-cli|sqlcmd)\b",
       "An agent opened a database client on a prod target.",
       "Use read-only tooling on non-prod data, or ask the developer.",
       prod_severity=ASK, strict=True),
    _r("kube-mutate", ASK, rf"\b(kubectl|helm|oc)\b[^;&|]*\b({_MUT_VERBS})\b",
       "An agent ran a mutating kubectl/helm command.",
       "Use get, describe and logs; ask the developer to apply changes.",
       prod_severity=DENY, strict=True),
    _r("cloud-mutate", ASK,
       r"\b(aws\s+\S+\s+(delete|terminate|put|create|update|remove|modify|stop|start|run|invoke|publish)\S*"
       r"|terraform\s+(apply|destroy)|gcloud\b[^;&|]*\b(delete|create|update)\b|az\b[^;&|]*\b(delete|create|update)\b)",
       "An agent ran a mutating cloud command.", "Use describe/list calls; ask the developer for changes.",
       prod_severity=DENY, strict=True),
    _r("http-mutate", ASK,
       r"\bcurl\b(?![^;&|]*(localhost|127\.0\.0\.1|\[::1\]))[^;&|]*"
       r"((-x|--request)\s*=?\s*(post|put|patch|delete)\b|\s-d\s|--data)",
       "An agent sent a mutating HTTP request to a remote host.",
       "Use GET, or ask the developer to run the write.",
       prod_severity=DENY, strict=True),
    _r("publish", ASK,
       r"\b((npm|yarn|pnpm)\s+publish|docker\s+push|twine\s+upload|gh\s+release\s+create|mvn\s+deploy)\b",
       "An agent published an artifact.", "Leave publishing to the developer."),
    _r("secrets-read", ASK, r"\bsecurity\s+(find|dump)-|\.aws/credentials|\.ssh/id_|\.netrc",
       "An agent read a credential store.", "Use the tool's own auth; never read credential files."),
    _r("hub-human-only", ASK,
       r"\bagents\s+(lessons\s+(promote|reject)|todo\s+(done|drop)|mcp\s+(add|remove)|connections\s+reveal|approve|unhide|hide|uninstall|restore|autosync\s+uninstall)\b",
       "An agent ran a human-only hub command.", "Ask the developer to run it.", strict=True),
    _r("protect-config", ASK,
       rf"(>>?|\btee\b|\bsed\s+-i|\bmv\b|\bcp\b|\brm\b|\bperl\s+-pi|\bpython3?\b[^;&|]*open)[^;&|]*({PROTECTED_PATHS})",
       "An agent edited a safety or hub config file through the shell.",
       "Ask the developer to change the file.", strict=True),
)  # fmt: skip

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
_READ_FIRST = {
    "get", "list", "search", "read", "query", "find", "fetch", "describe", "show",
    "resolve", "retrieve", "explore", "view", "check", "count", "info", "open",
    "download",
}  # fmt: skip


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[_\-.]+", name.lower()) if t}


def classify_mcp(tool_name: str) -> tuple[str, str] | None:
    """``(severity, why)`` for an ``mcp__<server>__<tool>`` name, or None."""
    parts = tool_name.split("__")
    if len(parts) < 3 or parts[0] != "mcp":
        return None
    server, tool = parts[1].lower(), "__".join(parts[2:]).lower()
    if tool == "call_readonly_tool":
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


@dataclass
class Decision:
    severity: str = ALLOW
    rule: str = ""
    reason: str = ""
    mistake: str = ""
    fix: str = ""
    strict: bool = False

    def raise_to(self, other: Decision) -> None:
        if _RANK[other.severity] > _RANK[self.severity]:
            self.__dict__.update(other.__dict__)


def load_policy(home: Path) -> dict[str, Any]:
    path = home / ".agents" / "guard.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        policy = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        policy = {}
    policy["_mcp_risk"] = load_mcp_risk(home)
    return policy


def load_mcp_risk(home: Path) -> dict[str, dict[str, Any]]:
    """Registry risk blocks by lower-case server name (ADR-0050).

    ``{"read_write": bool, "production": bool}``. Unreadable -> nothing (the
    guard fails open on its own errors, never on a missing registry).
    """
    try:
        data = json.loads((home / ".mcp" / "servers.json").read_text("utf-8"))
        servers = data.get("servers", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for name, entry in servers.items() if isinstance(servers, dict) else []:
        block = entry.get("workgraph") if isinstance(entry, dict) else None
        if not isinstance(block, dict):
            continue
        envs = [str(e).lower() for e in block.get("environments") or []]
        out[str(name).lower()] = {
            "read_write": block.get("access") == "read-write",
            "production": any(PROD_RE.search(e) for e in envs),
        }
    return out


def _prod_re(policy: dict[str, Any]) -> re.Pattern[str]:
    extra = [re.escape(str(w).lower()) for w in policy.get("extra_prod_words", [])]
    if not extra:
        return PROD_RE
    return re.compile(
        PROD_RE.pattern + "|(?<![a-z0-9])(" + "|".join(extra) + ")(?![a-z0-9])"
    )


def classify_shell(command: str, policy: dict[str, Any]) -> Decision:
    text = " ".join(command.lower().split())
    prod = _prod_re(policy).search(text) is not None
    best = Decision()
    for rule in SHELL_RULES:
        if not rule.pattern.search(text):
            continue
        sev = rule.prod_severity if (prod and rule.prod_severity) else rule.severity
        why = f"{rule.id}: {rule.mistake}" + (" (prod target)" if prod else "")
        best.raise_to(
            Decision(sev, rule.id, why, rule.mistake, rule.fix, rule.strict or prod)
        )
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
    elif low in FILE_TOOLS:
        target = str(
            args.get("file_path") or args.get("path") or args.get("target_file") or ""
        )
        decision, label = classify_file(target), target[-80:]
    else:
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
        if found and server_risk.get("production"):
            decision = Decision(
                DENY,
                "mcp-prod-mutation",
                f"mcp-prod-mutation: {found[1]} on a server labelled production",
                "An agent called a mutating tool of a production MCP server.",
                "Use read tools; give the developer the exact change instead.",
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
        with (folder / name).open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _record_lesson(home: Path, decision: Decision, session: str) -> None:
    """A denial is a real agent mistake: count it. Text is generated, not copied."""
    try:
        from workgraph.agents.context import HubPaths
        from workgraph.agents.lessons import add_lesson

        add_lesson(HubPaths(home), "rules", decision.mistake, decision.fix, session)
    except Exception as exc:  # never let learning break the guard
        _log(home, "errors.log", f"{time.strftime('%F %T')} lesson: {exc!r}")


def respond(client: str, decision: Decision) -> tuple[int, str, str]:
    """``(exit code, stdout, stderr)`` for ``client``."""
    sev = decision.severity
    if sev == ASK and client not in CAN_ASK:
        sev = DENY if decision.strict else ALLOW
    if sev == ALLOW:
        note = f"workgraph guard: {decision.reason}" if decision.severity == ASK else ""
        return 0, "", note
    reason = f"workgraph guard: {decision.reason.rstrip('.')}. {decision.fix}".strip()
    if client == "claude":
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
                        "target": label,
                    }
                ),
            )
            if decision.severity == DENY:
                _record_lesson(home, decision, session)
        return respond(client, decision)
    except Exception as exc:  # fail open: a broken guard must not stop the agent
        _log(home, "errors.log", f"{time.strftime('%F %T')} {client}: {exc!r}")
        return 0, "", ""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    client = args[args.index("--client") + 1] if "--client" in args else "claude"
    code, out, err = run(client, sys.stdin.read(), Path.home())
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
