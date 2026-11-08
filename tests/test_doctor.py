# SPDX-License-Identifier: Apache-2.0
"""``workgraph doctor``: multi-surface data_dir split-brain diagnosis (R17).

The headline test reproduces Investigation 016's real shape with a real
fixture (two on-disk data_dirs, real SQLite DBs at different schema
versions with real groups/edges) rather than asserting against a synthetic
in-isolation unit — the same discipline used throughout this project's
investigation-driven regression tests.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from helpers_discovery import make_git_repo
from workgraph.__main__ import main
from workgraph.daemon import DAEMON_CONFIG_FILENAME
from workgraph.db import (
    SCHEMA_MIGRATIONS,
    Database,
    JobStatus,
    JobStore,
    Migrator,
    utcnow_iso,
)
from workgraph.discovery.groups import RepoGroupStore
from workgraph.discovery.models import (
    JOB_KIND_REPO_SYNC,
    DiscoveredRepo,
    coalesce_key_for,
    fingerprint_git_dir,
    resolve_git_dir,
)
from workgraph.discovery.store import RepoStore
from workgraph.doctor import inspect_data_dir, run_doctor
from workgraph.graph.models import (
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_SHARED_DEPENDENCY,
    JOB_KIND_GRAPH_CORRELATE,
)
from workgraph.graph.store import CrossRepoEdgeStore
from workgraph.platform import PosixPlatform, get_platform


def _insert_group_pre_generation_column(db: Database, name: str) -> str:
    """Insert a ``repo_groups`` row without the ``generation`` column (added
    at migration 7) — ``RepoGroupStore.create()`` unconditionally selects
    ``generation`` back out, so it cannot be used against a real pre-v7 DB
    like Investigation 016's stale schema-v6 Campaign MCP DB."""
    group_id = str(uuid.uuid4())
    now = utcnow_iso()
    db.execute(
        "INSERT INTO repo_groups (id, name, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (group_id, name, now, now),
    )
    return group_id


def _drive_job_to_terminal_failed(
    jobs: JobStore, *, repo_id: str, repo_path: str, max_attempts: int = 3
) -> str:
    """Enqueue a ``repo.sync`` job and fail it ``max_attempts`` times to reach
    terminal ``FAILED`` — same direct ``claim_next()``/``mark_failed()``
    technique Investigation 036's fixture used (not a real ``WorkerPool``,
    since the question is purely ``JobStore`` state-machine behavior), with
    ``claim_next(now=...)`` advanced past each real stored ``not_before``
    rather than real ``time.sleep()`` across the retry backoff. Returns the
    terminal job's id.
    """
    payload = json.dumps(
        {"repo_id": repo_id, "path": repo_path, "reason": "fs:HEAD"},
        separators=(",", ":"),
    )
    job = jobs.enqueue(
        JOB_KIND_REPO_SYNC,
        payload=payload,
        coalesce_key=coalesce_key_for(repo_id),
        not_before=utcnow_iso(),
    )
    now = job.not_before
    claimed = None
    for attempt in range(1, max_attempts + 1):
        claimed = jobs.claim_next(now=now)
        assert claimed is not None, f"expected claimable job before attempt {attempt}"
        jobs.mark_failed(claimed.id, f"synthetic failure #{attempt}")
        refreshed = jobs.get(claimed.id)
        now = (
            datetime.fromisoformat(refreshed.not_before) + timedelta(seconds=1)
        ).isoformat()
    assert claimed is not None
    terminal = jobs.get(claimed.id)
    assert terminal.status == JobStatus.FAILED
    return terminal.id


def test_inspect_data_dir_missing_dir_never_creates_anything(tmp_path: Path) -> None:
    target = tmp_path / "never-created"
    health = inspect_data_dir(target)
    assert health.data_dir_exists is False
    assert health.sqlite_exists is False
    assert health.schema_version == 0
    assert health.repo_group_count is None
    # The diagnostic must be side-effect free: it must not create the dir
    # or file it was only asked to *look at* (Database.connect() would).
    assert not target.exists()


