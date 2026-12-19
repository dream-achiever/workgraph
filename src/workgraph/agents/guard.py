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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.state import append_text

ALLOW, ASK, DENY = "allow", "ask", "deny"
_RANK = {ALLOW: 0, ASK: 1, DENY: 2}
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

PROD_RE = re.compile(r"(?<![a-z0-9])(prod|production|prd)(?![a-z0-9])")
PROTECTED_PATHS = (
    # schedule/remedies: background jobs and repairs run later without a person
    r"\.agents/(guard|hooks|chains|schedule|remedies)\.json|"
    r"\.claude/settings(\.local)?\.json|"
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
    # Checked only for a command that runs one of these programs, as the
    # program itself or as a later word (``aws-vault exec x -- aws ...``).
    # Empty: checked against every executed command (paths, SQL, redirects).
    programs: frozenset[str] = frozenset()


def _r(
    rid: str, sev: str, pat: str, mistake: str, fix: str, *progs: str, **kw: Any
) -> Rule:
    return Rule(
        rid, sev, re.compile(pat, re.I), mistake, fix, programs=frozenset(progs), **kw
    )


_MUT_VERBS = (
    r"delete|apply|create|replace|patch|scale|rollout|exec|edit|drain|cordon|"
    r"uninstall|upgrade|install|set|annotate|label|taint|cp"
)
SHELL_RULES: tuple[Rule, ...] = (
    _r("rm-home", DENY, r"\brm\s+(-\w+\s+)*-\w*[rf]\w*\s+(-\w+\s+)*(/|~|\$home|\*)(\s|$)",
       "An agent ran a recursive delete on the root, home or a wildcard.",
       "Delete only named paths inside the project, after listing them.", "rm"),
    _r("force-push", ASK, r"\bgit\s+push\b[^;&|]*(--force\b|\s-f\b)",
       "An agent force-pushed.", "Use a normal push or --force-with-lease on a feature branch.",
       "git", prod_severity=DENY),
    _r("commit-no-verify", ASK,
       r"\bgit\s+((-c|-C)\s+\S+\s+)*commit\b[^;&|]*(--no-verify\b|\s-[a-zA-Z]*n[a-zA-Z]*(\s|$))|\bgit\s+-c\s+core\.hookspath=",
       "An agent skipped the pre-commit hook.",
       "Fix what the hook found (remove the secret or the file); a person decides on a bypass.",
       "git", strict=True),
    _r("git-push", ASK, r"\bgit\s+push\b", "An agent pushed to a remote.",
       "Leave pushing to the developer unless asked.", "git"),
    _r("git-destructive", ASK, r"\bgit\s+(reset\s+--hard|clean\s+-\w*f|branch\s+-D)\b",
       "An agent ran a destructive git command.", "Use a safe alternative or ask first.", "git"),
    _r("sql-destructive", ASK,
       r"\b(drop\s+(table|database|schema)|truncate\s+table|delete\s+from\s+\w+\s*(;|\"|'|$))",
       "An agent ran destructive SQL.", "Run it only on a local database, with a WHERE clause.",
       prod_severity=DENY, strict=True),
    _r("db-client", ALLOW, r"\b(psql|mysql|mongosh?|redis-cli|sqlcmd)\b",
       "An agent opened a database client on a prod target.",
       "Use read-only tooling on non-prod data, or ask the developer.",
       "psql", "mysql", "mongo", "mongosh", "redis-cli", "sqlcmd",
       prod_severity=ASK, strict=True),
    # The program must be a whole shell word: a hyphenated data word such as a
    # CI job name (``deploy-<kube>-apply-prod``) is not a command. Verbs keep
    # ``\b`` so hyphenated verbs (``delete-instances``, ``set-context``) count.
    _r("kube-mutate", ASK, rf"(?<![\w.-])(kubectl|helm|oc)(?![\w.-])[^;&|]*\b({_MUT_VERBS})\b",
       "An agent ran a mutating kubectl/helm command.",
       "Use get, describe and logs; ask the developer to apply changes.",
       "kubectl", "helm", "oc", prod_severity=DENY, strict=True),
    _r("cloud-mutate", ASK,
       r"\b(aws\s+\S+\s+(delete|terminate|put|create|update|remove|modify|stop|start|run|invoke|publish)\S*"
       r"|terraform(\s+-\S+)*\s+(apply|destroy)|(?<![\w.-])(gcloud|az)(?![\w.-])[^;&|]*\b(delete|create|update)\b)",
       "An agent ran a mutating cloud command.", "Use describe/list calls; ask the developer for changes.",
       "aws", "terraform", "gcloud", "az", prod_severity=DENY, strict=True),
    _r("http-mutate", ASK,
       r"\bcurl\b(?![^;&|]*(localhost|127\.0\.0\.1|\[::1\]))[^;&|]*"
       r"((-x|--request)\s*=?\s*(post|put|patch|delete)\b|\s-d\s|--data)",
       "An agent sent a mutating HTTP request to a remote host.",
       "Use GET, or ask the developer to run the write.",
       "curl", prod_severity=DENY, strict=True),
    _r("publish", ASK,
       r"\b((npm|yarn|pnpm)\s+publish|docker\s+push|twine\s+upload|gh\s+release\s+create|mvn\s+deploy)\b",
       "An agent published an artifact.", "Leave publishing to the developer.",
       "npm", "yarn", "pnpm", "docker", "twine", "gh", "mvn"),
    _r("secrets-read", ASK, r"\bsecurity\s+(find|dump)-|\.aws/credentials|\.ssh/id_|\.netrc",
       "An agent read a credential store.", "Use the tool's own auth; never read credential files."),
    _r("hub-human-only", ASK,
       r"\bagents\s+(lessons\s+(promote|reject|review)|todo\s+(done|drop|age\b[^;&|]*--answer)|skills\s+archive\b[^;&|]*--yes|adopt\b[^;&|]*--(yes|undo)|mcp\s+(add|remove)|mcp\s+(apply-pending|install)|pending\s+(apply|reject|show\b[^;&|]*--run-tests)|models\s+uninstall|secret\s+set|trigger\s+(add|remove)|connections\s+reveal|approve|unhide|hide|uninstall|restore|autosync\s+uninstall|schedule\s+(add|remove|install|uninstall)|backup\s+(init|schedule\s+install|restore\b[^;&|]*--apply)|precommit\s+baseline)\b",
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
# Exact tool names that only read but contain a mutating word (diagnose_dag_run
# reads a DAG run and its task instances; "run" is a noun here). Keep this list
# exact: a prefix or word match would also let real writes through.
_READ_TOOLS = {"diagnose_dag_run"}

# Prod MCP servers are read-only: on an FMP server that is prod (fmp-<store>-prod*)
# or shows prod (fmp-grafana-*), only these exact read tools pass and every other
# tool is refused, whatever verb its name starts with. Same lists as the read-only
# proxy in ~/.mcp/bin/fmp-prod / fmp-nonprod and campaign-ai-dlc
# guardrails/fmp_query_guard/policy.py; keep them in step. Lower case.
_PROD_READ_TOOLS: dict[str, frozenset[str]] = {
    store: frozenset(t.lower() for t in tools.split())
    for store, tools in {
        "mongo": "find aggregate count list-databases list-collections collection-schema "
        "collection-indexes collection-storage-size db-stats explain",
        "redis": "get hget hexists type llen lrange zrange xrange json_get scan_keys dbsize info",
        "kafka": "list-topics search-topics-by-name get-topic-config list-consumer-groups "
        "describe-consumer-group get-consumer-group-lag get-partition-offsets",
        "mysql": "mysql_query",  # SQL checked by the proxy and query guard
        "opensearch": "ListIndexTool IndexMappingTool SearchIndexTool MsearchTool CountTool "
        "ExplainTool ClusterHealthTool PPLQueryTool GetShardsTool GetClusterStateTool "
        "GetIndexInfoTool GetIndexStatsTool CatNodesTool GetNodesTool GetAllocationTool "
        "GetLongRunningTasksTool ListClustersTool",
        "cloudwatch": "describe_log_groups analyze_log_group execute_log_insights_query "
        "execute_cwl_insights_batch get_logs_insight_query_results get_metric_data "
        "get_metric_metadata analyze_metric get_active_alarms get_alarm_history "
        "get_recommended_metric_alarms execute_promql_query execute_promql_range_query "
        "get_promql_labels get_promql_label_values get_promql_series "
        "recommend_indexes_account recommend_indexes_loggroup",
        "aws": "call_aws suggest_aws_commands",  # commands checked by the proxy and query guard
        "airflow": "list_dags get_dag_details get_dag_source get_dag_stats list_dag_runs "
        "get_dag_run list_tasks get_task get_task_instance get_task_logs list_assets "
        "list_asset_events get_upstream_asset_events list_dag_warnings list_import_errors "
        "explore_dag diagnose_dag_run get_system_health get_airflow_version list_pools "
        "get_pool list_plugins list_providers",
        "grafana": "alerting_manage_routing alerting_rules_read alerting_silences_read "
        "analyze_loki_labels check_datasources_health generate_deeplink get_annotation_tags "
        "get_annotations get_dashboard_by_uid get_dashboard_panel_queries "
        "get_dashboard_property get_dashboard_summary get_datasource "
        "list_cloudwatch_dimension_values list_cloudwatch_dimensions "
        "list_cloudwatch_log_group_fields list_cloudwatch_log_groups list_cloudwatch_metrics "
        "list_cloudwatch_namespaces list_dashboard_versions list_datasources "
        "list_loki_label_names list_loki_label_values list_prometheus_label_names "
        "list_prometheus_label_values list_prometheus_metric_metadata "
        "list_prometheus_metric_names query_cloudwatch query_cloudwatch_logs "
        "query_elasticsearch query_loki_logs query_loki_patterns query_loki_stats "
        "query_prometheus query_prometheus_histogram search_dashboards search_folders",
        "zenduty": "get_current_on_call get_incident list_incident_updates list_incidents "
        "list_teams search_incidents",
        "dynatrace": "adaptive-anomaly-detector ask-dynatrace-docs create-dql execute-dql "
        "explain-dql find-documents find-troubleshooting-guides get-entity-id "
        "get-entity-name get-events-for-kubernetes-cluster get-problem-by-id query-problems "
        "seasonal-baseline-anomaly-detector static-threshold-analyzer timeseries-forecast "
        "timeseries-novelty-detection",
        "eks": "get_cloudwatch_logs get_cloudwatch_metrics get_eks_insights "
        "get_eks_metrics_guidance get_eks_vpc_config get_k8s_events get_pod_logs "
        "list_api_versions list_k8s_resources manage_k8s_resource "
        "search_eks_troubleshoot_guide",
    }.items()
}  # fmt: skip
# Any other prod server: only tools whose name starts with a read verb pass.
# "resolve", "open" and "download" are left out (resolve_incident changes data).
_PROD_READ_FIRST = _READ_FIRST - {"resolve", "open", "download"}


def prod_read_only(
    server: str, tool: str, prod_server: bool
) -> tuple[bool, str] | None:
    """``(is_read, why)`` when ``server`` is a prod (or prod-showing) MCP server, else None."""
    m = re.match(r"fmp-([a-z0-9]+)-", server)
    store = m.group(1) if m else ""
    if store in _PROD_READ_TOOLS and (prod_server or store == "grafana"):
        if tool.lower() in _PROD_READ_TOOLS[store]:
            return True, ""
        return (
            False,
            f"{tool!r} is not a read tool of prod {store} (read-only allow-list)",
        )
    if not prod_server:
        return None
    if re.split(r"[_\-.]+", tool.lower())[0] in _PROD_READ_FIRST:
        return True, ""
    return (
        False,
        f"{tool!r} does not start with a read verb (prod servers are read-only)",
    )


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


@dataclass
class Decision:
    severity: str = ALLOW
    rule: str = ""
    reason: str = ""
    mistake: str = ""
    fix: str = ""
    strict: bool = False
    matched: str = ""  # short text that made the rule fire (shown and logged redacted)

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
    policy["_prod_hosts"] = load_prod_hosts(home)
    return policy


def load_prod_hosts(home: Path) -> list[str]:
    """Lower-case host names of connections labelled production (ADR-0054).

    Read from ``~/.agents/connections.json``: a connection whose
    ``environments`` match prod/production/prd. The port is dropped. Unreadable
    -> nothing (the guard never fails because the registry is missing).
    """
    try:
        from workgraph.agents.connections import load_connections
        from workgraph.agents.context import HubPaths

        conns = load_connections(HubPaths(home))
    except Exception:  # c) the guard never fails on a broken registry: record it
        from workgraph import report  # lazy: the guard's hot path stays light

        report.exception(
            "guard",
            "read prod hosts from connections.json",
            handled=report.Handled.HOOK_MUST_NOT_BLOCK,
        )
        return []
    hosts: set[str] = set()
    entries: list[Any] = list(conns.values())  # hand-edited file: check each shape
    for conn in entries:
        if not isinstance(conn, dict):
            continue
        envs = conn.get("environments") or []
        envs = [envs] if isinstance(envs, str) else envs
        if not any(PROD_RE.search(str(e).lower()) for e in envs):
            continue
        for host in conn.get("hosts") or []:
            name = str(host).strip().lower()
            name = re.sub(r":\d+$", "", name)
            if name:
                hosts.add(name)
    return sorted(hosts)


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


# ---- shell splitting (B1) ------------------------------------------------------
# The guard matches rules against the commands that will actually run, not the
# raw text: heredoc bodies written to files, echo/printf arguments, grep
# patterns and commit messages are data. Substitutions and ``bash -c`` /
# ``eval`` / ``ssh host CMD`` strings run, so they are split again. Anything the
# splitter cannot read falls back to whole-text matching (never more lenient).


class ShellParseError(ValueError):
    """The command is not plain enough to split; callers fall back to whole text."""


_SUB = "$(...)"  # placeholder for a substitution inside a word (its body is split separately)
_MAX_DEPTH = 8
_REDIR_RE = re.compile(r"<<<|<<-|<<|<>|<&|>>|>&|>\||<|>")
_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
_NEEDS_QUOTE_RE = re.compile(r"[\s;&|<>()'\"\\#`]")
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})
_KEYWORDS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"}
)
_ECHO = frozenset({"echo", "printf"})
_GREP_VALUE_OPTS = {
    "grep": {"-A", "-B", "-C", "-m", "-f", "-d", "-D"},
    "rg": {
        "-A",
        "-B",
        "-C",
        "-m",
        "-g",
        "-t",
        "-T",
        "-j",
        "-M",
        "-E",
        "-f",
        "--glob",
        "--iglob",
        "--type",
        "--type-not",
        "--max-count",
        "--context",
        "--after-context",
        "--before-context",
        "--threads",
        "--max-columns",
        "--encoding",
        "--file",
        "--sort",
        "--sortr",
    },
    "ag": {"-A", "-B", "-C", "-m", "-G", "-g", "--ignore"},
}
_GREP_VALUE_OPTS |= {
    "egrep": _GREP_VALUE_OPTS["grep"],
    "fgrep": _GREP_VALUE_OPTS["grep"],
    "ack": _GREP_VALUE_OPTS["ag"],
}
_MESSAGE_OPTS = frozenset(
    {
        "-m",
        "--message",
        "--body",
        "--title",
        "--description",
        "--notes",
        "--grep",
        "-S",
        "-G",
    }
)
# Programs whose stdin is text and whose output is that text: data passes through.
_DATA_PROGRAMS = frozenset(
    {
        "cat",
        "tee",
        "echo",
        "printf",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "ack",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
        "less",
        "more",
        "jq",
        "yq",
        "cut",
        "tr",
        "base64",
        "sed",
        "column",
        "fold",
        "nl",
        "diff",
        "pbcopy",
        "xxd",
        "true",
        ":",
        "fmt",
        "rev",
        "tac",
        "paste",
        "shasum",
        "md5",
        "read",
    }
)
# Wrappers that run the next word as the program: {name: options that take a value}.
_WRAPPERS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "-R", "-T"}
    ),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "-C", "-P"}),
    "nohup": frozenset(),
    "time": frozenset(),
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset({"-a"}),
    "nice": frozenset({"-n"}),
    "caffeinate": frozenset({"-t", "-w"}),
    "unbuffer": frozenset(),
    "stdbuf": frozenset(),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "gtimeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "xargs": frozenset({"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "-J", "-R"}),
}
_WRAPPER_POSITIONALS = {"timeout": 1, "gtimeout": 1}  # the duration
_SSH_VALUE_OPTS = frozenset(
    {
        "-p",
        "-i",
        "-l",
        "-o",
        "-F",
        "-J",
        "-L",
        "-R",
        "-D",
        "-b",
        "-c",
        "-E",
        "-e",
        "-I",
        "-m",
        "-O",
        "-Q",
        "-S",
        "-W",
        "-w",
        "-B",
    }
)
_SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})


