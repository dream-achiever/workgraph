# SPDX-License-Identifier: Apache-2.0
"""Pinned-ref drift: tag series, proofs, rollback, recovery, apply (ADR-0069)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from workgraph.__main__ import main
from workgraph.checkouts import CheckoutStore, pin_worktree
from workgraph.db import Database, Migrator
from workgraph.drift import (
    apply_proven,
    check_checkout,
    compare,
    newer_in_series,
    parse_tag,
    record_drift,
    review_lines,
)


def _git(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _commit_tag(repo: Path, tag: str, *, annotated: bool = False) -> str:
    (repo / "VERSION").write_text(tag)
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", tag, cwd=repo)
    if annotated:
        _git("tag", "-a", tag, "-m", tag, cwd=repo)
    else:
        _git("tag", tag, cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A working 'upstream' repo; clones use it as origin."""
    path = tmp_path / "upstream"
    path.mkdir()
    _git("init", "-q", "-b", "main", cwd=path)
    _git("config", "user.email", "t@example.com", cwd=path)
    _git("config", "user.name", "t", cwd=path)
    _commit_tag(path, "release-svc-1.0.0")
    return path


@pytest.fixture
def repo(tmp_path: Path, origin: Path) -> Path:
    path = tmp_path / "svc"
    _git("clone", "-q", str(origin), str(path), cwd=tmp_path)
    return path


@pytest.fixture
def store(tmp_path: Path) -> Iterator[CheckoutStore]:
    db = Database(tmp_path / "data" / "workgraph.sqlite3")
    Migrator(db).migrate()
    yield CheckoutStore(db)
    db.close()


# ---- series ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("tag", "kind", "prefix"),
    [
        ("1.2.3", "semver", ""),
        ("v1.4", "semver", "v"),
        ("release-svc-22.0.10", "semver", "release-svc-"),
        ("app2-1.0.0", "semver", "app2-"),
        ("deploy-2026.11.16", "date", "deploy-"),
        ("deploy-2026.11.16-2", "date", "deploy-"),
        ("2026-01-05", "date", ""),
    ],
)
def test_parse_tag_series(tag: str, kind: str, prefix: str) -> None:
    parsed = parse_tag(tag)
    assert parsed is not None
    assert (parsed.series.kind, parsed.series.prefix) == (kind, prefix)


def test_parse_tag_rejects_non_series() -> None:
    assert parse_tag("main") is None
    assert parse_tag("feature/x") is None


def test_newer_only_within_the_same_series() -> None:
    tags = [
        "release-svc-1.9.0",
        "release-svc-1.10.0",
        "release-svc-2.0.0-rc.1",
        "release-svc-2.0.0",
        "release-other-9.0.0",
        "svc-3.0.0",
        "release-svc-1.8.0",
    ]
    assert newer_in_series("release-svc-1.9.0", tags) == [
        "release-svc-1.10.0",
        "release-svc-2.0.0-rc.1",
        "release-svc-2.0.0",
    ]


def test_date_series_order_and_same_day_counter() -> None:
    tags = ["d-2026.11.16", "d-2026.11.16-2", "d-2026.11.17", "d-2026.10.30"]
    assert newer_in_series("d-2026.11.16", tags) == ["d-2026.11.16-2", "d-2026.11.17"]
    assert compare("d-2026.10.30", "d-2026.11.16") == -1
    assert compare("d-2026.11.16", "x-2026.11.16") is None


# ---- check, proofs, rollback, recovery ----------------------------------------------
def _pin(store: CheckoutStore, repo: Path, ref: str) -> object:
    checkout, _ = pin_worktree(store, repo, "prod", ref, evidence="pipeline 42 log")
    return checkout


