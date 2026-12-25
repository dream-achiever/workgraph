# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (regex rule tables read better unwrapped)
"""The guard's rules and policy: decisions, shell rules, protected paths,
production hosts and their read-only tools, cloud CLI and direct database
client checks.

Split out of :mod:`workgraph.agents.guard` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.guard_reads import aws_read, db_read_only, http_read, kafka_read
from workgraph.agents.guard_shell import (
    _base,
    _Cmd,
)

ALLOW, ASK, DENY = "allow", "ask", "deny"


_RANK = {ALLOW: 0, ASK: 1, DENY: 2}


PROD_RE = re.compile(r"(?<![a-z0-9])(prod|production|prd)(?![a-z0-9])")


PROTECTED_PATHS = (
    # schedule/remedies: background jobs and repairs run later without a person
    r"\.agents/(guard|hooks|chains|schedule|remedies)\.json|"
    r"\.claude/settings(\.local)?\.json|"
    r"\.cursor/hooks\.json|\.gemini/settings\.json|\.mcp/servers\.json|"
    r"\.agents/lessons/ledger\.json|\.agents/AGENTS\.md"
)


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
    # Not inside a longer name: ``fmp-mysql-prod``, ``mysql.connector`` and
    # ``pymysql`` name a store or a module, they do not run a client.
    _r("db-client", ALLOW, r"(?<![\w.-])(psql|mysql|mongosh?|redis-cli|sqlcmd)(?![\w.])",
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


_READ_FIRST = {
    "get", "list", "search", "read", "query", "find", "fetch", "describe", "show",
    "resolve", "retrieve", "explore", "view", "check", "count", "info", "open",
    "download",
}  # fmt: skip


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
        from workgraph.agents.context import HubPaths
        from workgraph.agents.credentials import load_connections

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
    if (
        write is None
        and not (cmd.unresolved or cmd.dynamic_program)
        and (
            (progs == {"curl"} and http_read(cmd.text))
            or db_read_only(cmd.words, cmd.text)
            or kafka_read(cmd.words)
        )
    ):
        return Decision()  # proven read (guard_reads): prod reads are never stopped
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
    # A presigned code download URL; tokens for a user pool sign-in.
    ("lambda", "get-function"), ("cognito-idp", "admin-initiate-auth"),
    # get-/list-/describe- reads that return a credential: function environment
    # variables, app client secrets, API key values, temporary database or role
    # credentials, connection passwords. Other reads under _AWS_READ_PREFIX stay reads.
    ("lambda", "get-function-configuration"), ("lambda", "list-functions"),
    ("lambda", "list-versions-by-function"), ("cognito-idp", "describe-user-pool-client"),
    ("apigateway", "get-api-key"), ("apigateway", "get-api-keys"),
    ("redshift", "get-cluster-credentials"), ("redshift", "get-cluster-credentials-with-iam"),
    ("redshift-serverless", "get-credentials"), ("sso", "get-role-credentials"),
    ("cognito-identity", "get-credentials-for-identity"), ("glue", "get-connection"),
    ("glue", "get-connections"),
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


def aws_access(service: str, op: str, words: list[str] | None = None) -> str:
    """``read``, ``secret`` or ``write`` (unknown operations count as writes).

    With the command's ``words``, an operation that reads only for some
    arguments (an ``s3 cp`` download, a read-only Athena query) is a read."""
    if (service, op) in _AWS_SECRET_OPS:
        return "secret"
    if (
        (service, op) in _AWS_READ_OPS
        or op in ("", "help")
        or op.startswith(_AWS_READ_PREFIX)
        or (words is not None and aws_read(service, op, words))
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
    access = aws_access(service, op, cmd.words)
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