@dataclass
class _Seg:
    """One simple command as the lexer saw it."""

    words: list[str] = field(default_factory=list)
    redirs: list[tuple[str, str]] = field(default_factory=list)
    stdin: list[str] = field(default_factory=list)  # heredoc bodies and here-strings
    subs: list[str] = field(default_factory=list)  # $(...), `...`, <(...) bodies
    piped: bool = False  # stdout goes to the next segment

    def empty(self) -> bool:
        return not (self.words or self.redirs or self.stdin or self.subs)


class _Lexer:
    """A small POSIX-shell lexer: quotes, escapes, operators, substitutions, heredocs."""

    def __init__(self, text: str, start: int = 0) -> None:
        self.s = text
        self.i = start

    def parse(self, in_sub: bool = False) -> list[_Seg]:
        s, n = self.s, len(self.s)
        segs: list[_Seg] = []
        cur = _Seg()
        word: list[str] = []
        started = quoted = False
        target: str | None = None  # redirection operator waiting for its word
        pending: list[tuple[str, bool, bool, _Seg]] = (
            []
        )  # delimiter, strip tabs, quoted, owner
        depth = 0

        def finish_word() -> None:
            nonlocal word, started, quoted, target
            if not started:
                return
            text = "".join(word)
            if target is None:
                cur.words.append(text)
            elif target in ("<<", "<<-"):
                pending.append((text, target == "<<-", quoted, cur))
            elif target == "<<<":
                cur.stdin.append(text)
            else:
                cur.redirs.append((target, text))
            word, started, quoted, target = [], False, False, None

        def end_seg(piped: bool = False) -> None:
            nonlocal cur
            finish_word()
            if target is not None:
                raise ShellParseError("redirection without a target")
            if cur.empty():
                if piped:
                    raise ShellParseError("empty pipeline stage")
                return
            cur.piped = piped
            segs.append(cur)
            cur = _Seg()

        while self.i < n:
            c = s[self.i]
            nxt = s[self.i + 1] if self.i + 1 < n else ""
            if c == "\\":
                if nxt != "\n":
                    word.append(nxt)
                    started = True
                self.i += 2
            elif c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ShellParseError("unterminated single quote")
                word.append(s[self.i + 1 : j])
                started = quoted = True
                self.i = j + 1
            elif c == '"':
                self.i += 1
                word.append(self._dquote(cur.subs))
                started = quoted = True
            elif c == "`":
                cur.subs.append(self._backtick())
                word.append(_SUB)
                started = True
            elif c == "$" and nxt == "(":
                cur.subs.append(self._paren(self.i + 2))
                word.append(_SUB)
                started = True
            elif c == "$" and nxt == "{":
                j = s.find("}", self.i)
                if j < 0:
                    raise ShellParseError("unterminated ${")
                word.append(s[self.i : j + 1])
                started = True
                self.i = j + 1
            elif c in "<>" and nxt == "(":  # process substitution
                cur.subs.append(self._paren(self.i + 2))
                word.append(_SUB)
                started = True
            elif c == "#" and not started:
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif c in " \t\r":
                finish_word()
                self.i += 1
            elif c == "\n":
                end_seg()
                self.i += 1
                if pending:
                    self._heredocs(pending)
                    pending.clear()
            elif c == ";":
                if nxt == ";":
                    raise ShellParseError("case statement")
                end_seg()
                self.i += 1
            elif c == "&":
                if nxt == ">":
                    finish_word()
                    if target is not None:
                        raise ShellParseError("double redirection")
                    target = "&>>" if s.startswith("&>>", self.i) else "&>"
                    self.i += len(target)
                else:
                    end_seg()
                    self.i += 2 if nxt == "&" else 1
            elif c == "|":
                end_seg(piped=nxt != "|")
                self.i += 2 if nxt in "|&" and nxt else 1
            elif c == "(":
                if started:
                    raise ShellParseError("function or array syntax")
                end_seg()
                depth += 1
                self.i += 1
            elif c == ")":
                end_seg()
                self.i += 1
                if depth:
                    depth -= 1
                elif in_sub:
                    if pending:
                        raise ShellParseError("heredoc not closed")
                    return segs
                else:
                    raise ShellParseError("unbalanced )")
            elif c in "<>":
                if started and not quoted and word and "".join(word).isdigit():
                    word, started = [], False  # a file-descriptor prefix: 2>
                else:
                    finish_word()
                if target is not None:
                    raise ShellParseError("double redirection")
                match = _REDIR_RE.match(s, self.i)
                assert match is not None
                target = match.group(0)
                self.i = match.end()
            else:
                word.append(c)
                started = True
                self.i += 1
        end_seg()
        if in_sub or depth or pending:
            raise ShellParseError("unterminated substitution, subshell or heredoc")
        return segs

    def _dquote(self, subs: list[str]) -> str:
        s, n = self.s, len(self.s)
        out: list[str] = []
        while self.i < n:
            c = s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\" and self.i + 1 < n and s[self.i + 1] in '$`"\\\n':
                if s[self.i + 1] != "\n":
                    out.append(s[self.i + 1])
                self.i += 2
            elif c == "`":
                subs.append(self._backtick())
                out.append(_SUB)
            elif s.startswith("$(", self.i):
                subs.append(self._paren(self.i + 2))
                out.append(_SUB)
            else:
                out.append(c)
                self.i += 1
        raise ShellParseError("unterminated double quote")

    def _backtick(self) -> str:
        s, j, out = self.s, self.i + 1, []
        while j < len(s):
            if s[j] == "\\" and j + 1 < len(s):
                out.append(s[j + 1] if s[j + 1] in "`\\$" else s[j : j + 2])
                j += 2
            elif s[j] == "`":
                self.i = j + 1
                return "".join(out)
            else:
                out.append(s[j])
                j += 1
        raise ShellParseError("unterminated backtick")

    def _paren(self, start: int) -> str:
        inner = _Lexer(self.s, start)
        inner.parse(in_sub=True)
        self.i = inner.i
        return self.s[start : inner.i - 1]

    def _heredocs(self, pending: list[tuple[str, bool, bool, _Seg]]) -> None:
        s, n = self.s, len(self.s)
        for delim, strip, quoted, owner in pending:
            lines: list[str] = []
            while True:
                if self.i >= n:
                    raise ShellParseError("heredoc not closed")
                j = s.find("\n", self.i)
                end = n if j < 0 else j
                line = s[self.i : end]
                self.i = n if j < 0 else j + 1
                if strip:
                    line = line.lstrip("\t")
                if line == delim:
                    break
                lines.append(line)
            body = "\n".join(lines)
            owner.stdin.append(body)
            if not quoted:  # <<EOF (unquoted) still runs $(...) and `...`
                owner.subs.extend(_expansions(body))