def test_inspect_data_dir_dir_exists_no_sqlite_yet(tmp_path: Path) -> None:
    target = tmp_path / "empty-dir"
    target.mkdir()
    health = inspect_data_dir(target)
    assert health.data_dir_exists is True
    assert health.sqlite_exists is False
    assert health.schema_version == 0


def test_inspect_data_dir_reports_head_schema_and_counts(tmp_path: Path) -> None:
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    groups = RepoGroupStore(db)
    group = groups.create("g")
    edges = CrossRepoEdgeStore(db)
    edges.replace_group_edges(
        group.id,
        [
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                "/repos/a",
                "ref",
                "/repos/b",
                "b",
                1.0,
                {},
            )
        ],
    )
    db.close()

    health = inspect_data_dir(tmp_path)
    assert health.sqlite_exists is True
    assert health.schema_version == 12  # ADR-0052 migration 12
    assert health.repo_group_count == 1
    assert health.repo_group_names == ("g",)
    assert health.cross_repo_edge_count == 1
    assert health.latest_edge_computed_at is not None
    assert health.latest_edge_generation == 1


def test_inspect_data_dir_pre_generation_schema_reports_none_for_generation(
    tmp_path: Path,
) -> None:
    """Schema v6 (Investigation 016's stale Campaign MCP DB shape): has
    repo_groups/cross_repo_edges but predates the `generation` column
    (v7) and datasources/environments (v8/v9). Must not crash."""
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db, migrations=SCHEMA_MIGRATIONS[:6]).migrate()
    group_id = _insert_group_pre_generation_column(db, "campaign")
    db.execute(
        """
        INSERT INTO cross_repo_edges
            (id, group_id, edge_type, src_repo_key, src_ref,
             dst_repo_key, dst_ref, confidence, evidence, computed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "e1",
            group_id,
            EDGE_TYPE_SHARED_DEPENDENCY,
            "/repos/binder",
            "x",
            "/repos/campaign-dps",
            "y",
            1.0,
            "{}",
            "2026-07-19T00:00:00+00:00",
        ),
    )
    db.close()

    health = inspect_data_dir(tmp_path)
    assert health.schema_version == 6
    assert health.repo_group_count == 1
    assert health.repo_group_names == ("campaign",)
    assert health.cross_repo_edge_count == 1
    assert health.latest_edge_generation is None  # column doesn't exist at v6


def _setup_investigation_016_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[PosixPlatform, Path, Path, Path]:
    """Real two-surface split-brain fixture mirroring Investigation 016/017:

    - The daemon's own config.toml (written at the platform-default
      location, no ``data_dir`` key) resolves to the platform default —
      live, current-schema, one group, one real edge.
    - A separate project's ``workgraph.toml`` (found via ``WORKGRAPH_CONFIG``
      env — Campaign's real MCP wiring — and via cwd, matching a human
      running the ad hoc CLI from that project directory) has an explicit
      ``data_dir`` pointing elsewhere — stale, pre-generation schema, a
      different group, a different edge count.

    Returns ``(platform, live_data_dir, stale_data_dir, project_dir)``.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Real host OS, not a hardcoded "darwin" label: this fixture is read back
    # both directly (run_doctor(platform=plat, ...)) and indirectly through
    # main() -> _cmd_doctor() -> run_doctor(), which never accepts a platform
    # override and always uses the real get_platform() internally. A
    # hardcoded darwin plat here would only agree with main()'s own
    # resolution on a Darwin host; on any other host the "daemon" surface
    # would silently resolve to the real (empty) platform default instead
    # of this fixture's live_data_dir, and the CLI-level test that exercises
    # this fixture would only pass via a coincidental second distinct
    # (but wrong) data_dir rather than genuinely finding the live fixture.
    plat = get_platform(env={"HOME": str(home)})

    live_data_dir = plat.default_paths().data_dir
    live_data_dir.mkdir(parents=True)
    (live_data_dir / DAEMON_CONFIG_FILENAME).write_text(
        "schema_version = 1\n", encoding="utf-8"
    )
    live_db = Database(live_data_dir / "workgraph.sqlite3")
    Migrator(live_db).migrate()
    live_groups = RepoGroupStore(live_db)
    live_group = live_groups.create("Campaign Project")
    live_edges = CrossRepoEdgeStore(live_db)
    live_edges.replace_group_edges(
        live_group.id,
        [
            (
                EDGE_TYPE_CONFIG_REFERENCE,
                "/repos/campaign-dps",
                "cable.configuration.ledger.supported.clients=binder",
                "/repos/binder",
                "binder",
                1.0,
                {},
            )
        ],
    )
    live_db.close()

    project_dir = tmp_path / "campaign-project"
    project_dir.mkdir()
    stale_data_dir = tmp_path / "campaign-project" / ".workgraph-data"
    stale_toml = f'schema_version = 1\ndata_dir = "{stale_data_dir}"\n'
    # Campaign's real MCP config is named `workgraph.toml` (no leading dot) —
    # only reachable via WORKGRAPH_CONFIG/--config, since load_watch_config's
    # cwd auto-discovery checks the *hidden* `.workgraph.toml` specifically.
    # Both are written here so the CLI surface (cwd discovery) and the MCP
    # surface (WORKGRAPH_CONFIG env, matching Campaign's real wiring) each
    # find their own real config filename and land on the same stale dir.
    (project_dir / "workgraph.toml").write_text(stale_toml, encoding="utf-8")
    (project_dir / ".workgraph.toml").write_text(stale_toml, encoding="utf-8")
    stale_db = Database(stale_data_dir / "workgraph.sqlite3")
    Migrator(stale_db, migrations=SCHEMA_MIGRATIONS[:6]).migrate()
    stale_group_id = _insert_group_pre_generation_column(stale_db, "campaign")
    stale_db.execute(
        """
        INSERT INTO cross_repo_edges
            (id, group_id, edge_type, src_repo_key, src_ref,
             dst_repo_key, dst_ref, confidence, evidence, computed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "e1",
            stale_group_id,
            EDGE_TYPE_SHARED_DEPENDENCY,
            "/repos/binder",
            "pom.xml",
            "/repos/campaign-dps",
            "pom.xml",
            1.0,
            "{}",
            "2026-07-19T00:00:00+00:00",
        ),
    )
    stale_db.close()

    monkeypatch.setenv("WORKGRAPH_CONFIG", str(project_dir / "workgraph.toml"))
    monkeypatch.chdir(project_dir)
    return plat, live_data_dir, stale_data_dir, project_dir


def test_doctor_flags_investigation_016_split_brain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plat, live_data_dir, stale_data_dir, _project = _setup_investigation_016_fixture(
        tmp_path, monkeypatch
    )

    report = run_doctor(platform=plat, probe_daemon=False)

    by_surface = {s.surface: s for s in report.surfaces}
    assert by_surface["daemon"].data_dir == live_data_dir.resolve()
    assert by_surface["cli"].data_dir == stale_data_dir.resolve()
    assert by_surface["mcp"].data_dir == stale_data_dir.resolve()

    assert report.split_brain is True
    assert set(report.distinct_data_dirs) == {
        live_data_dir.resolve(),
        stale_data_dir.resolve(),
    }

    live_health = by_surface["daemon"].health
    assert live_health.schema_version == 12  # ADR-0052 migration 12
    assert live_health.repo_group_count == 1
    assert live_health.repo_group_names == ("Campaign Project",)
    assert live_health.cross_repo_edge_count == 1

    stale_health = by_surface["cli"].health
    assert stale_health.schema_version == 6
    assert stale_health.repo_group_count == 1
    assert stale_health.repo_group_names == ("campaign",)
    assert stale_health.cross_repo_edge_count == 1
    assert stale_health.latest_edge_generation is None


def _project_local_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registry: dict[str, object]
) -> tuple[PosixPlatform, Path]:
    """A checkout with its own `.workgraph.toml` (plan E4): CLI/MCP in that
    folder use a project-local data_dir, the daemon uses the default one."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("WORKGRAPH_CONFIG", "WORKGRAPH_DATA_DIR", "WORKGRAPH_GROUP"):
        monkeypatch.delenv(name, raising=False)
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    project = tmp_path / "checkout"
    project.mkdir()
    (project / ".workgraph.toml").write_text(
        f'schema_version = 1\ndata_dir = "{project / ".workgraph-data"}"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    hub = tmp_path / "servers.json"
    hub.write_text(json.dumps({"servers": registry}), encoding="utf-8")
    return plat, hub


def test_doctor_project_local_config_is_explained_when_agents_use_the_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_data = tmp_path / "home" / "Library" / "Application Support" / "workgraph"
    plat, hub = _project_local_split(
        tmp_path,
        monkeypatch,
        {
            "workgraph": {
                "command": "/opt/bin/workgraph",
                "args": ["mcp"],
                "env": {"WORKGRAPH_DATA_DIR": str(home_data)},
            },
            "other": {"command": "/opt/bin/other", "args": ["mcp"]},
        },
    )
    report = run_doctor(platform=plat, probe_daemon=False, hub_registry=hub)
    assert report.split_brain is True
    assert report.cwd_project_config == (Path.cwd() / ".workgraph.toml").resolve()
    assert [(r.name, r.matches_daemon) for r in report.registered_mcp] == [
        ("workgraph", True)
    ]
    assert report.split_brain_explained is True


def test_doctor_split_stays_an_error_when_a_registered_server_disagrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    plat, hub = _project_local_split(
        tmp_path,
        monkeypatch,
        {
            "workgraph": {
                "command": "workgraph",
                "args": ["mcp"],
                "env": {"WORKGRAPH_DATA_DIR": str(elsewhere)},
            }
        },
    )
    report = run_doctor(platform=plat, probe_daemon=False, hub_registry=hub)
    assert report.registered_mcp[0].matches_daemon is False
    assert report.split_brain_explained is False


def test_doctor_split_stays_an_error_without_registered_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plat, hub = _project_local_split(tmp_path, monkeypatch, {})
    report = run_doctor(platform=plat, probe_daemon=False, hub_registry=hub)
    assert report.split_brain is True
    assert report.split_brain_explained is False


def test_doctor_cli_exits_nonzero_and_warns_on_split_brain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_investigation_016_fixture(tmp_path, monkeypatch)

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr()
    assert rc == 1
    assert "split_brain=True" in out.out
    assert "WARNING" in out.err
    assert "Investigation 016/017" in out.err


def test_doctor_no_split_brain_when_all_surfaces_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)  # no .workgraph.toml here -> everyone defaults
    plat = PosixPlatform("darwin", env={"HOME": str(home)})

    report = run_doctor(platform=plat, probe_daemon=False)
    assert report.split_brain is False
    assert len(report.distinct_data_dirs) == 1
    assert report.log_file == plat.default_paths().log_dir / "watch.jsonl"


def test_doctor_cli_reports_log_file_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-0010: the resolved background log-file path is discoverable via
    `workgraph doctor`, matching its existing key=value reporting style."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr()
    assert rc == 0
    log_file_lines = [
        line for line in out.out.splitlines() if line.startswith("log_file=")
    ]
    assert len(log_file_lines) == 1
    assert log_file_lines[0].endswith("watch.jsonl")


def test_doctor_mcp_surface_honors_injected_non_host_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R23: ``mcp`` must follow ``run_doctor(platform=...)``, not host OS.

    The two agree-path tests above inject ``darwin`` and pass on a Darwin host
    even when ``resolve_mcp_data_dir`` ignores the injection (host == injected).
    CI is ``ubuntu-latest``, where the same fixture fails. This test injects
    the *non-host* Posix layout so the asymmetry is caught on every OS.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)

    from workgraph.platform import OsName, detect_os

    host = detect_os()
    injected: OsName = "linux" if host == "darwin" else "darwin"
    plat = PosixPlatform(injected, env={"HOME": str(home)})
    expected = plat.default_paths().data_dir.resolve()

    report = run_doctor(platform=plat, probe_daemon=False)
    by_surface = {s.surface: s for s in report.surfaces}
    assert by_surface["cli"].data_dir == expected
    assert by_surface["daemon"].data_dir == expected
    assert by_surface["mcp"].data_dir == expected
    assert report.split_brain is False


