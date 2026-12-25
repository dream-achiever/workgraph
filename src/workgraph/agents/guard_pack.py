# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (tool tables read better unwrapped)
"""The developer's guard rule pack: MCP server suites behind a read-only proxy.

A *suite* is a family of MCP servers that share a name prefix, one per data
store (``<prefix><store>-<env>``, for example ``acme-mongo-prod``), started by
one launcher that proxies them read-only. On a suite server that is prod (or a
store that always shows prod, such as Grafana) only the store's exact read
tools pass; every other tool is refused. Servers outside every suite keep the
general rule (prod: the tool name must start with a read verb).

Which prefixes form a suite is the developer's own fact, so it lives outside
the repo in ``~/.agents/guard-pack.json`` (format: docs/guard-pack.md, example
``docs/examples/guard-pack.example.json``). The guard reads it on every call.

- No file: no suite (a fresh install).
- A file that cannot be read or does not match the format: the guard fails
  closed (:func:`prod_read_only`): every refusal a suite would give stays, and
  the general read-verb rule is applied on top.

``agents sync`` writes the file once when it is missing and the MCP registry
shows a suite (:func:`sync_guard_pack`); it never overwrites one.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from workgraph.agents.context import SyncContext

PACK_NAME = "guard-pack.json"
VERSION = 1

# Read tools of common MCP servers, by store (the word after the suite prefix).
# A pack that names no ``read_tools`` uses these. Lower case.
KNOWN_READ_TOOLS: dict[str, frozenset[str]] = {
    store: frozenset(t.lower() for t in tools.split())
    for store, tools in {
        "mongo": "find aggregate count list-databases list-collections collection-schema "
        "collection-indexes collection-storage-size db-stats explain",
        "redis": "get hget hexists type llen lrange zrange xrange json_get scan_keys dbsize info",
        "kafka": "list-topics search-topics-by-name get-topic-config list-consumer-groups "
        "describe-consumer-group get-consumer-group-lag get-partition-offsets",
        "mysql": "mysql_query",  # SQL checked by the suite's proxy and query guard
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
        "aws": "call_aws suggest_aws_commands",  # commands checked by the suite's proxy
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

# Stores whose servers show prod data whatever their name says (dashboards).
DEFAULT_ALWAYS_PROD: frozenset[str] = frozenset({"grafana"})

# Any other prod server: only tools whose name starts with a read verb pass.
# "resolve", "open" and "download" are left out (resolve_incident changes data).
READ_FIRST = frozenset({
    "get", "list", "search", "read", "query", "find", "fetch", "describe", "show",
    "resolve", "retrieve", "explore", "view", "check", "count", "info", "open",
    "download",
})  # fmt: skip
PROD_READ_FIRST = READ_FIRST - {"resolve", "open", "download"}

_PREFIX_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")
_STORE_RE = re.compile(r"([a-z0-9]+)-")


@dataclass(frozen=True)
class Suite:
    prefix: str
    read_tools: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: KNOWN_READ_TOOLS
    )
    always_prod: frozenset[str] = DEFAULT_ALWAYS_PROD

    def store(self, server: str) -> str:
        """The store word of ``server`` (lower case) when it is in this suite, else ""."""
        if not server.startswith(self.prefix):
            return ""
        m = _STORE_RE.match(server, len(self.prefix))
        return m.group(1) if m and m.group(1) in self.read_tools else ""


@dataclass(frozen=True)
class Pack:
    suites: tuple[Suite, ...] = ()
    broken: str = ""  # why the file could not be used; set -> fail closed

    def match(self, server: str) -> tuple[Suite, str] | None:
        for suite in self.suites:
            store = suite.store(server)
            if store:
                return suite, store
        return None


def pack_path(home: Path) -> Path:
    return home / ".agents" / PACK_NAME


def _tools(raw: Any, where: str) -> dict[str, frozenset[str]]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"{where}: read_tools must be a non-empty object")
    out: dict[str, frozenset[str]] = {}
    for store, tools in raw.items():
        if not isinstance(store, str) or not re.fullmatch(r"[a-z0-9]+", store):
            raise ValueError(
                f"{where}: store {store!r} must be lower-case letters/digits"
            )
        if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
            raise ValueError(f"{where}: read_tools[{store!r}] must be a list of names")
        out[store] = frozenset(t.lower() for t in tools)
    return out


def parse_pack(data: Any) -> Pack:
    """A :class:`Pack` from the file's JSON; ValueError when it breaks the format."""
    if not isinstance(data, dict):
        raise ValueError("the file must hold a JSON object")
    if data.get("version") != VERSION:
        raise ValueError(f"version must be {VERSION}")
    raw = data.get("suites", [])
    if not isinstance(raw, list):
        raise ValueError("suites must be a list")
    suites: list[Suite] = []
    for i, item in enumerate(raw):
        where = f"suites[{i}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object")
        prefix = item.get("prefix")
        if not isinstance(prefix, str) or not _PREFIX_RE.fullmatch(prefix):
            raise ValueError(f"{where}: prefix must be a lower-case server name start")
        read_tools: Mapping[str, frozenset[str]] = (
            _tools(item["read_tools"], where)
            if "read_tools" in item
            else KNOWN_READ_TOOLS
        )
        prod = item.get("always_prod", sorted(DEFAULT_ALWAYS_PROD))
        if not isinstance(prod, list) or not all(isinstance(s, str) for s in prod):
            raise ValueError(f"{where}: always_prod must be a list of store names")
        suites.append(Suite(prefix, read_tools, frozenset(s.lower() for s in prod)))
    return Pack(tuple(suites))


