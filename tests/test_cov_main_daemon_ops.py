# SPDX-License-Identifier: Apache-2.0
"""CLI coverage for daemon verbs, ``doctor``, ``jobs``, ``stats``, ``setup``,
``reindex`` and ``update`` in ``workgraph.__main__``.

launchctl, the self-update installer, external tool upgrades, background
spawns and the agent-hub sync are all replaced by fakes; databases live under
``tmp_path``.
"""

from __future__ import annotations

import argparse
import os
import types
from pathlib import Path

import pytest

import workgraph.__main__ as wg
import workgraph.daemon as daemon_mod
from workgraph.__main__ import main
from workgraph.daemon import (
    LAUNCH_AGENT_LABEL,
    UPDATE_LAUNCH_AGENT_LABEL,
    DaemonState,
    DaemonStatus,
    ExternalToolUpdateResult,
    ReindexResult,
    SelfUpdateResult,
)
from workgraph.db import Database, Migrator
from workgraph.doctor import (
    DataDirHealth,
    DoctorReport,
    RegisteredMcp,
    SurfaceReport,
)


def _config(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    cfg = tmp_path / "workgraph.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    return cfg, data


def _status(data: Path, state=DaemonState.RUNNING, responsive=True) -> DaemonStatus:
    return DaemonStatus(
        state=state,
        data_dir=data,
        lock_path=data / "lock",
        socket_path=data / "sock",
        pid=42 if state == DaemonState.RUNNING else None,
        responsive=responsive,
        detail="d",
        installed=True,
        loaded=True,
        data_dir_exists=True,
    )


# ---- labels --------------------------------------------------------------------------


def test_update_label_defaults_to_production_label(monkeypatch) -> None:
    monkeypatch.delenv("WORKGRAPH_UPDATE_LAUNCH_AGENT_LABEL", raising=False)
    monkeypatch.delenv("WORKGRAPH_LAUNCH_AGENT_LABEL", raising=False)
    assert wg._daemon_label() == LAUNCH_AGENT_LABEL
    assert wg._update_daemon_label() == UPDATE_LAUNCH_AGENT_LABEL


def test_update_label_derives_from_isolated_watch_label(monkeypatch) -> None:
    monkeypatch.delenv("WORKGRAPH_UPDATE_LAUNCH_AGENT_LABEL", raising=False)
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.test.watch")
    assert wg._update_daemon_label() == "com.test.watch.update"


# ---- daemon uninstall ----------------------------------------------------------------


def _health(groups: int, edges: int) -> types.SimpleNamespace:
    return types.SimpleNamespace(repo_group_count=groups, cross_repo_edge_count=edges)


def test_uninstall_refuses_when_backup_fails(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(wg, "inspect_data_dir", lambda d: _health(1, 0))

    def bad_backup(data_dir):
        raise OSError("read-only volume")

    monkeypatch.setattr(wg, "backup_database", bad_backup)
    called: list[bool] = []
    monkeypatch.setattr(wg, "uninstall_daemon", lambda **k: called.append(True))
    rc = main(["uninstall", "--confirm", "--no-load", "--config", str(cfg)])
    assert rc == 1
    err = capsys.readouterr().err
    assert "could not back up the database first (read-only volume)" in err
    assert "--no-backup" in err
    assert called == []


def test_uninstall_backup_none_still_warns(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(wg, "inspect_data_dir", lambda d: _health(0, 3))
    monkeypatch.setattr(wg, "backup_database", lambda d: None)
    monkeypatch.setattr(wg, "uninstall_daemon", lambda **k: (False, []))
    monkeypatch.setattr(wg, "launch_agent_installed", lambda label: False)
    monkeypatch.setattr(wg, "uninstall_launch_agent", lambda **k: None)
    rc = main(["uninstall", "--confirm", "--no-load", "--config", str(cfg)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "backed up" not in out
    assert "WARNING: deleting" in out and "cross_repo_edges=3" in out
    assert "already uninstalled (nothing to remove)" in out
    assert "update-checker" not in out


def test_uninstall_reports_plist_absent_but_dirs_removed(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    monkeypatch.setattr(wg, "inspect_data_dir", lambda d: _health(0, 0))
    seen: dict = {}

    def fake_uninstall(**k):
        seen.update(k)
        return False, [data]

    monkeypatch.setattr(wg, "uninstall_daemon", fake_uninstall)
    monkeypatch.setattr(wg, "launch_agent_installed", lambda label: True)
    monkeypatch.setattr(wg, "uninstall_launch_agent", lambda **k: None)
    assert main(["uninstall", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert seen["unload"] is True
    assert "LaunchAgent already absent" in out
    assert f"removed: {data}" in out
    assert "uninstalled update-checker LaunchAgent (com.workgraph.update.pytest)" in out


def test_daemon_verb_oserror_returns_1(monkeypatch, capsys) -> None:
    def boom(label):
        raise RuntimeError("launchctl failed")

    monkeypatch.setattr(wg, "start_daemon", boom)
    assert main(["daemon", "start"]) == 1
    assert "launchctl failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("state", "responsive", "code"),
    [
        (DaemonState.RUNNING, True, 0),
        (DaemonState.NOT_RUNNING, False, 3),
        (DaemonState.STALE, False, 4),
        (DaemonState.RUNNING, False, 5),
    ],
)
def test_status_exit_codes(
    monkeypatch, tmp_path: Path, capsys, state, responsive, code
):
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(
        wg, "probe_status", lambda d, config_path, label: _status(d, state, responsive)
    )
    assert main(["status", "--config", str(cfg)]) == code
    out = capsys.readouterr().out
    assert f"state={state}" in out
    assert f"responsive={responsive}" in out


# ---- doctor --------------------------------------------------------------------------


def _surface(data: Path, *, with_status: bool) -> SurfaceReport:
    health = DataDirHealth(
        data_dir=data,
        data_dir_exists=True,
        sqlite_path=data / "workgraph.sqlite3",
        sqlite_exists=True,
        schema_version=9,
        repo_group_count=1,
        repo_group_names=("team",),
        cross_repo_edge_count=2,
        latest_edge_computed_at=None,
        latest_edge_generation=None,
        failed_job_count=0,
        failed_jobs=(),
    )
    return SurfaceReport(
        surface="daemon",
        config_path=None,
        data_dir=data,
        health=health,
        daemon_status=_status(data) if with_status else None,
    )


def _report(data: Path, **over) -> DoctorReport:
    base = dict(
        surfaces=(_surface(data, with_status=True),),
        distinct_data_dirs=(data,),
        split_brain=False,
        requested_group=None,
        group_missing_on=(),
        log_file=data / "wg.log",
    )
    base.update(over)
    return DoctorReport(**base)


def test_doctor_prints_daemon_status_and_registered_mcp(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    _, data = _config(tmp_path)
    report = _report(
        data,
        cwd_project_config=tmp_path / ".workgraph.toml",
        registered_mcp=(RegisteredMcp("workgraph", data, "defaults", True),),
        split_brain=True,
        split_brain_explained=True,
    )
    monkeypatch.setattr(wg, "run_doctor", lambda **k: report)
    assert main(["doctor"]) == 0
    out, err = capsys.readouterr()
    assert "repo_groups=1 (team)" in out
    assert "daemon_state=running" in out
    assert "daemon_responsive=True" in out
    assert f"cwd_project_config={tmp_path / '.workgraph.toml'}" in out
    assert "registered_mcp.workgraph" in out and "matches_daemon=True" in out
    assert "NOTE: CLI commands run in this folder" in err


def test_doctor_group_missing_is_an_error(monkeypatch, tmp_path: Path, capsys) -> None:
    _, data = _config(tmp_path)
    report = _report(data, requested_group="team", group_missing_on=("mcp", "cli"))
    monkeypatch.setattr(wg, "run_doctor", lambda **k: report)
    assert main(["doctor", "--no-daemon-status"]) == 1
    out, err = capsys.readouterr()
    assert "group_missing_on=mcp,cli" in out
    assert "WORKGRAPH_GROUP='team' does not exist on: mcp, cli" in err


def test_doctor_run_error_returns_1(monkeypatch, capsys) -> None:
    def boom(**k):
        raise FileNotFoundError("no config here")

    monkeypatch.setattr(wg, "run_doctor", boom)
    assert main(["doctor"]) == 1
    assert "no config here" in capsys.readouterr().err


# ---- jobs / stats --------------------------------------------------------------------


def test_jobs_without_database(tmp_path: Path, capsys) -> None:
    cfg, data = _config(tmp_path)
    assert main(["jobs", "list", "--config", str(cfg)]) == 0
    assert f"no database at {data / 'workgraph.sqlite3'}" in capsys.readouterr().out


def test_stats_purge_tool_call_log(tmp_path: Path, capsys) -> None:
    cfg, data = _config(tmp_path)
    assert main(["stats", "--purge", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "purged 0 tool_call_log row(s)" in out
    assert "resolved jobs" not in out
    assert (data / "workgraph.sqlite3").is_file()


# ---- setup ---------------------------------------------------------------------------


def _darwin(monkeypatch, data: Path) -> list[tuple]:
    calls: list[tuple] = []
    monkeypatch.setattr(
        wg, "get_platform", lambda: types.SimpleNamespace(name="darwin")
    )
    monkeypatch.setattr(wg, "resolve_self_update_source", lambda: "git+https://x")
    monkeypatch.setattr(
        wg,
        "provision_daemon_config",
        lambda cfg, *, platform, self_update_source: (
            calls.append(("provision", self_update_source)) or ("CFG", data / "c.toml")
        ),
    )
    monkeypatch.setattr(
        wg,
        "install_launch_agent",
        lambda c, *, config_path, load, label: calls.append(("install", load)),
    )
    monkeypatch.setattr(wg, "start_daemon", lambda label: calls.append(("start",)))
    monkeypatch.setattr(
        wg,
        "install_update_checker_launch_agent",
        lambda *, platform, label, load: calls.append(("update-agent", label, load)),
    )
    monkeypatch.setattr(wg, "resolve_data_dir", lambda c, p: data)
    return calls


def test_setup_success(monkeypatch, tmp_path: Path, capsys) -> None:
    _, data = _config(tmp_path)
    calls = _darwin(monkeypatch, data)
    monkeypatch.setattr(
        wg, "_wait_daemon_responsive", lambda d, *, config_path, label: _status(d)
    )
    assert main(["setup"]) == 0
    out = capsys.readouterr().out
    assert calls == [
        ("provision", "git+https://x"),
        ("install", False),
        ("start",),
        ("update-agent", "com.workgraph.update.pytest", True),
    ]
    assert f"data_dir={data}" in out
    assert "update_checker_label=com.workgraph.update.pytest" in out
    assert "workgraph is set up" in out


def test_setup_not_responsive_warns(monkeypatch, tmp_path: Path, capsys) -> None:
    _, data = _config(tmp_path)
    _darwin(monkeypatch, data)
    monkeypatch.setattr(
        wg,
        "_wait_daemon_responsive",
        lambda d, *, config_path, label: _status(d, DaemonState.NOT_RUNNING, False),
    )
    assert main(["setup"]) == 1
    assert "did not report running+responsive" in capsys.readouterr().err


def test_wait_daemon_responsive_polls_until_running(
    monkeypatch, tmp_path: Path
) -> None:
    seq = [
        _status(tmp_path, DaemonState.NOT_RUNNING, False),
        _status(tmp_path, DaemonState.RUNNING, False),
        _status(tmp_path, DaemonState.RUNNING, True),
    ]
    sleeps: list[float] = []
    monkeypatch.setattr(wg, "probe_status", lambda d, config_path, label: seq.pop(0))
    monkeypatch.setattr(wg.time, "sleep", lambda s: sleeps.append(s))
    got = wg._wait_daemon_responsive(tmp_path, config_path=None, label="l", poll=0.01)
    assert got.responsive is True
    assert sleeps == [0.01, 0.01]


def test_wait_daemon_responsive_times_out(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        wg,
        "probe_status",
        lambda d, config_path, label: _status(d, DaemonState.STALE, False),
    )
    got = wg._wait_daemon_responsive(tmp_path, config_path=None, label="l", timeout=0)
    assert got.state == DaemonState.STALE


# ---- reindex -------------------------------------------------------------------------


def test_active_repo_paths_never_raises(monkeypatch, capsys) -> None:
    def boom(c, p):
        raise RuntimeError("bad data dir")

    monkeypatch.setattr(wg, "resolve_data_dir", boom)
    assert wg._active_repo_paths(object()) == []
    assert "reindex: could not list repos: bad data dir" in capsys.readouterr().err


def test_run_reindex_counts_failures(monkeypatch, capsys) -> None:
    repos = [Path("/r/a"), Path("/r/b")]
    monkeypatch.setattr(wg, "_active_repo_paths", lambda c: repos)

    def fake_reindex(tool, paths, *, on_result):
        out = [
            ReindexResult(tool, paths[0], True, ""),
            ReindexResult(tool, paths[1], False, "timeout"),
        ]
        for r in out:
            on_result(r)
        return out

    monkeypatch.setattr(wg, "reindex_repos", fake_reindex)
    assert wg._run_reindex(object(), ["codegraph", "graphify"]) == 2
    out = capsys.readouterr().out
    assert "reindex: 2 active repos; tools=['codegraph', 'graphify']" in out
    assert "  codegraph /r/a: ok" in out
    assert "  graphify /r/b: FAILED timeout" in out
    assert "reindex codegraph: ok=1 failed=1" in out


def test_cmd_reindex_already_running(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(wg, "running_reindex_pid", lambda d: 999)
    assert main(["reindex", "--config", str(cfg)]) == 0
    assert "already running (pid 999); exiting" in capsys.readouterr().out


def test_cmd_reindex_writes_and_removes_pidfile(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    monkeypatch.setattr(wg, "running_reindex_pid", lambda d: None)
    seen: dict = {}

    def fake_run(config, tools):
        pid_path = wg.reindex_pid_path(data)
        seen["pid"] = pid_path.read_text(encoding="utf-8").strip()
        seen["tools"] = tools
        return 1

    monkeypatch.setattr(wg, "_run_reindex", fake_run)
    rc = main(["reindex", "--tools", "codegraph", "--config", str(cfg)])
    assert rc == 1
    assert seen == {"pid": str(os.getpid()), "tools": ["codegraph"]}
    assert not wg.reindex_pid_path(data).exists()


def test_cmd_reindex_keeps_foreign_pidfile(monkeypatch, tmp_path: Path) -> None:
    cfg, data = _config(tmp_path)
    monkeypatch.setattr(wg, "running_reindex_pid", lambda d: None)

    def fake_run(config, tools):
        wg.reindex_pid_path(data).write_text("1\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(wg, "_run_reindex", fake_run)
    assert main(["reindex", "--config", str(cfg)]) == 0
    assert wg.reindex_pid_path(data).read_text(encoding="utf-8") == "1\n"


def _fake_platform(tmp_path: Path) -> types.SimpleNamespace:
    paths = types.SimpleNamespace(log_dir=tmp_path / "logs")
    return types.SimpleNamespace(name="darwin", default_paths=lambda: paths)


def test_background_reindex_skips_when_running(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setattr(wg, "get_platform", lambda: _fake_platform(tmp_path))
    monkeypatch.setattr(wg, "resolve_data_dir", lambda c, p: tmp_path)
    monkeypatch.setattr(wg, "running_reindex_pid", lambda d: 77)
    spawned: list = []
    monkeypatch.setattr(
        wg, "spawn_background_reindex", lambda *a, **k: spawned.append(a)
    )
    wg._start_background_reindex(object(), ["codegraph"], None)
    assert "already running (pid 77); not starting another" in capsys.readouterr().out
    assert spawned == []


def test_background_reindex_spawn_error(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setattr(wg, "get_platform", lambda: _fake_platform(tmp_path))
    monkeypatch.setattr(wg, "resolve_data_dir", lambda c, p: tmp_path)
    monkeypatch.setattr(wg, "running_reindex_pid", lambda d: None)

    def boom(tools, *, log_path, config_path):
        raise OSError("fork failed")

    monkeypatch.setattr(wg, "spawn_background_reindex", boom)
    wg._start_background_reindex(object(), ["graphify"], None)
    assert "could not start background job: fork failed" in capsys.readouterr().err


# ---- update --------------------------------------------------------------------------


def test_update_skips_self_update_when_local_build_is_newer(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(daemon_mod, "ensure_tool_path", lambda: "")
    monkeypatch.setattr(daemon_mod, "local_install_is_newer", lambda: "3 commits ahead")

    def must_not_run(**k):
        raise AssertionError("self-update must be skipped")

    monkeypatch.setattr(wg, "check_and_apply_self_update", must_not_run)
    monkeypatch.setattr(
        wg,
        "update_external_tools",
        lambda: [ExternalToolUpdateResult("codegraph", True, "up to date", "1", "1")],
    )
    hub: list[bool] = []
    monkeypatch.setattr(wg, "_update_agent_hub", lambda: hub.append(True))
    assert main(["update", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "updated=False" in out
    assert "self-update skipped: 3 commits ahead" in out
    assert "codegraph: ok=True version=1->1 up to date" in out
    assert hub == [True]


def test_update_force_reindex_foreground(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(daemon_mod, "ensure_tool_path", lambda: "")
    monkeypatch.setattr(daemon_mod, "local_install_is_newer", lambda: None)
    monkeypatch.setattr(
        wg,
        "check_and_apply_self_update",
        lambda **k: SelfUpdateResult(False, "1.0", None, "install failed"),
    )
    monkeypatch.setattr(
        wg,
        "update_external_tools",
        lambda: [ExternalToolUpdateResult("graphify", False, "offline")],
    )
    ran: list[list[str]] = []
    monkeypatch.setattr(wg, "_run_reindex", lambda c, tools: ran.append(tools) or 0)
    monkeypatch.setattr(wg, "_update_agent_hub", lambda: None)
    rc = main(["update", "--force-reindex", "--foreground", "--config", str(cfg)])
    assert rc == 1  # self-update check could not confirm a version
    out = capsys.readouterr().out
    assert "new_version=-" in out
    assert "graphify: ok=False version=-->- offline" in out
    assert ran == [["graphify"]]


def test_update_agent_hub_swallows_errors(monkeypatch, capsys) -> None:
    import workgraph.agents.mcp_update as mu

    def boom(ctx):
        raise RuntimeError("npm missing")

    monkeypatch.setattr(mu, "update_mcp_packages", boom)
    wg._update_agent_hub()
    assert "agent hub: skipped (npm missing)" in capsys.readouterr().out


def test_cmd_daemon_dispatches_through_shared_table(monkeypatch, capsys) -> None:
    seen: list[str] = []
    monkeypatch.setattr(wg, "start_daemon", lambda label: seen.append(label))
    monkeypatch.setenv("WORKGRAPH_LAUNCH_AGENT_LABEL", "com.test.iso")
    assert wg._cmd_daemon(argparse.Namespace(daemon_command="start")) == 0
    assert seen == ["com.test.iso"]
    assert "started" in capsys.readouterr().out


def test_backup_database_copies_consistent_snapshot(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    db.close()
    out = wg.backup_database(data, now=0)
    assert out is not None and out.is_file()
    assert out.parent.name.startswith("data-uninstall-backup-")
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    assert wg.backup_database(tmp_path / "empty") is None
