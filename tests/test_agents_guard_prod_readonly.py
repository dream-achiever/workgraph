# SPDX-License-Identifier: Apache-2.0
"""Prod read-only guard: operation-aware aws CLI rule and prod MCP servers/targets."""

from __future__ import annotations

from typing import Any

import pytest

from workgraph.agents import guard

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
    # non-prod keeps its earlier handling: this rule is prod-only
    ("aws --profile FMP_ONEMIND_PREPROD s3 rm s3://b/k", "allow"),
    ("aws s3 ls", "allow"),
    # data, not a command
    (f"echo '{P} s3 rm s3://b/k'", "allow"),
    (f"grep -rn 'aws s3 rm' docs/", "allow"),
]


@pytest.mark.parametrize(("command", "expected"), AWS)
def test_aws_cli(command: str, expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    assert guard.classify_shell(command, {}).severity == expected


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
    return guard.classify({"tool_name": name, "tool_input": args or {}}, {})[0]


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