def _expansions(text: str) -> list[str]:
    """Bodies of ``$(...)`` and backtick substitutions in expanding text."""
    lx, out = _Lexer(text), []
    while lx.i < len(text):
        if text[lx.i] == "\\":
            lx.i += 2
        elif text[lx.i] == "`":
            out.append(lx._backtick())
        elif text.startswith("$(", lx.i):
            out.append(lx._paren(lx.i + 2))
        else:
            lx.i += 1
    return out


@dataclass
class _Cmd:
    """A command that will run: its words with data removed, and its text."""

    words: list[str]
    text: str
    context: str = ""  # wrappers and outer commands (sudo, ssh host, bash -c)

    def runs_any(self, programs: frozenset[str]) -> bool:
        return any(_base(w) in programs for w in self.words)


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1].lower()


def _q(word: str) -> str:
    if not word or _NEEDS_QUOTE_RE.search(word):
        return "'" + word.replace("'", "'\\''") + "'"
    return word


def _join(words: list[str]) -> str:
    return " ".join(_q(w) for w in words)


def _unwrap(words: list[str], assigns: list[str]) -> tuple[list[str], list[str]]:
    wrapper: list[str] = []
    while words and _base(words[0]) in _WRAPPERS:
        name = _base(words[0])
        opts = _WRAPPERS[name]
        wrapper.append(words.pop(0))
        while words:
            w = words[0]
            if w == "--":
                wrapper.append(words.pop(0))
                break
            if name == "env" and _ASSIGN_RE.match(w):
                assigns.append(words.pop(0))
                wrapper.append(assigns[-1])
            elif name == "env" and w in ("-S", "--split-string") and len(words) > 1:
                wrapper.append(words.pop(0))
                words[:1] = words[0].split()
            elif w.startswith("-") and len(w) > 1:
                wrapper.append(words.pop(0))
                if w in opts and words:
                    wrapper.append(words.pop(0))
            else:
                break
        for _ in range(_WRAPPER_POSITIONALS.get(name, 0)):
            if words:
                wrapper.append(words.pop(0))
        while words and _ASSIGN_RE.match(words[0]):
            assigns.append(words.pop(0))
    return wrapper, words