def load_pack(home: Path) -> Pack:
    """The developer's pack; ``Pack()`` when there is none, ``broken`` when unusable."""
    path = pack_path(home)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Pack()
    except (OSError, UnicodeDecodeError) as exc:
        return _broken(path, f"cannot read: {exc.__class__.__name__}")
    try:
        return parse_pack(json.loads(text))
    except ValueError as exc:  # JSONDecodeError is a ValueError
        return _broken(path, str(exc)[:160])


def _broken(path: Path, why: str) -> Pack:
    from workgraph import report  # lazy: the guard's hot path stays light

    report.swallow(
        "guard", f"read {path.name}: {why}", handled=report.Handled.FAIL_CLOSED
    )
    return Pack(broken=f"~/.agents/{path.name} is unusable ({why})")


def _any_known_store(server: str) -> str:
    """A known store word after a prefix (``<x>-<store>-...``): the fail-closed check."""
    words = server.split("-")
    return next((w for w in words[1:-1] if w in KNOWN_READ_TOOLS), "")


def _read_verb(tool: str) -> bool:
    return re.split(r"[_\-.]+", tool.lower())[0] in PROD_READ_FIRST


def prod_read_only(
    server: str, tool: str, prod_server: bool, pack: Pack | None = None
) -> tuple[bool, str] | None:
    """``(is_read, why)`` when ``server`` is a prod (or prod-showing) MCP server, else None."""
    pack = pack or Pack()
    if pack.broken:
        return _fail_closed(server, tool, prod_server, pack.broken)
    found = pack.match(server)
    if found and (prod_server or found[1] in found[0].always_prod):
        suite, store = found
        if tool.lower() in suite.read_tools[store]:
            return True, ""
        return (
            False,
            f"{tool!r} is not a read tool of prod {store} (read-only allow-list)",
        )
    if not prod_server:
        return None
    if _read_verb(tool):
        return True, ""
    return (
        False,
        f"{tool!r} does not start with a read verb (prod servers are read-only)",
    )


def _fail_closed(
    server: str, tool: str, prod_server: bool, why: str
) -> tuple[bool, str] | None:
    """Unknown suites: keep each refusal a suite could give, add the read-verb rule.

    Only refusals come from here; a call that is not refused falls through to
    the general MCP rules, so nothing passes that did not pass before."""
    store = _any_known_store(server)
    by_store = bool(store) and (prod_server or store in DEFAULT_ALWAYS_PROD)
    if not by_store and not prod_server:
        return None
    if by_store and tool.lower() not in KNOWN_READ_TOOLS[store]:
        return False, f"{tool!r} is not a read tool of prod {store}; {why}"
    if prod_server and not _read_verb(tool):
        return False, f"{tool!r} does not start with a read verb; {why}"
    return None  # never a pass: the general MCP rules still judge the call


def suite_prefixes(registry: Mapping[str, Any]) -> list[str]:
    """Suite prefixes the MCP registry shows (``servers.json`` ``servers``).

    A suite server is started by a shared launcher whose first argument is the
    rest of its name (``acme-mongo-prod`` runs ``<launcher> mongo-prod``) and
    that rest starts with a known store. A prefix needs two such servers.
    """
    seen: dict[str, set[str]] = {}
    for name, entry in registry.items():
        args = entry.get("args") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not isinstance(args, list) or not args:
            continue
        low, alias = name.lower(), str(args[0]).lower()
        if "-" not in alias or not low.endswith(alias) or low == alias:
            continue
        prefix = low[: -len(alias)]
        if _PREFIX_RE.fullmatch(prefix) and alias.split("-")[0] in KNOWN_READ_TOOLS:
            seen.setdefault(prefix, set()).add(low)
    return sorted(p for p, names in seen.items() if len(names) >= 2)


def pack_text(prefixes: list[str]) -> str:
    """A pack file for ``prefixes`` with today's read tools written out in full."""
    tools = {s: sorted(t) for s, t in sorted(KNOWN_READ_TOOLS.items())}
    body = {
        "_comment": "workgraph guard rule pack (docs/guard-pack.md). Agents may not edit it.",
        "version": VERSION,
        "suites": [
            {
                "prefix": p,
                "always_prod": sorted(DEFAULT_ALWAYS_PROD),
                "read_tools": tools,
            }
            for p in prefixes
        ],
    }
    return json.dumps(body, indent=2) + "\n"


def sync_guard_pack(ctx: SyncContext, servers: Mapping[str, Any]) -> None:
    """Write the pack once, when it is missing and the registry shows a suite.

    ``servers``: the registry's ``servers`` block, as the sync loaded it.
    """
    path = pack_path(ctx.paths.home)
    if path.exists():
        ctx.log(f"{'guard pack':10} kept ~/.agents/{PACK_NAME}")
        return
    prefixes = suite_prefixes(servers)
    if not prefixes:
        ctx.log(f"{'guard pack':10} none (no proxied server suite in the registry)")
        return
    if ctx.write_text(path, pack_text(prefixes)):
        ctx.change(f"guard pack: ~/.agents/{PACK_NAME} for {', '.join(prefixes)}")
    ctx.log(f"{'guard pack':10} wrote ~/.agents/{PACK_NAME} ({', '.join(prefixes)})")
