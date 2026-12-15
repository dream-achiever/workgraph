# SPDX-License-Identifier: Apache-2.0
"""Hub backup: git helpers, run, status/health, restore, schedule, prune, CLI.

Every remote is a local bare repo under tmp_path; launchd is never called.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import backup as bk
from workgraph.agents.context import SyncContext

EMPTY_FILTER: dict[str, list[str]] = {
    "content_patterns": [],
    "doc_terms": [],
    "name_terms": [],
    "allow_names": [],
}


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    _write(paths.agents_dir / "AGENTS.md", "# Rules\n\nBe kind.\n")
    _write(paths.agents_dir / "chains.json", json.dumps({"chains": {"a": ["b"]}}))
    _write(bk.filter_path(paths), json.dumps(EMPTY_FILTER))
    return paths


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    _git("init", "-q", "--bare", "-b", "main", str(bare))
    return bare


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    bk.add_backup_parser(parser.add_subparsers(dest="agents_command"))
    return parser


def _cli(paths: HubPaths, *argv: str) -> int:
    return bk.cmd_backup(_parser().parse_args(["backup", *argv]), paths)


# ---- git helpers ----------------------------------------------------------------
def test_git_failure_names_the_command(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match=r"^git status: "):
        bk._git(tmp_path / "not-a-repo", "status")


def test_unpushed_commits_without_commits(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    _git("init", "-q", "-b", "main", str(repo))
    assert bk.unpushed_commits(repo) is None
    _write(repo / "f", "x")
    _git("add", "f", cwd=repo)
    _git("commit", "-q", "-m", "c", cwd=repo)
    assert bk.unpushed_commits(repo) == 1  # no origin branch: every commit counts


def test_init_refuses_blank_remote_and_foreign_folder(
    hub: HubPaths, tmp_path: Path, remote: Path
) -> None:
    with pytest.raises(ValueError, match="--remote is required"):
        bk.init_backup(hub, "  ")
    busy = _write(tmp_path / "busy" / "file.txt", "mine").parent
    with pytest.raises(ValueError, match="exists and is not a git checkout"):
        bk.init_backup(hub, str(remote), busy)


def test_init_reuses_checkout_and_keeps_include(
    hub: HubPaths, tmp_path: Path, remote: Path
) -> None:
    note = bk.init_backup(hub, str(tmp_path / "missing.git"), include=(".mcp/lib",))
    assert note.startswith("could not clone (")
    assert "create it yourself before the first push" in note
    checkout = hub.home / ".agents-backup"
    assert (checkout / ".git").is_dir()
    note = bk.init_backup(hub, str(remote), include=("extra",))
    assert note == f"reusing {checkout}; origin set to the given remote"
    config = bk.load_config(hub)
    assert config is not None and config.remote == str(remote)
    assert config.include == (".mcp/lib", "extra")
    url = _git("-C", str(checkout), "remote", "get-url", "origin").strip()
    assert url == str(remote)


# ---- run ------------------------------------------------------------------------
def test_run_needs_init_and_a_checkout(hub: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="backup is not set up"):
        bk.run_backup(hub)
    bk.save_config(hub, bk.BackupConfig("r", tmp_path / "gone"))
    with pytest.raises(ValueError, match="is not a git checkout"):
        bk.run_backup(hub)


def test_run_refuses_while_another_runs(hub: HubPaths, remote: Path) -> None:
    bk.init_backup(hub, str(remote), hub.home / "co")
    with open(hub.agents_dir / ".backup.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="another backup run is in progress"):
            bk.run_backup(hub)


def test_git_error_is_saved_and_reported(
    hub: HubPaths, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bk.init_backup(hub, str(remote), hub.home / "co")
    real = bk._git

    def broken(checkout: Path, *args: str, **kw: Any) -> Any:
        if args and args[0] == "add":
            raise RuntimeError("git add: index.lock exists")
        return real(checkout, *args, **kw)

    monkeypatch.setattr(bk, "_git", broken)
    with pytest.raises(RuntimeError, match=r"index\.lock"):
        bk.run_backup(hub)
    state = bk.load_state(hub)
    assert state["last_result"] == "git-error"
    assert "last hub backup failed in git: git add: index.lock exists" in (
        bk.backup_health(hub)
    )


# ---- status and health ----------------------------------------------------------
def test_age_hours_bad_stamps() -> None:
    assert bk._age_hours(None) is None
    assert bk._age_hours("yesterday") is None


def test_status_with_config_and_checkout(hub: HubPaths, remote: Path) -> None:
    bk.init_backup(hub, str(remote), hub.home / "co")
    status = bk.backup_status(hub)
    assert status["configured"] and status["filter"]
    assert status["remote"] == str(remote)
    assert status["checkout"] == str(hub.home / "co")
    assert status["unpushed"] is None  # nothing committed yet
    bk.save_config(hub, bk.BackupConfig(str(remote), hub.home / "elsewhere"))
    assert "unpushed" not in bk.backup_status(hub)


def test_health_lines(hub: HubPaths, remote: Path) -> None:
    bk.init_backup(hub, str(remote), hub.home / "co")
    bk.filter_path(hub).unlink()
    lines = bk.backup_health(hub)
    assert lines[0].startswith("backup filter ") and "is missing" in lines[0]
    assert "hub backup never ran: `workgraph agents backup run`" in lines
    bk._save_state(hub, last_run="2000-01-01T00:00:00", last_result="blocked",
                   blocked_files=2)  # fmt: skip
    lines = bk.backup_health(hub)
    assert any("BLOCKED by the secret scan (2 file(s))" in ln for ln in lines)
    assert "last successful backup push: never" in lines


# ---- restore --------------------------------------------------------------------
def test_deep_merge_scalars_replace() -> None:
    assert bk.deep_merge(1, 2) == 2
    assert bk.deep_merge({"a": 1}, [1]) == [1]


def test_plan_restore_needs_home(hub: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="has no home/ folder"):
        bk.plan_restore(hub, tmp_path / "not-a-checkout")


def test_plan_and_apply_restore_edges(hub: HubPaths, tmp_path: Path) -> None:
    src = tmp_path / "co"
    home = src / "home"
    _write(home / ".agents/AGENTS.md", "# Rules\n\nBe kind.\n")  # identical
    _write(home / ".agents/backup.json", "{}")  # NEVER restored
    _write(home / ".mcp/bin/tool", "#!/bin/sh\nnew\n")
    _write(home / ".agents/hub.json", json.dumps({"a": 1}))
    _write(home / "escape/x.md", "# x\n")
    (home / ".agents/link.md").symlink_to(home / ".agents/AGENTS.md")
    _write(hub.mcp_dir / "bin/tool", "#!/bin/sh\nold\n")
    _write(hub.agents_dir / "hub.json", "{broken local")
    outside = tmp_path / "outside"
    outside.mkdir()
    (hub.home / "escape").symlink_to(outside)

    steps = bk.plan_restore(hub, src)
    actions = {s.rel: s.action for s in steps}
    assert actions == {".agents/hub.json": "merge", ".mcp/bin/tool": "replace"}

    ctx = bk.apply_restore(hub, steps)
    assert (hub.mcp_dir / "bin/tool").read_text().endswith("new\n")
    # A local file that is not JSON is backed up, then replaced.
    assert json.loads((hub.agents_dir / "hub.json").read_text()) == {"a": 1}
    saved = ctx.backup_root / str((hub.agents_dir / "hub.json").resolve()).lstrip("/")
    assert saved.read_text() == "{broken local"
    assert not (outside / "x.md").exists()
    for sub in ("skills", "lessons", "todo", "memory", "pending", "worklog"):
        assert (hub.agents_dir / sub).is_dir()


def test_secret_references_and_checklist_without_manifest(
    hub: HubPaths, tmp_path: Path
) -> None:
    assert bk._secret_references(hub) == []
    _write(hub.registry, "{broken")
    assert bk._secret_references(hub) == []
    _write(
        hub.registry,
        json.dumps(
            {
                "servers": {
                    "a": {"env_from": {"X": "keychain:a/me", "N": 3}},
                    "b": {"env_from": {"Y": {"from": "cmd:op/read item"}}},
                    "c": "not a dict",
                }
            }
        ),
    )
    assert bk._secret_references(hub) == ["cmd:op", "keychain:a/me"]
    ctx = SyncContext(hub)
    lines = bk.restore_checklist(hub, tmp_path / "no-manifest", ctx)
    text = "\n".join(lines)
    assert "workgraph ? is installed" in text
    assert "installer-owned skills: none" in text
    assert "MCP node packages: none" in text
    assert "linked skills to re-clone: none" in text
    assert "cmd:op, keychain:a/me" in text


# ---- schedule -------------------------------------------------------------------
@pytest.fixture
def fake_launchd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, list[Any]]:
    from workgraph import daemon, platform

    calls: dict[str, list[Any]] = {"bootout": [], "bootstrap": []}
    monkeypatch.setattr(
        daemon, "_launchctl_bootout", lambda *, label: calls["bootout"].append(label)
    )
    monkeypatch.setattr(
        daemon,
        "_launchctl_bootstrap",
        lambda plist, *, label: calls["bootstrap"].append((plist, label)),
    )
    monkeypatch.setattr(daemon, "launch_agent_loaded", lambda *, label: False)
    logs = tmp_path / "logs"
    fake = SimpleNamespace(
        name="darwin", default_paths=lambda: SimpleNamespace(log_dir=logs)
    )
    monkeypatch.setattr(platform, "get_platform", lambda: fake)
    return calls


def test_schedule_install_status_uninstall(
    hub: HubPaths,
    fake_launchd: dict[str, list[Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli(hub, "schedule", "install") == 0
    out = capsys.readouterr().out
    assert out.startswith(f"installed {bk.BACKUP_LABEL} (")
    plist = hub.home / "Library/LaunchAgents" / f"{bk.BACKUP_LABEL}.plist"
    assert plist.is_file() and bk.BACKUP_LABEL in plist.read_text()
    assert fake_launchd["bootstrap"] == [(plist, bk.BACKUP_LABEL)]

    assert _cli(hub, "schedule", "status") == 0
    assert json.loads(capsys.readouterr().out) == {"installed": True, "loaded": False}

    assert _cli(hub, "schedule", "uninstall") == 0
    assert capsys.readouterr().out.strip() == f"removed {bk.BACKUP_LABEL}"
    assert not plist.exists()
    assert _cli(hub, "schedule", "uninstall") == 0
    assert capsys.readouterr().out.strip() == f"not installed: {bk.BACKUP_LABEL}"
    assert fake_launchd["bootout"] == [bk.BACKUP_LABEL] * 3


def test_schedule_install_is_macos_only(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph import platform

    monkeypatch.setattr(platform, "get_platform", lambda: SimpleNamespace(name="linux"))
    assert _cli(hub, "schedule", "install") == 1
    assert "backup schedule is macOS-only" in capsys.readouterr().err


def test_schedule_print_uninstall(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(hub, "schedule", "uninstall", "--print") == 0
    assert capsys.readouterr().out == "workgraph agents backup schedule uninstall\n"


# ---- retention ------------------------------------------------------------------
def test_parse_entry_impossible_date(tmp_path: Path) -> None:
    assert bk.parse_entry(tmp_path / "20261399-999999") is None


def test_prune_cli(hub: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert bk.prune_plan(hub) == ([], [])
    root = hub.backups_dir
    for stamp in ("20200101-000000", "20200102-000000", "20200103-000000"):
        _write(root / stamp / "f", "x")
    _write(root / "servers.json.20200101-000000.bak", "x")
    assert _cli(hub, "prune", "--keep", "0") == 1
    assert "--keep must be at least 1" in capsys.readouterr().err

    assert _cli(hub, "prune", "--keep", "1", "--days", "1") == 0
    out = capsys.readouterr().out
    assert out.count("delete  ") == 2
    assert "2 to delete, 2 kept" in out and "Dry run: add --yes" in out
    assert (root / "20200101-000000").exists()

    assert _cli(hub, "prune", "--keep", "1", "--days", "1", "--yes") == 0
    assert "deleted 2" in capsys.readouterr().out
    assert sorted(p.name for p in root.iterdir()) == [
        "20200103-000000",
        "servers.json.20200101-000000.bak",
    ]
    assert _cli(hub, "prune", "--keep", "1", "--days", "1", "--yes") == 0
    out = capsys.readouterr().out
    assert "0 to delete" in out and "deleted" not in out


# ---- CLI: init, run, status, restore ---------------------------------------------
def test_cli_init_run_status_restore(
    hub: HubPaths,
    remote: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout = hub.home / "co"
    assert _cli(hub, "init", "--remote", str(remote), "--checkout", str(checkout),
                "--include", ".mcp/lib") == 0  # fmt: skip
    out = capsys.readouterr().out
    assert "next: `workgraph agents backup run --dry-run`" in out

    assert _cli(hub, "run", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "  + ~/.agents/AGENTS.md" in out and "dry run: " in out

    assert _cli(hub, "run") == 0
    out = capsys.readouterr().out
    assert out.startswith("backup: ") and "changes committed, pushed" in out
    assert _cli(hub, "run", "--quiet") == 0
    assert capsys.readouterr().out == ""

    assert _cli(hub, "status") == 0
    out = capsys.readouterr().out
    status = json.loads(out[: out.rindex("}") + 1])
    assert status["last_result"] == "no-change" and status["unpushed"] == 0

    new = HubPaths(tmp_path / "laptop2")
    bk.save_config(new, bk.BackupConfig(str(remote), checkout))
    assert _cli(new, "restore") == 0
    out = capsys.readouterr().out
    assert "create        ~/.agents/AGENTS.md" in out
    assert "Dry run: add --apply" in out
    assert not (new.agents_dir / "AGENTS.md").exists()
    assert _cli(new, "restore", "--from", str(checkout), "--apply") == 0
    out = capsys.readouterr().out
    assert "Applying." in out and "Next steps, in this order:" in out
    assert (new.agents_dir / "AGENTS.md").read_text().startswith("# Rules")


def test_cli_restore_without_config(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(hub, "restore") == 1
    assert "no backup configured; pass --from PATH" in capsys.readouterr().err


def test_push_failed_offline_is_run_again_later(hub: HubPaths) -> None:
    from workgraph import featurelog

    dns = "ssh: Could not resolve hostname github.com: nodename nor servname provided"
    assert bk._push_failed_exit(hub, dns) == featurelog.LATER_EXIT
    assert bk._push_failed_exit(hub, "remote: Permission denied") == 1


def test_cli_run_blocked_and_push_failure(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bk.init_backup(hub, str(tmp_path / "nowhere.git"), hub.home / "co")
    assert _cli(hub, "run") == 1
    assert "committed locally, push failed" in capsys.readouterr().err
    assert _cli(hub, "run", "--no-push") == 0
    assert "committed-not-pushed" in capsys.readouterr().out

    _write(hub.agents_dir / "hub.json", json.dumps({"k": "ghp_" + "a" * 36}))
    assert _cli(hub, "run") == 2
    err = capsys.readouterr().err
    assert "BLOCKED, nothing committed: 1 file(s)" in err
    assert bk.load_state(hub)["last_result"] == "blocked"


def test_cli_missing_filter_exits_2(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    bk.filter_path(hub).unlink()
    assert _cli(hub, "run", "--dry-run") == 2
    assert capsys.readouterr().err.startswith("agents backup: ")