def _shell_script(words: list[str]) -> str | None:
    """The script of ``bash [-opts] -c SCRIPT``, or None when there is no -c."""
    i = 1
    while i < len(words):
        w = words[i]
        if w in _SHELL_VALUE_OPTS:
            i += 2
            continue
        if w.startswith("-") and not w.startswith("--") and "c" in w[1:]:
            return words[i + 1] if i + 1 < len(words) else None
        if not (w.startswith("-") or w.startswith("+")):
            return None  # a script file
        i += 1
    return None


def _ssh_remote(words: list[str]) -> tuple[int, str]:
    """``(index after host, remote command)`` for ``ssh [opts] host [cmd...]``."""
    i = 1
    while i < len(words):
        w = words[i]
        if w.startswith("-") and len(w) > 1:
            i += 2 if w in _SSH_VALUE_OPTS else 1
            continue
        return i + 1, " ".join(words[i + 1 :])
    return len(words), ""


def _drop_grep_pattern(words: list[str], value_opts: set[str]) -> list[str]:
    out, have_e, dropped, i = [words[0]], False, False, 1
    while i < len(words):
        w = words[i]
        if w in ("-e", "--regexp"):
            have_e, i = True, i + 2
        elif w.startswith("--regexp=") or (w.startswith("-e") and len(w) > 2):
            have_e, i = True, i + 1
        elif w.startswith("-") and len(w) > 1 and w != "--":
            out.append(w)
            if w in value_opts and i + 1 < len(words):
                out.append(words[i + 1])
                i += 1
            i += 1
        elif w == "--":
            i += 1
        elif not have_e and not dropped:
            dropped, i = True, i + 1
        else:
            out.append(w)
            i += 1
    return out