def test_check_newer_fetches_and_lists_candidates(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout = _pin(store, repo, "release-svc-1.0.0")
    _commit_tag(origin, "release-svc-1.1.0")
    _commit_tag(origin, "release-svc-1.2.0", annotated=True)
    _commit_tag(origin, "other-5.0.0")
    result = check_checkout(checkout)  # type: ignore[arg-type]
    assert result["fetch_error"] is None
    assert [c["tag"] for c in result["candidates"]] == [
        "release-svc-1.1.0",
        "release-svc-1.2.0",
    ]
    # annotated tags are peeled to the commit
    assert result["candidates"][1]["sha"] == _git("rev-parse", "HEAD~1", cwd=origin)
    assert result["evidence"] == "pipeline 42 log"
    assert result["proofs"] == [] and result["rollback"] is None


def test_branch_pin_is_skipped(repo: Path, store: CheckoutStore) -> None:
    checkout = _pin(store, repo, "main")
    result = check_checkout(checkout, fetch=False)  # type: ignore[arg-type]
    assert result["skipped"] and result["candidates"] == []


def _proof_runner(rows: list[dict[str, object]]) -> object:
    calls: list[list[str]] = []

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0, json.dumps(rows), "")

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_proof_cross_checked_with_ls_remote(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout = _pin(store, repo, "release-svc-1.0.0")
    good = _commit_tag(origin, "release-svc-1.1.0")
    _commit_tag(origin, "release-svc-1.2.0")
    runner = _proof_runner(
        [
            {"tag": "release-svc-1.1.0", "commit": good[:12], "proven": True,
             "evidence": "deploy job 7"},
            {"tag": "release-svc-1.2.0", "commit": "deadbeef", "proven": True,
             "evidence": "forged"},
        ]
    )  # fmt: skip
    result = check_checkout(
        checkout,  # type: ignore[arg-type]
        proof_argv=["prove", "{repo}", "{ref}"],
        runner=runner,  # type: ignore[arg-type]
    )
    by_tag = {p["tag"]: p for p in result["proofs"]}
    assert by_tag["release-svc-1.1.0"]["proven"] is True
    assert by_tag["release-svc-1.1.0"]["commit"] == good
    assert by_tag["release-svc-1.2.0"]["proven"] is False
    assert "differs from origin" in by_tag["release-svc-1.2.0"]["reason"]
    assert runner.calls == [["prove", str(repo.resolve()), "release-svc-1.0.0"]]  # type: ignore[attr-defined]


def test_per_tag_proof_command_runs_once_per_candidate(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout = _pin(store, repo, "release-svc-1.0.0")
    _commit_tag(origin, "release-svc-1.1.0")
    _commit_tag(origin, "release-svc-1.2.0")
    runner = _proof_runner([])
    check_checkout(checkout, proof_argv=["p", "{tag}"], runner=runner)  # type: ignore[arg-type]
    assert runner.calls == [["p", "release-svc-1.1.0"], ["p", "release-svc-1.2.0"]]  # type: ignore[attr-defined]


def test_rollback_when_proven_tag_is_older(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    old = _git("rev-parse", "HEAD", cwd=origin)
    _commit_tag(origin, "release-svc-1.1.0")
    _git("fetch", "-q", "--tags", cwd=repo)
    checkout = _pin(store, repo, "release-svc-1.1.0")
    runner = _proof_runner(
        [{"tag": "release-svc-1.0.0", "commit": old, "proven": True, "evidence": "e"}]
    )
    result = check_checkout(checkout, proof_argv=["p"], runner=runner)  # type: ignore[arg-type]
    assert result["rollback"]["tag"] == "release-svc-1.0.0"


def test_recovery_candidates_after_incident(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout = _pin(store, repo, "release-svc-1.0.0")
    for v in ("1.1.0", "1.2.0", "1.3.0"):
        _commit_tag(origin, f"release-svc-{v}")
    result = check_checkout(checkout, incident="release-svc-1.1.0")  # type: ignore[arg-type]
    assert result["recovery"] == ["release-svc-1.2.0", "release-svc-1.3.0"]


def test_unproven_claim_stays_candidate(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout = _pin(store, repo, "release-svc-1.0.0")
    _commit_tag(origin, "release-svc-1.1.0")
    runner = _proof_runner([{"tag": "release-svc-1.1.0", "proven": False}])
    result = check_checkout(checkout, proof_argv=["p"], runner=runner)  # type: ignore[arg-type]
    assert result["proofs"][0]["proven"] is False
    assert apply_proven(store, checkout, result)["action"] == "none"  # type: ignore[arg-type]


# ---- apply -------------------------------------------------------------------------
def _proven_result(
    origin: Path, repo: Path, store: CheckoutStore
) -> tuple[object, dict[str, object]]:
    checkout = _pin(store, repo, "release-svc-1.0.0")
    sha = _commit_tag(origin, "release-svc-1.1.0")
    runner = _proof_runner(
        [
            {
                "tag": "release-svc-1.1.0",
                "commit": sha,
                "proven": True,
                "evidence": "job 9",
            }
        ]
    )
    result = check_checkout(checkout, proof_argv=["p"], runner=runner)  # type: ignore[arg-type]
    return checkout, result


def test_apply_moves_clean_detached_pin(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout, result = _proven_result(origin, repo, store)
    outcome = apply_proven(store, checkout, result)  # type: ignore[arg-type]
    assert outcome["action"] == "moved" and outcome["tag"] == "release-svc-1.1.0"
    moved = store.get(checkout.path)  # type: ignore[attr-defined]
    assert moved.ref == "release-svc-1.1.0" and "job 9" in moved.evidence
    assert (checkout.path / "VERSION").read_text() == "release-svc-1.1.0"  # type: ignore[attr-defined]


def test_apply_skips_dirty_tree(origin: Path, repo: Path, store: CheckoutStore) -> None:
    checkout, result = _proven_result(origin, repo, store)
    (checkout.path / "VERSION").write_text("local edit")  # type: ignore[attr-defined]
    outcome = apply_proven(store, checkout, result)  # type: ignore[arg-type]
    assert outcome["action"] == "skipped" and "uncommitted" in outcome["reason"]
    assert store.get(checkout.path).ref == "release-svc-1.0.0"  # type: ignore[attr-defined]


def test_apply_skips_checked_out_branch(
    origin: Path, repo: Path, store: CheckoutStore
) -> None:
    checkout, result = _proven_result(origin, repo, store)
    _git("checkout", "-q", "-b", "hotfix", cwd=checkout.path)  # type: ignore[attr-defined]
    outcome = apply_proven(store, checkout, result)  # type: ignore[arg-type]
    assert outcome["action"] == "skipped" and "hotfix" in outcome["reason"]


# ---- review state ------------------------------------------------------------------
def test_new_drift_reported_once_then_cleared(tmp_path: Path) -> None:
    agents = tmp_path / ".agents"
    base = {
        "path": "/x/svc-prod", "name": "prod", "repo": "/x/svc", "ref": "r-1.0.0",
        "skipped": None, "rollback": None, "proofs": [],
        "candidates": [{"tag": "r-1.1.0", "sha": "a"}],
    }  # fmt: skip
    assert len(record_drift(agents, [base])) == 1
    assert len(review_lines(agents)) == 1 and "r-1.1.0" in review_lines(agents)[0]
    assert record_drift(agents, [base]) == []  # nothing new
    more = {**base, "candidates": [*base["candidates"], {"tag": "r-1.2.0", "sha": "b"}]}
    assert len(record_drift(agents, [more])) == 1
    assert record_drift(agents, [{**base, "candidates": []}]) == []
    assert review_lines(agents) == []


# ---- CLI ---------------------------------------------------------------------------
def test_cli_check_newer_json_and_review(
    tmp_path: Path,
    origin: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub = tmp_path / "hub"
    from workgraph.agents.context import HubPaths

    monkeypatch.setattr(HubPaths, "default", classmethod(lambda cls: cls(hub)))
    config = tmp_path / "config.toml"
    config.write_text(f'schema_version = 1\ndata_dir = "{tmp_path / "wgdata"}"\n')
    assert main(["worktree", "pin", str(repo), "prod", "--ref", "release-svc-1.0.0",
                 "--evidence", "ci 1", "--config", str(config)]) == 0  # fmt: skip
    _commit_tag(origin, "release-svc-1.1.0")
    capsys.readouterr()
    rc = main(["worktree", "pin", "--check-newer", "--json", "--work-item",
               "--config", str(config)])  # fmt: skip
    assert rc == 0
    rows = json.loads(capsys.readouterr().out)
    assert [c["tag"] for c in rows[0]["candidates"]] == ["release-svc-1.1.0"]
    assert rows[0]["work_item"]
    lines = review_lines(hub / ".agents")
    assert lines and "release-svc-1.1.0" in lines[0]
    assert main(["worktree", "pin", "--apply", "--config", str(config)]) == 1