def test_doctor_flags_missing_workgraph_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    plat = PosixPlatform("darwin", env={"HOME": str(home)})

    data_dir = plat.default_paths().data_dir
    data_dir.mkdir(parents=True)
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    RepoGroupStore(db).create("Campaign Project")
    db.close()

    monkeypatch.setenv("WORKGRAPH_GROUP", "campaign")  # Investigation 019's mismatch
    report = run_doctor(platform=plat, probe_daemon=False)
    assert report.requested_group == "campaign"
    assert set(report.group_missing_on) == {"cli", "daemon", "mcp"}


def test_doctor_cli_prints_nested_repo_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-0037 (c): `workgraph doctor` surfaces a nested independent clone
    living inside an already-registered repo's tree as an informational
    hint — never a warning, never a nonzero exit code (it doesn't register
    anything, just points at the manual-opt-in config change)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    plat = PosixPlatform("darwin", env={"HOME": str(home)})

    parent = make_git_repo(tmp_path / "parent")
    make_git_repo(tmp_path / "parent" / "vendor" / "some-nested-clone")

    data_dir = plat.default_paths().data_dir
    data_dir.mkdir(parents=True)
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    git_dir = resolve_git_dir(parent.path)
    assert git_dir is not None
    RepoStore(db).upsert_discovered(
        DiscoveredRepo(
            path=parent.path, git_dir=git_dir, fingerprint=fingerprint_git_dir(git_dir)
        )
    )
    db.close()

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr().out
    assert rc == 0
    hint_lines = [line for line in out.splitlines() if "nested_repo_hints" in line]
    assert hint_lines[0] == "nested_repo_hints=1"
    assert any("some-nested-clone" in line for line in out.splitlines())