def _drop_messages(words: list[str]) -> list[str]:
    if len(words) > 1 and words[1] == "grep":  # git grep PATTERN
        return words[:1] + _drop_grep_pattern(words[1:], _GREP_VALUE_OPTS["grep"])
    out, i = [], 0
    git = _base(words[0]) == "git"
    while i < len(words):
        w = words[i]
        if w in _MESSAGE_OPTS:
            i += 2
        elif w.startswith("--") and w.split("=", 1)[0] in _MESSAGE_OPTS:
            i += 1
        elif git and re.fullmatch(r"-[a-zA-Z]+m", w):  # git commit -am MSG
            out.append(w[:-1])
            i += 2
        else:
            out.append(w)
            i += 1
    return out


def _analyse(
    text: str, context: str, depth: int, out: list[_Cmd], assigns: list[str]
) -> None:
    if depth > _MAX_DEPTH:
        raise ShellParseError("nested too deep")

    def again(script: str, ctx: str) -> None:
        _analyse(script, ctx.strip(), depth + 1, out, assigns)

    carry: list[str] = []  # data piped from the previous stage
    for seg in _Lexer(text).parse():
        for sub in seg.subs:
            again(sub, context)
        stdin, carry = carry + seg.stdin, []
        words = list(seg.words)
        while words and (words[0] in _KEYWORDS or _ASSIGN_RE.match(words[0])):
            word = words.pop(0)
            if word not in _KEYWORDS:
                assigns.append(word)
        wrapper, words = _unwrap(words, assigns)
        ctx = " ".join([context, *wrapper]).strip()
        prog = _base(words[0]) if words else ""
        shown, output, runs_stdin = list(words), [], False
        if prog in _SHELLS:
            script = _shell_script(words)
            if script is None:
                runs_stdin = True
            else:
                again(script, f"{ctx} {prog}")
                shown = words[: words.index(script)]
        elif prog == "eval":
            again(" ".join(words[1:]), f"{ctx} eval")
            shown = words[:1]
        elif prog == "ssh":
            cut, remote = _ssh_remote(words)
            if remote:
                again(remote, f"{ctx} {_join(words[:cut])}")
            shown, runs_stdin = words[:cut], True
        elif prog == "watch":
            i = 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in ("-n", "--interval") else 1
            again(" ".join(words[i:]), f"{ctx} watch")
            shown = words[:i]
        elif prog == "find":
            for i, w in enumerate(words):
                if w in ("-exec", "-execdir", "-ok", "-okdir"):
                    j = i + 1
                    while j < len(words) and words[j] not in (";", "+"):
                        j += 1
                    again(_join(words[i + 1 : j]), f"{ctx} find")
        elif prog in _ECHO:
            output, shown = [" ".join(words[1:])], words[:1]
        elif prog in _GREP_VALUE_OPTS:
            shown = _drop_grep_pattern(words, _GREP_VALUE_OPTS[prog])
        elif prog in ("git", "gh", "glab"):
            shown = _drop_messages(words)
        extra: list[str] = []
        if runs_stdin:
            for body in stdin:
                again(body, f"{ctx} {prog}")
        elif not words or prog in _DATA_PROGRAMS:
            output = stdin + output
        else:
            extra = stdin  # SQL into psql, a manifest into kubectl apply -f -
        if seg.piped:
            carry = output
        if words or seg.redirs:
            parts = [_join(shown), *extra]
            parts += [f"{op} {_q(dest)}" for op, dest in seg.redirs]
            out.append(_Cmd(shown, " ".join(p for p in parts if p), ctx))


