# SPDX-License-Identifier: Apache-2.0
"""ADR-0090: workgraph uses nothing that costs money.

Hosted CI (GitHub Actions, including Dependabot jobs that run on Actions
runners) is billed per minute on private repos and on any plan change, so the
repo carries no workflow or Dependabot config. Checks run locally with
``scripts/check.sh``.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAID_CONFIG = (
    ".github/workflows",
    ".github/dependabot.yml",
    ".github/dependabot.yaml",
    ".gitlab-ci.yml",
    ".circleci",
    ".travis.yml",
    "azure-pipelines.yml",
    "bitbucket-pipelines.yml",
)


def test_repo_has_no_hosted_ci_or_bot_config() -> None:
    found = []
    for rel in PAID_CONFIG:
        p = ROOT / rel
        if p.is_file() or (p.is_dir() and any(p.iterdir())):
            found.append(rel)
    assert not found, f"paid hosted CI/bot config is not allowed (ADR-0090): {found}"


def test_local_check_script_runs_every_gate() -> None:
    script = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    for gate in (
        "uv run ruff check",
        "uv run black --check",
        "uv run mypy",
        "uv run pytest",
        "uv run mkdocs build --strict",
        "check_persisted_path_resolve.py",
        "check_external_binary_deps.py",
    ):
        assert gate in script, gate
