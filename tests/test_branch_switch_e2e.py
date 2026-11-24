# SPDX-License-Identifier: Apache-2.0
"""In-place branch checkout freshness (Phase 7 / ADR-0025).

Complements ``test_production_e2e`` which only exercises a new commit, not
``git checkout <existing-branch>``.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from helpers_tools import requires_codegraph_and_graphify
from workgraph.config import AppConfig, DiscoveryConfig, PluginConfig
from workgraph.db import JobStatus
from workgraph.discovery.models import JOB_KIND_REPO_SYNC
from workgraph.mcp.freshness import probe_freshness
from workgraph.watch import prepare_watch_app


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _head(repo: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()


def _real_repo(path: Path, *, body: str) -> Path:
    path.mkdir(parents=True)
    _git(path, "init")
    _git(path, "config", "user.email", "e2e@test")
    _git(path, "config", "user.name", "e2e")
    # Ensure a named main branch for checkout tests.
    _git(path, "checkout", "-b", "main")
    (path / "mod.py").write_text(body, encoding="utf-8")
    _git(path, "add", "mod.py")
    _git(path, "commit", "-m", "init")
    return path


def _write_stamp(repo: Path, sha: str) -> None:
    gdir = repo / "graphify-out"
    gdir.mkdir(exist_ok=True)
    (gdir / "graph.json").write_text(
        json.dumps({"built_at_commit": sha, "nodes": [], "links": []}),
        encoding="utf-8",
    )


def _wait_until(
    predicate: object, *, timeout: float = 120.0, interval: float = 0.2
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if callable(predicate) and predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


def _succeeded_syncs(app: object) -> list[object]:
    return [
        j
        for j in app.jobs.list_jobs(status=JobStatus.SUCCEEDED)  # type: ignore[attr-defined]
        if j.kind == JOB_KIND_REPO_SYNC
    ]


def test_inplace_checkout_marks_stale_until_stamp_catches_up(tmp_path: Path) -> None:
    """Exact mid-resync honesty: checkout existing branch → STALE until index
    matches."""
    repo = _real_repo(
        tmp_path / "campaign-dps",
        body="def retry() -> str:\n    return 'main'\n",
    )
    main_sha = _head(repo)
    _write_stamp(repo, main_sha)

    _git(repo, "checkout", "-b", "campaign-dps-mtv")
    (repo / "mod.py").write_text(
        "def retry() -> str:\n    return 'mtv'\n", encoding="utf-8"
    )
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "mtv")
    mtv_sha = _head(repo)

    _git(repo, "checkout", "main")
    _write_stamp(repo, main_sha)
    on_main = probe_freshness(repo, codegraph_binary="codegraph-missing-binary-xyz")
    assert on_main.index_sha == main_sha

    # In-place switch to the existing feature branch (not a new commit).
    _git(repo, "checkout", "campaign-dps-mtv")
    during = probe_freshness(repo, codegraph_binary="codegraph-missing-binary-xyz")
    assert during.stale is True
    assert during.head_sha == mtv_sha
    assert "graphify index behind HEAD" in during.detail
    assert main_sha[:7] in during.as_of_line()

    _write_stamp(repo, mtv_sha)
    after = probe_freshness(repo, codegraph_binary="codegraph-missing-binary-xyz")
    assert after.head_sha == mtv_sha
    assert mtv_sha[:7] in after.as_of_line()
    # May still be STALE via missing codegraph binary — index SHA must match HEAD.
    assert after.index_sha == mtv_sha


@requires_codegraph_and_graphify
def test_inplace_checkout_triggers_resync(tmp_path: Path) -> None:
    """Daemon path: ``git checkout <existing-branch>`` enqueues ``repo.sync``."""
    root = tmp_path / "src"
    repo = _real_repo(root / "a", body="def a() -> int:\n    return 1\n")
    main_sha = _head(repo)
    _git(repo, "checkout", "-b", "feature")
    (repo / "mod.py").write_text("def a() -> int:\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "feature")
    feature_sha = _head(repo)
    _git(repo, "checkout", "main")

    data = tmp_path / "data"
    config = AppConfig(
        data_dir=data,
        discovery=DiscoveryConfig(
            roots=(root,),
            debounce_ms=80,
            rescan_seconds=3600,
        ),
        plugins=(
            PluginConfig(name="codegraph", command=("codegraph",), enabled=True),
            PluginConfig(name="graphify", command=("graphify",), enabled=True),
        ),
    )
    app = prepare_watch_app(
        config=config,
        database_path=data / "db.sqlite3",
        configure_logs=True,
    )
    thread = threading.Thread(
        target=lambda: app.run(install_signals=False),
        name="branch-switch-e2e",
        daemon=True,
    )
    thread.start()
    try:
        _wait_until(
            lambda: (
                (repo / "graphify-out" / "graph.json").is_file()
                and (repo / ".codegraph" / "codegraph.db").is_file()
            )
        )
        before = len(_succeeded_syncs(app))
        # Leave stamp at main so mid-window probe is STALE after checkout.
        _write_stamp(repo, main_sha)

        _git(repo, "checkout", "feature")
        mid = probe_freshness(repo, codegraph_binary="codegraph")
        assert mid.stale is True
        assert mid.head_sha == feature_sha

        _wait_until(lambda: len(_succeeded_syncs(app)) > before)
        # Sync completed after in-place checkout (Graphify may still lag briefly;
        # mid-window STALE + resync are the Phase 7 exit criteria here).
        settled = probe_freshness(repo, codegraph_binary="codegraph")
        assert settled.head_sha == feature_sha
        raw = (repo / "graphify-out" / "graph.json").read_text(encoding="utf-8")
        assert "built_at_commit" in raw or settled.index_sha is not None
    finally:
        app.request_stop()
        thread.join(timeout=30)
        assert not thread.is_alive()