# Shapes the splitter does not model. Splitting may only remove matches on text
# that is provably data; when a command could run code the splitter cannot see,
# the guard matches the whole text, exactly as before B1.
_UNMODELLED_RE = re.compile(
    # ${...} with a command substitution inside it
    r"\$\{[^}]*(?:\$\(|`)"
    # interpreters and indirect executors: they may run any text they are given
    r"|(?:^|[\s;&|(`'\"])(?:\S*/)?(?:python[0-9.]*|node|perl|ruby|awk|gawk|mawk"
    r"|osascript|make|php|lua|deno|bun|npx|source|xargs)(?=[\s;&|)'\"]|$)"
    # ". file" (source)
    r"|(?:^|[;&|(]\s*)\.\s+\S",
    re.I,
)
# A file written and then run on the same line (write-then-execute).
_WRITES_RE = re.compile(r"(?:^|[^<>&0-9])>{1,2}\s*\S|\btee\b|<<", re.I)
_RUNS_FILE_RE = re.compile(
    r"\bchmod\s+[^;&|]*\+?x\b|(?:^|[\s;&|(])\./\S"
    r"|(?:^|[\s;&|(])(?:\S*/)?(?:ba|z|da|k)?sh\s+(?!-)[^\s;&|]+",
    re.I,
)