def _write_shared_config_with_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tools_toml: str
) -> PosixPlatform:
    """Write one config (with a ``[tools.*]`` block) reachable identically by
    all three surfaces — cli's cwd ``.workgraph.toml`` discovery, daemon's
    default ``<data_dir>/config.toml``, and mcp's ``WORKGRAPH_CONFIG`` env —
    so a tool-binary drift test isn't confounded by an unrelated split-brain
    across surfaces resolving different configs."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    # Real host OS (see _setup_investigation_016_fixture's comment): the
    # daemon-default config written below must land where main()'s real,
    # unoverridden get_platform() will actually look for it on this host.
    plat = get_platform(env={"HOME": str(home)})

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    config_text = f"schema_version = 1\n{tools_toml}"
    (project_dir / ".workgraph.toml").write_text(config_text, encoding="utf-8")
    monkeypatch.chdir(project_dir)

    daemon_default = plat.default_paths().data_dir / DAEMON_CONFIG_FILENAME
    daemon_default.parent.mkdir(parents=True, exist_ok=True)
    daemon_default.write_text(config_text, encoding="utf-8")

    monkeypatch.setenv("WORKGRAPH_CONFIG", str(project_dir / ".workgraph.toml"))
    return plat


def test_doctor_flags_deleted_pinned_tool_binary_r28_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduces R28's exact live incident shape: ``config.toml`` pins a
    versioned ``codegraph`` binary path that existed when the config was
    written, then the tool self-updates and deletes that version directory —
    the pinned path silently stops existing. ``doctor`` must catch this
    live and read-only, without needing the daemon to actually crash-loop on
    launch first (which is how the real incident was originally found)."""
    home = tmp_path / "home"
    versions = home / ".codegraph" / "versions"
    v1_bin_dir = versions / "v1.2.0" / "bin"
    v1_bin_dir.mkdir(parents=True)
    v1_binary = v1_bin_dir / "codegraph"
    v1_binary.write_text("#!/bin/sh\n", encoding="utf-8")
    v1_binary.chmod(0o755)

    plat = _write_shared_config_with_tools(
        tmp_path, monkeypatch, f'[tools.codegraph]\nbinary = "{v1_binary}"\n'
    )
    monkeypatch.setattr("workgraph.doctor.shutil.which", lambda name: None)

    # Before the "self-update": the pinned path is genuinely valid.
    report = run_doctor(platform=plat, probe_daemon=False)
    for surface in report.surfaces:
        drift = next(d for d in surface.tool_binaries if d.tool_name == "codegraph")
        assert drift.exists is True
        assert drift.stale is False
    assert report.stale_tool_binaries == ()

    # Simulate the self-update: codegraph repoints its stable symlink at a
    # new version and deletes the old versioned directory the pinned
    # config value still points at.
    v1_binary.unlink()
    v1_bin_dir.rmdir()
    (versions / "v1.2.0").rmdir()

    report = run_doctor(platform=plat, probe_daemon=False)
    for surface in report.surfaces:
        drift = next(d for d in surface.tool_binaries if d.tool_name == "codegraph")
        assert drift.exists is False
        assert drift.stale is True
    assert set(report.stale_tool_binaries) == {
        "cli:codegraph",
        "daemon:codegraph",
        "mcp:codegraph",
    }


