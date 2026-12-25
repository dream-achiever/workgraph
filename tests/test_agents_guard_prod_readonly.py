# SPDX-License-Identifier: Apache-2.0
"""Prod read-only guard: operation-aware aws CLI rule and prod MCP servers/targets."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard
from workgraph.agents.guard_pack import Pack, Suite

# This laptop's suite, as ~/.agents/guard-pack.json names it (docs/guard-pack.md).
_POLICY: dict[str, Any] = {"_pack": Pack((Suite("fmp-"),))}

P = "aws --profile FMP_ONEMIND_PROD --region eu-central-1"

AWS = [
    # writes on prod are refused whatever the option order
    (f"{P} s3 rm s3://bucket/key", "deny"),
    (f"{P} s3 cp ./x s3://bucket/key", "deny"),
    (f"{P} ssm send-command --document-name AWS-RunShellScript", "deny"),
    (f"{P} ecs update-service --cluster c --service s --desired-count 0", "deny"),
    (f"{P} lambda invoke --function-name f out.json", "deny"),
    (f"{P} dynamodb batch-write-item --request-items file://x", "deny"),
    (f"{P} sqs purge-queue --queue-url q", "deny"),
    (f"{P} athena start-query-execution --query-string x", "deny"),
    (f"{P} brand-new-service do-something", "deny"),  # unknown counts as a write
    ("aws --profile=FMP_ONEAPP_PROD s3 rm s3://b/k", "deny"),
    ("AWS_PROFILE=FMP_ONEMIND_PROD aws ecs update-service --service s", "deny"),
    # secret reads on prod are refused
    (f"{P} secretsmanager get-secret-value --secret-id x", "deny"),
    (f"{P} ssm get-parameter --name x --with-decryption", "deny"),
    (f"{P} ecr get-login-password", "deny"),
    # reads pass
    (f"{P} ecs describe-services --cluster c --services s", "allow"),
    (f"{P} logs start-query --log-group-name g --query-string q", "allow"),
    (f"{P} logs get-query-results --query-id q", "allow"),
    (f"{P} s3 ls s3://bucket/", "allow"),
    (f"{P} sts get-caller-identity", "allow"),
    (f"{P} secretsmanager describe-secret --secret-id x", "allow"),
    (f"{P} lambda get-function-concurrency --function-name f", "allow"),
    (f"{P} glue get-tables --database-name d", "allow"),
    (f"{P} apigateway get-rest-apis", "allow"),
    # non-prod keeps its earlier handling: this rule is prod-only
    ("aws --profile FMP_ONEMIND_PREPROD s3 rm s3://b/k", "allow"),
    ("aws s3 ls", "allow"),
    # data, not a command
    (f"echo '{P} s3 rm s3://b/k'", "allow"),
    ("grep -rn 'aws s3 rm' docs/", "allow"),
]


@pytest.mark.parametrize(("command", "expected"), AWS)
def test_aws_cli(command: str, expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    assert guard.classify_shell(command, {}).severity == expected


# get-/list-/describe- operations that return a credential count as secret reads.
CREDENTIAL_READS = [
    ("lambda", "get-function"),
    ("cognito-idp", "admin-initiate-auth"),
    ("lambda", "get-function-configuration"),
    ("lambda", "list-functions"),
    ("lambda", "list-versions-by-function"),
    ("cognito-idp", "describe-user-pool-client"),
    ("apigateway", "get-api-key"),
    ("apigateway", "get-api-keys"),
    ("redshift", "get-cluster-credentials"),
    ("redshift", "get-cluster-credentials-with-iam"),
    ("redshift-serverless", "get-credentials"),
    ("sso", "get-role-credentials"),
    ("cognito-identity", "get-credentials-for-identity"),
    ("glue", "get-connection"),
    ("glue", "get-connections"),
]


@pytest.mark.parametrize(("service", "op"), CREDENTIAL_READS)
def test_aws_credential_reads(
    service: str, op: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    assert guard.aws_access(service, op) == "secret"
    d = guard.classify_shell(f"{P} {service} {op}", {})
    assert (d.severity, d.rule) == ("deny", "aws-cli")
    # non-prod keeps its earlier handling
    nonprod = f"aws --profile FMP_ONEMIND_PREPROD {service} {op}"
    assert guard.classify_shell(nonprod, {}).severity == "allow"


def test_aws_inherited_prod_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_PROFILE", "FMP_ONEMIND_PROD")
    d = guard.classify_shell("aws s3 rm s3://b/k", {})
    assert (d.severity, d.rule) == ("deny", "aws-cli")
    assert guard.classify_shell("aws ecs list-clusters", {}).severity == "allow"


def test_aws_operation_parsing() -> None:
    words = [
        "aws",
        "--profile",
        "x",
        "--no-cli-pager",
        "--output=json",
        "s3api",
        "put-object",
    ]
    assert guard.aws_operation(words) == ("s3api", "put-object")
    assert guard.aws_access("s3api", "put-object") == "write"
    assert guard.aws_access("ec2", "describe-instances") == "read"
    assert guard.aws_access("kms", "decrypt") == "secret"


def _mcp(name: str, args: dict[str, Any] | None = None) -> guard.Decision:
    return guard.classify({"tool_name": name, "tool_input": args or {}}, _POLICY)[0]


MCP = [
    # a mutating tool on a server named for prod is refused without a registry block
    ("mcp__fmp-redis-prod__set", {"key": "k"}, "deny"),
    ("mcp__fmp-mongo-prod-rta__delete-many", {}, "deny"),
    ("mcp__fmp-redis-preprod__set", {"key": "k"}, "ask"),  # preprod is not prod
    # a mutating tool aimed at a prod target is refused
    (
        "mcp__gitlab__save_pipeline_job",
        {"job_name": "deployment-campaign-dps-prod"},
        "deny",
    ),
    (
        "mcp__Telecontext__call_tool",
        {"tool_name": "lumina-prod_update_dashboard"},
        "deny",
    ),
    (
        "mcp__gitlab__save_pipeline_job",
        {"job_name": "deployment-campaign-dps-qa"},
        "ask",
    ),
    # Developer exception (2026-12-17): wiki page create/update through Telecontext
    # is not a prod-system write, even when the page text mentions prod; it gets the
    # normal ASK prompt.
    (
        "mcp__Telecontext__call_tool",
        {
            "tool_name": "confluence_create_page",
            "title": "t",
            "content": "<p>om-fmp-meta-prod</p>",
        },
        "ask",
    ),
    (
        "mcp__Telecontext__call_tool",
        {
            "tool_name": "confluence_update_page",
            "page_id": "1",
            "content": "<p>prod tag</p>",
        },
        "ask",
    ),
    # Developer exception (2026-12-24): Jira issue create gets ASK even when the
    # issue text mentions prod.
    (
        "mcp__Telecontext__call_tool",
        {
            "tool_name": "jira_create_issue",
            "project_key": "OMUS",
            "summary": "campaign-dps prod 5xx",
        },
        "ask",
    ),
    # delete and every other tool keep the prod rule
    (
        "mcp__Telecontext__call_tool",
        {"tool_name": "jira_delete_issue", "issue_key": "OMUS-1", "note": "prod"},
        "deny",
    ),
    (
        "mcp__Telecontext__call_tool",
        {"tool_name": "confluence_delete_page", "page_id": "1", "note": "prod"},
        "deny",
    ),
    (
        "mcp__Telecontext__call_tool",
        {"tool_name": "jira_update_issue", "fields": "prod"},
        "deny",
    ),
    # reads stay allowed
    ("mcp__fmp-mongo-prod__find", {"filter": {"a": 1}}, "allow"),
    (
        "mcp__Telecontext__call_readonly_tool",
        {"tool_name": "lumina-prod_query"},
        "allow",
    ),
    ("mcp__gitlab__get_job", {"job_name": "deployment-campaign-dps-prod"}, "allow"),
    # Airflow: diagnose_dag_run only reads ("run" is a noun); writes stay refused
    (
        "mcp__fmp-airflow-prod-shared__diagnose_dag_run",
        {"dag_id": "d", "dag_run_id": "r"},
        "allow",
    ),
    (
        "mcp__fmp-airflow-prod-shared__get_dag_run",
        {"dag_id": "d", "dag_run_id": "r"},
        "allow",
    ),
    ("mcp__fmp-airflow-prod-shared__list_dag_runs", {"dag_id": "d"}, "allow"),
    ("mcp__fmp-airflow-prod-shared__trigger_dag", {"dag_id": "d"}, "deny"),
    ("mcp__fmp-airflow-prod-om__delete_dag_run", {"dag_id": "d"}, "deny"),
    (
        "mcp__fmp-airflow-prod-om__run_dag_run",
        {"dag_id": "d"},
        "deny",
    ),  # only the exact name is exempt
]


def test_read_tools_exact_names_only() -> None:
    assert guard.classify_mcp("mcp__fmp-airflow-prod-om__diagnose_dag_run") is None
    assert guard.classify_mcp("mcp__fmp-airflow-prod-om__diagnose_and_run") is not None


@pytest.mark.parametrize(("name", "args", "expected"), MCP)
def test_prod_mcp(name: str, args: dict[str, Any], expected: str) -> None:
    d = _mcp(name, args)
    assert d.severity == expected, d.why
    if expected == "deny":
        assert d.rule == "mcp-prod-mutation" and d.strict


# Prod MCP servers are read-only by allow-list: every tool that is not a known read
# tool is refused, whatever its name starts with (2026-12-11).
PROD_READONLY = [
    # writes that a verb list missed before
    ("mcp__fmp-zenduty-prod__resolve_incident", "deny"),
    ("mcp__fmp-zenduty-prod__acknowledge_incident", "deny"),
    ("mcp__fmp-redis-prod__hset", "deny"),
    ("mcp__fmp-redis-prod-prewarm__expire", "deny"),
    ("mcp__fmp-redis-prod__lpush", "deny"),
    ("mcp__fmp-mongo-prod__insert-many", "deny"),
    ("mcp__fmp-airflow-prod-om__pause_dag", "deny"),
    ("mcp__fmp-airflow-prod-om__clear_task_instances", "deny"),
    ("mcp__fmp-airflow-prod-shared__get_variable", "deny"),  # secrets, not on the list
    ("mcp__fmp-kafka-prod-outbound__produce-message", "deny"),
    ("mcp__fmp-kafka-prod-outbound__consume-messages", "deny"),
    ("mcp__fmp-opensearch-prod-om__GenericOpenSearchApiTool", "deny"),
    ("mcp__fmp-cloudwatch-prod-om__cancel_logs_insight_query", "deny"),
    ("mcp__fmp-grafana-om__update_dashboard", "deny"),  # Grafana shows prod
    ("mcp__fmp-grafana-oa__grafana_api_request", "deny"),
    ("mcp__fmp-dynatrace-prod__send_slack_message", "deny"),
    ("mcp__some-new-prod__frobnicate", "deny"),  # unknown prod server: read verbs only
    ("mcp__some-new-prod__resolve_ticket", "deny"),
    # reads pass, including query tools named "execute_*"
    ("mcp__fmp-zenduty-prod__get_incident", "allow"),
    ("mcp__fmp-cloudwatch-prod-om__execute_log_insights_query", "allow"),
    ("mcp__fmp-cloudwatch-prod-oa__execute_promql_query", "allow"),
    ("mcp__fmp-dynatrace-prod__execute-dql", "allow"),
    ("mcp__fmp-opensearch-prod-oa__SearchIndexTool", "allow"),
    ("mcp__fmp-redis-prod__scan_keys", "allow"),
    ("mcp__fmp-mongo-prod-pl__aggregate", "allow"),
    ("mcp__fmp-kafka-prod-outbound__list-topics", "allow"),
    ("mcp__fmp-mysql-prod__mysql_query", "allow"),
    ("mcp__fmp-aws-prod-om__call_aws", "allow"),
    ("mcp__fmp-airflow-prod-om__get_task_logs", "allow"),
    ("mcp__fmp-grafana-om__alerting_manage_routing", "allow"),  # get_* operations only
    ("mcp__fmp-grafana-om__query_prometheus", "allow"),
    ("mcp__some-new-prod__list_things", "allow"),
    # non-prod keeps its earlier handling
    ("mcp__fmp-redis-preprod__set", "ask"),
    ("mcp__fmp-redis-qa__hset", "allow"),
    ("mcp__fmp-cloudwatch-nonprod__execute_log_insights_query", "ask"),
]


@pytest.mark.parametrize(("name", "expected"), PROD_READONLY)
def test_prod_mcp_read_only_allow_list(name: str, expected: str) -> None:
    d = _mcp(name)
    assert d.severity == expected, (name, d.reason)
    if expected == "deny":
        assert d.rule == "mcp-prod-mutation" and d.strict


def test_classify_mcp_unchanged_for_probe() -> None:
    # the allow-list lives in classify(); classify_mcp (used by the probe) is as before
    cw = "mcp__fmp-cloudwatch-prod-om__execute_log_insights_query"
    assert guard.classify_mcp(cw) is not None
    assert guard.classify_mcp("mcp__fmp-zenduty-prod__resolve_incident") is None