def _unmodelled(command: str) -> bool:
    if _UNMODELLED_RE.search(command):
        return True
    return bool(_WRITES_RE.search(command) and _RUNS_FILE_RE.search(command))


def _split(command: str) -> tuple[list[_Cmd], list[str], bool]:
    """``(commands, variable assignments, fell back to whole text)``."""
    out: list[_Cmd] = []
    assigns: list[str] = []
    if _unmodelled(command):
        text = " ".join(command.split())
        return [_Cmd(text.split(), text)], [], True
    try:
        _analyse(command, "", 0, out, assigns)
        return out, assigns, False
    except Exception:  # unreadable shell: match the whole text, as before B1
        from workgraph import report  # lazy: the guard's hot path stays light

        report.exception("guard", "_split", handled=report.Handled.HOOK_MUST_NOT_BLOCK)
        text = " ".join(command.split())
        return [_Cmd(text.split(), text)], [], True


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


def _short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


_DIRECT_CLIENTS = frozenset({
    "psql", "mysql", "mongosh", "mongo", "redis-cli", "kafka-console-consumer",
    "kafka-console-producer", "kafka-console-consumer.sh", "kafka-console-producer.sh",
    "kcat", "kafkacat", "curl",
})  # fmt: skip
_DB_WRITE_RE = re.compile(
    r"(?<![\w-])(insert|update|delete|drop|truncate|alter|flushall|flushdb|del|set)(?![\w-])",
    re.I,
)
_HTTP_WRITE_RE = re.compile(
    r"(?i:(-X|--request)\s*=?\s*['\"]?(post|put|patch|delete)\b)"
    r"|\s(-d|--data[\w-]*|-F|--form|-T|--upload-file|--json)(\s|=|$)"
)


def _direct_client(cmd: _Cmd, text: str, hosts: list[str]) -> Decision:
    """``direct_client`` rule: a data client pointed at a production-labelled host."""
    progs = {_base(w) for w in cmd.words} & _DIRECT_CLIENTS
    if not progs or not hosts:
        return Decision()
    host = next(
        (
            h
            for h in hosts
            if re.search(
                rf"(?<![a-z0-9.-]){re.escape(h)}(?![a-z0-9-]|\.[a-z0-9])", text
            )
        ),
        None,
    )
    if host is None:
        return Decision()
    write = None
    if "curl" in progs:
        write = _HTTP_WRITE_RE.search(cmd.text)
    if write is None and progs - {"curl"}:
        write = (
            re.search(r"kafka-console-producer\S*", text)
            or (
                re.search(r"(?<!\S)-P(?!\S)", cmd.text)
                if progs & {"kcat", "kafkacat"}
                else None
            )
            or _DB_WRITE_RE.search(text)
        )
    client = sorted(progs)[0]
    if write is not None:
        return Decision(
            DENY,
            "direct-client",
            f"direct-client: write through {client} to a host labelled production",
            "An agent wrote to a production data store through a command-line client.",
            "Use the read-only MCP server; give the developer the exact write instead.",
            True,
            _short(f"{host} ... {write.group(0)}"),
        )
    return Decision(
        ASK,
        "direct-client",
        f"direct-client: {client} to a host labelled production",
        "An agent opened a command-line client on a production data store.",
        "Prefer the read-only MCP server for production data.",
        True,
        _short(host),
    )