def test_doctor_flags_drifted_tool_binary_when_path_no_longer_matches_which(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pinned binary still exists and is executable, but a fresh
    ``shutil.which()`` lookup for that tool now resolves somewhere else —
    an early, pre-crash signal that the pinned value has drifted from the
    tool's current PATH-resolved location (R28's failure shape, one step
    before the pinned path itself gets deleted)."""
    home = tmp_path / "home"
    old_binary = home / "old-location" / "codegraph"
    old_binary.parent.mkdir(parents=True)
    old_binary.write_text("#!/bin/sh\n", encoding="utf-8")
    old_binary.chmod(0o755)

    new_binary = home / "new-location" / "codegraph"
    new_binary.parent.mkdir(parents=True)
    new_binary.write_text("#!/bin/sh\n", encoding="utf-8")
    new_binary.chmod(0o755)

    plat = _write_shared_config_with_tools(
        tmp_path, monkeypatch, f'[tools.codegraph]\nbinary = "{old_binary}"\n'
    )
    monkeypatch.setattr("workgraph.doctor.shutil.which", lambda name: str(new_binary))

    report = run_doctor(platform=plat, probe_daemon=False)
    for surface in report.surfaces:
        drift = next(d for d in surface.tool_binaries if d.tool_name == "codegraph")
        assert drift.exists is True
        assert drift.executable is True
        assert drift.drifted is True
        assert drift.which_now == new_binary
        assert drift.stale is True
    assert set(report.stale_tool_binaries) == {
        "cli:codegraph",
        "daemon:codegraph",
        "mcp:codegraph",
    }


def test_doctor_pin_to_the_path_symlinks_target_is_not_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live false positive (plan E1): the config pins the uv tool's real
    binary while ``PATH`` finds ``~/.local/bin/graphify``, a symlink to that
    same file. Same binary, so no drift; a symlink that moves to a different
    file is still drift (previous test)."""
    home = tmp_path / "home"
    real = home / ".local" / "share" / "uv" / "tools" / "graphifyy" / "bin" / "graphify"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    real.chmod(0o755)
    link = home / ".local" / "bin" / "graphify"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)

    plat = _write_shared_config_with_tools(
        tmp_path, monkeypatch, f'[tools.graphify]\nbinary = "{real}"\n'
    )
    monkeypatch.setattr("workgraph.doctor.shutil.which", lambda name: str(link))

    report = run_doctor(platform=plat, probe_daemon=False)
    for surface in report.surfaces:
        drift = next(d for d in surface.tool_binaries if d.tool_name == "graphify")
        assert drift.which_now == link
        assert drift.drifted is False
        assert drift.stale is False
    assert report.stale_tool_binaries == ()


def test_doctor_cli_exits_nonzero_and_warns_on_stale_tool_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    missing_binary = home / ".codegraph" / "versions" / "v1.2.0" / "bin" / "codegraph"
    _write_shared_config_with_tools(
        tmp_path, monkeypatch, f'[tools.codegraph]\nbinary = "{missing_binary}"\n'
    )
    monkeypatch.setattr("workgraph.doctor.shutil.which", lambda name: None)

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr()
    assert rc == 1
    assert "stale_tool_binaries=" in out.out
    assert "codegraph" in out.out
    assert "R28" in out.err


def test_doctor_no_stale_tool_binaries_when_no_override_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ``[tools.*] binary`` override at all -> nothing pinned, nothing to
    report (the tool resolves from bare ``PATH`` at plugin-start time
    instead, which is out of scope for this drift check)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    plat = PosixPlatform("darwin", env={"HOME": str(home)})

    report = run_doctor(platform=plat, probe_daemon=False)
    assert report.stale_tool_binaries == ()
    for surface in report.surfaces:
        assert surface.tool_binaries == ()


def test_inspect_data_dir_surfaces_terminal_failed_job(tmp_path: Path) -> None:
    """R34: a job that reached terminal FAILED (Investigation 036) must be
    visible on ``DataDirHealth`` — repo path, attempts, and last_error."""
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repo_id = str(uuid.uuid4())
    repo_path = str(tmp_path / "repos" / "app")
    terminal_id = _drive_job_to_terminal_failed(
        jobs, repo_id=repo_id, repo_path=repo_path
    )
    db.close()

    health = inspect_data_dir(tmp_path)
    assert health.failed_job_count == 1
    assert len(health.failed_jobs) == 1
    info = health.failed_jobs[0]
    assert info.job_id == terminal_id
    assert info.repo_path == repo_path
    assert info.kind == JOB_KIND_REPO_SYNC
    assert info.attempts == 3
    assert info.last_error == "synthetic failure #3"