# ---- aws CLI (operation-aware) -------------------------------------------------
# cloud-mutate only sees a verb in the word right after `aws <x>`, so
# `aws --profile P s3 rm ...` slipped past it. This rule finds the real
# service and operation after the global options and fails closed: an
# operation that is not a known read counts as a write.
_AWS_VALUE_OPTS = frozenset({
    "--profile", "--region", "--output", "--endpoint-url", "--query", "--color",
    "--ca-bundle", "--cli-read-timeout", "--cli-connect-timeout", "--cli-binary-format",
})  # fmt: skip
_AWS_READ_PREFIX = (
    "describe-", "list-", "get-", "search-", "lookup-", "filter-", "batch-get-",
    "head-", "estimate-", "validate-", "simulate-", "preview-", "wait",
)  # fmt: skip
_AWS_READ_OPS = frozenset({
    ("s3", "ls"), ("logs", "start-query"), ("logs", "stop-query"), ("logs", "tail"),
    ("dynamodb", "scan"), ("dynamodb", "query"), ("configure", "list"), ("configure", "get"),
    ("cloudwatch", "get-metric-data"), ("sts", "get-caller-identity"),
})  # fmt: skip
# Reads that hand out credentials or secret values: never on prod.
_AWS_SECRET_OPS = frozenset({
    ("secretsmanager", "get-secret-value"), ("secretsmanager", "batch-get-secret-value"),
    ("ssm", "get-parameter"), ("ssm", "get-parameters"), ("ssm", "get-parameters-by-path"),
    ("ssm", "get-parameter-history"), ("kms", "decrypt"), ("kms", "generate-data-key"),
    ("sts", "assume-role"), ("sts", "get-session-token"), ("sts", "get-federation-token"),
    ("ecr", "get-login-password"), ("ecr", "get-authorization-token"),
    ("codeartifact", "get-authorization-token"), ("rds", "generate-db-auth-token"),
    ("eks", "get-token"), ("s3", "presign"), ("iam", "create-access-key"),
})  # fmt: skip


def aws_operation(words: list[str]) -> tuple[str, str] | None:
    """``(service, operation)`` of an ``aws`` command, skipping global options."""
    try:
        i = next(k for k, w in enumerate(words) if _base(w) == "aws") + 1
    except StopIteration:
        return None
    found: list[str] = []
    while i < len(words) and len(found) < 2:
        w = words[i]
        if w.startswith("--"):
            i += 2 if (w in _AWS_VALUE_OPTS and "=" not in w) else 1
            continue
        found.append(w.lower())
        i += 1
    if not found:
        return None
    return (found[0], found[1] if len(found) > 1 else "")


def aws_access(service: str, op: str) -> str:
    """``read``, ``secret`` or ``write`` (unknown operations count as writes)."""
    if (service, op) in _AWS_SECRET_OPS:
        return "secret"
    if (
        (service, op) in _AWS_READ_OPS
        or op in ("", "help")
        or op.startswith(_AWS_READ_PREFIX)
    ):
        return "read"
    return "write"


def _aws_cli(cmd: _Cmd, prod: bool) -> Decision:
    if not cmd.runs_any(frozenset({"aws"})):
        return Decision()
    found = aws_operation(cmd.words)
    if found is None:
        return Decision()
    service, op = found
    access = aws_access(service, op)
    # Prod only: non-prod aws commands keep their earlier handling (cloud-mutate),
    # so this rule changes nothing outside prod.
    if access == "read" or not prod:
        return Decision()
    what = "a write" if access == "write" else "a secret or credential read"
    return Decision(
        DENY,
        "aws-cli",
        f"aws-cli: `aws {service} {op}` is {what} (prod target)",
        f"An agent ran {what} with the aws CLI.",
        "Use describe/list/get calls (or the read-only fmp-aws MCP); give the developer the exact command.",
        True,
        _short(f"aws {service} {op}"),
    )


def _inherited_prod(prod_re: re.Pattern[str]) -> bool:
    """An AWS profile or kube context inherited from the agent's environment."""
    import os

    vals = (os.environ.get(k, "") for k in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"))
    return any(prod_re.search(v.lower()) for v in vals if v)


def classify_shell(command: str, policy: dict[str, Any]) -> Decision:
    cmds, assigns, whole_text = _split(command)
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
        for rule in SHELL_RULES:
            if rule.programs and not whole_text and not cmd.runs_any(rule.programs):
                continue
            found = rule.pattern.search(text)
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
        best.raise_to(_direct_client(cmd, text, hosts))
        best.raise_to(_aws_cli(cmd, prod or _inherited_prod(prod_re)))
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
    for text in pieces:
        decision.raise_to(classify_shell(text, policy))
        if lang not in ("shell", "bash", "sh", "zsh"):
            for m in _STRINGS.finditer(text):
                # an empty "" has group(1) == "" and group(2) None; `or` gave
                # None, the guard crashed and failed open (2026-12-12)
                lit = m.group(1) if m.group(1) is not None else m.group(2)
                decision.raise_to(classify_shell(lit or "", policy))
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
        # A server named for prod (fmp-mongo-prod, fmp-aws-prod-om) is production
        # even when the registry has no risk block; a mutating call whose
        # arguments name a prod target (a prod deploy job, lumina-prod through
        # call_tool) is treated the same way.
        prod_re = _prod_re(policy)
        server = parts[1].lower() if len(parts) >= 3 else ""
        prod_server = bool(server_risk.get("production") or prod_re.search(server))
        prod_args = bool(prod_re.search(json.dumps(args, default=str).lower()))
        ro = prod_read_only(server, parts[-1], prod_server) if len(parts) >= 3 else None
        # Developer exception (2026-12-17): creating or updating a wiki page through Telecontext
        # is not a prod-system write (page text may mention prod); it gets the normal ASK prompt.
        # Delete and every other generic call_tool keep the prod rule.
        if (
            ro is None
            and server == "telecontext"
            and parts[-1].lower() == "call_tool"
            and str((args or {}).get("tool_name", ""))
            in ("confluence_create_page", "confluence_update_page")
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
        append_text(folder / name, line + "\n")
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


if __name__ == "__main__":
    raise SystemExit(main())