def test_inspect_data_dir_failed_job_without_path_payload_does_not_raise(
    tmp_path: Path,
) -> None:
    """``graph.correlate`` jobs' payload has no ``"path"`` key
    (``graph/correlate.py``) — confirmed as a *real*, currently-shipped
    second job kind during R34's implementation, not a hypothetical. A
    doctor read must not assume every job kind's payload has one."""
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    job = jobs.enqueue(
        JOB_KIND_GRAPH_CORRELATE,
        payload=json.dumps(
            {"group_id": "g1", "group_name": "G", "reason": "repo.sync"}
        ),
        coalesce_key="correlate:g1",
        not_before=utcnow_iso(),
    )
    now = job.not_before
    claimed = None
    for attempt in range(1, 4):
        claimed = jobs.claim_next(now=now)
        assert claimed is not None
        jobs.mark_failed(claimed.id, f"boom #{attempt}")
        refreshed = jobs.get(claimed.id)
        now = (
            datetime.fromisoformat(refreshed.not_before) + timedelta(seconds=1)
        ).isoformat()
    db.close()

    health = inspect_data_dir(tmp_path)
    assert health.failed_job_count == 1
    assert health.failed_jobs[0].repo_path is None
    assert health.failed_jobs[0].kind == JOB_KIND_GRAPH_CORRELATE


def test_doctor_cli_exits_nonzero_and_warns_on_failed_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    # Real host OS: main() -> _cmd_doctor() never passes platform= to
    # run_doctor(), which then falls back to the real get_platform(). A
    # hardcoded PosixPlatform("darwin", ...) here only resolves the same
    # data_dir as that real fallback on a Darwin host — on any other host
    # doctor would look at an empty, unrelated directory and never see this
    # fixture's failed job (rc stays 0 instead of the asserted 1).
    plat = get_platform(env={"HOME": str(home)})

    data_dir = plat.default_paths().data_dir
    data_dir.mkdir(parents=True)
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    _drive_job_to_terminal_failed(
        jobs, repo_id=str(uuid.uuid4()), repo_path=str(tmp_path / "app")
    )
    db.close()

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr()
    assert rc == 1
    assert "failed_jobs=" in out.out
    assert "R34" in out.err


def test_inspect_data_dir_surfaces_failure_trend(tmp_path: Path) -> None:
    """ADR-0036: ``job_failure_trends`` is visible on ``DataDirHealth`` once
    ``schema_version >= 11``."""
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repo_id = str(uuid.uuid4())
    repo_path = str(tmp_path / "repos" / "app")
    _drive_job_to_terminal_failed(jobs, repo_id=repo_id, repo_path=repo_path)
    db.close()

    health = inspect_data_dir(tmp_path)
    assert health.failure_trend_count == 1
    assert health.failure_trends is not None
    trend = health.failure_trends[0]
    assert trend.coalesce_key == coalesce_key_for(repo_id)
    # _drive_job_to_terminal_failed fails 3 times (max_attempts=3) before
    # reaching terminal FAILED — every mark_failed call increments the trend.
    assert trend.failure_count == 3


def _fail_once_then_coalesce_reset(
    jobs: JobStore, *, repo_id: str, repo_path: str
) -> None:
    """The actual residual gap ADR-0036 fixes: a job fails once (attempts=1
    of 3, re-queued PENDING with backoff — never reaches terminal FAILED),
    then a fresh signal arrives before the backoff expires and
    ``enqueue_debounced`` cancels that pending row and inserts a brand-new
    ``attempts=0`` one. Nothing in ``jobs`` remembers the prior failure —
    only the persisted trend does.
    """
    coalesce_key = coalesce_key_for(repo_id)
    payload = json.dumps(
        {"repo_id": repo_id, "path": repo_path, "reason": "fs:HEAD"},
        separators=(",", ":"),
    )
    job = jobs.enqueue(
        JOB_KIND_REPO_SYNC,
        payload=payload,
        coalesce_key=coalesce_key,
        not_before=utcnow_iso(),
        max_attempts=3,
    )
    claimed = jobs.claim_next(now=job.not_before)
    assert claimed is not None
    jobs.mark_failed(claimed.id, "synthetic failure #1")
    assert jobs.get(claimed.id).status == JobStatus.PENDING  # not yet terminal
    jobs.enqueue_debounced(
        JOB_KIND_REPO_SYNC,
        coalesce_key=coalesce_key,
        not_before=utcnow_iso(),
        payload=payload,
        max_attempts=3,
    )


def test_inspect_data_dir_failure_trend_visible_after_coalesce_reset(
    tmp_path: Path,
) -> None:
    """ADR-0036's headline fix: R34's residual gap was a cycling repo whose
    backoff-pending job gets coalesce-reset before ever reaching terminal
    FAILED, invisible to ``doctor``'s ``failed_job_count``. The persisted
    trend must still surface it."""
    db = Database(tmp_path / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repo_id = str(uuid.uuid4())
    repo_path = str(tmp_path / "repos" / "app")
    _fail_once_then_coalesce_reset(jobs, repo_id=repo_id, repo_path=repo_path)
    db.close()

    health = inspect_data_dir(tmp_path)
    assert health.failed_job_count == 0
    assert health.failure_trend_count == 1
    assert health.failure_trends is not None
    assert health.failure_trends[0].coalesce_key == coalesce_key_for(repo_id)


def test_doctor_cli_warns_on_failure_trend_without_current_failed_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The cycling-repo case R34's Option A alone could not see: no current
    terminal FAILED row, but a persisted trend shows it failed before."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    plat = get_platform(env={"HOME": str(home)})

    data_dir = plat.default_paths().data_dir
    data_dir.mkdir(parents=True)
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    jobs = JobStore(db)
    repo_id = str(uuid.uuid4())
    repo_path = str(tmp_path / "app")
    _fail_once_then_coalesce_reset(jobs, repo_id=repo_id, repo_path=repo_path)
    db.close()

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr()
    assert rc == 1
    assert "failed_jobs=-" in out.out
    assert "failure_trends=" in out.out
    assert "ADR-0036" in out.err


def test_doctor_cli_exits_zero_when_no_failed_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repo that's never failed must not trip the new R34 WARNING block —
    same "all clean" setup as ``test_doctor_no_split_brain_when_all_surfaces_agree``,
    but exercised through the real CLI exit code, which no prior test did."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("WORKGRAPH_CONFIG", raising=False)
    monkeypatch.delenv("WORKGRAPH_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)

    rc = main(["doctor", "--no-daemon-status"])
    out = capsys.readouterr()
    assert rc == 0
    assert "failed_jobs=-" in out.out
