# SPDX-License-Identifier: Apache-2.0
"""Hub backup, restore and retention (product plan C1)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import backup as bk

EMPTY_FILTER = {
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
    a = paths.agents_dir
    _write(a / "AGENTS.md", "# Rules\n\nBe kind.\n")
    _write(a / "guides" / "intro.md", "# Intro\n\nHello.\n")
    _write(a / "chains.json", json.dumps({"chains": {"fix": ["a", "b"]}}))
    _write(a / "lessons" / "ledger.json", json.dumps({"lessons": {}}))
    _write(a / "todo" / "queue.json", json.dumps({"items": {}}))
    _write(a / "skills" / "mine" / "SKILL.md", "---\nname: mine\n---\n# Mine\n\nx\n")
    _write(a / "skills" / "mine" / "run.sh", "#!/bin/sh\necho hi\n")
    (a / "skills" / "mine" / "run.sh").chmod(0o755)
    _write(a / "skills" / "graphify" / "SKILL.md", "# graphify\n\nx\n")
    _write(a / "skills" / "browse" / "SKILL.md", "description: Browse. (gstack)\n")
    _write(a / "skills" / "find-skills" / "SKILL.md", "# find\n\nx\n")
    _write(
        a / ".skill-lock.json",
        json.dumps({"skills": {"find-skills": {"skillFolderHash": "abc123"}}}),
    )
    elsewhere = _write(tmp_path / "repo" / "skill" / "SKILL.md", "# linked\n\nx\n")
    (a / "skills" / "linked").symlink_to(elsewhere.parent)
    _write(a / "memory" / "home" / "pref.md", "Use uv.\n")
    _write(
        a / "memory" / "home" / "MEMORY.md",
        "# Memory\n\n- [Prefs](pref.md) uv\n",
    )
    _write(a / "worklog" / "proj" / "1.json", json.dumps({"id": 1}))
    _write(a / "worklog" / "proj" / "OPEN.md", "generated\n")
    _write(a / "hub.json", json.dumps({"clients": ["claude"]}))
    _write(
        paths.registry,
        json.dumps(
            {
                "servers": {
                    "db": {
                        "command": "x",
                        "env_from": {"PW": "keychain:db/me"},
                    }
                }
            }
        ),
    )
    _write(paths.mcp_dir / "bin" / "launch", "#!/bin/sh\nexec x\n")
    _write(paths.mcp_dir / "sync.log", "noise\n")
    _write(paths.backups_dir / "20260101-000000" / "f", "old")
    _write(
        paths.mcp_dir / "node" / "package.json",
        json.dumps({"dependencies": {"@x/server": "^1.0.0"}}),
    )
    _write(
        paths.mcp_dir / "node" / "package-lock.json",
        json.dumps({"packages": {"node_modules/@x/server": {"version": "1.2.3"}}}),
    )
    _write(bk.filter_path(paths), json.dumps(EMPTY_FILTER))
    return paths


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    _git("init", "-q", "--bare", "-b", "main", str(bare))
    return bare


def _init(hub: HubPaths, remote: Path) -> Path:
    bk.init_backup(hub, str(remote), hub.home / "backup")
    return hub.home / "backup"


def _remote_commits(remote: Path) -> int:
    out = subprocess.run(
        ["git", "--git-dir", str(remote), "rev-list", "--count", "main"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return int(out) if out.isdigit() else 0


# ---- export selection ---------------------------------------------------------
def test_export_selects_portable_core(hub: HubPaths, tmp_path: Path) -> None:
    out = tmp_path / "stage"
    ex, manifest = bk.build_export(hub, bk.load_filter(hub), out, None)
    got = set(ex.included)
    assert {
        ".agents/AGENTS.md",
        ".agents/guides/intro.md",
        ".agents/chains.json",
        ".agents/lessons/ledger.json",
        ".agents/todo/queue.json",
        ".agents/skills/mine/SKILL.md",
        ".agents/skills/mine/run.sh",
        ".agents/memory/home/pref.md",
        ".agents/memory/home/MEMORY.md",
        ".agents/worklog/proj/1.json",
        ".agents/hub.json",
        ".mcp/servers.json",
        ".mcp/bin/launch",
    } <= got
    # never: filter, logs, backups, installer-owned or linked skills, OPEN.md
    assert not any(
        p.startswith(
            (
                ".agents/skills/graphify",
                ".agents/skills/browse",
                ".agents/skills/find-skills",
                ".agents/skills/linked",
                ".mcp/backups",
                ".mcp/node",
            )
        )
        for p in got
    )
    assert ".agents/backup-filter.json" not in got
    assert ".mcp/sync.log" not in got
    assert ".agents/worklog/proj/OPEN.md" not in got
    assert os.access(out / "home/.agents/skills/mine/run.sh", os.X_OK)
    left = manifest["left_out"]
    owners = {
        d["skill"]: (d["owner"], d["version"]) for d in left["installer_owned_skills"]
    }
    assert owners == {
        "browse": ("gstack", ""),
        "find-skills": ("skills.sh", "abc123"),
        "graphify": ("graphify", ""),
    }
    assert left["linked_skills"] == ["linked"]
    assert left["node_packages"] == {"@x/server": "1.2.3"}


def test_include_and_exclude_overrides(hub: HubPaths, tmp_path: Path) -> None:
    _write(hub.home / ".claude" / "CLAUDE.md", "# Claude\n\nhi\n")
    config = bk.BackupConfig(
        remote="x",
        checkout=tmp_path / "co",
        include=(".claude/CLAUDE.md",),
        exclude=(".agents/guides",),
    )
    ex, _ = bk.build_export(hub, bk.load_filter(hub), tmp_path / "s", config)
    assert ".claude/CLAUDE.md" in ex.included
    assert ".agents/guides/intro.md" not in ex.included


def test_included_json_and_markdown_get_their_content_filter(
    hub: HubPaths, tmp_path: Path
) -> None:
    """An included settings file keeps its clean entries; filtered ones go."""
    _write(
        hub.home / ".claude" / "settings.json",
        json.dumps({"hooks": ["ok-hook.sh", "acme-trigger.sh"], "theme": "dark"}),
    )
    _write(hub.home / ".claude" / "CLAUDE.md", "# C\n\n## Acme\n\nx\n\n## Keep\n\ny\n")
    config = bk.BackupConfig(
        remote="x",
        checkout=tmp_path / "co",
        include=(".claude/settings.json", ".claude/CLAUDE.md"),
    )
    rules = bk.Filter.from_data({"doc_terms": ["acme"]})
    ex, _ = bk.build_export(hub, rules, tmp_path / "s", config)
    assert ".claude/settings.json" in ex.included
    out = json.loads(
        (tmp_path / "s" / "home" / ".claude" / "settings.json").read_text()
    )
    assert out == {"hooks": ["ok-hook.sh"], "theme": "dark"}
    md = (tmp_path / "s" / "home" / ".claude" / "CLAUDE.md").read_text()
    assert "## Keep" in md and "Acme" not in md


def test_init_include_adds_paths_and_keeps_earlier_ones(
    hub: HubPaths, tmp_path: Path
) -> None:
    co = tmp_path / "co"
    bk.init_backup(hub, str(tmp_path / "none.git"), co, (".mcp/lib",))
    bk.init_backup(hub, str(tmp_path / "none.git"), co, (".claude/settings.json",))
    config = bk.load_config(hub)
    assert config is not None
    assert config.include == (".mcp/lib", ".claude/settings.json")


# ---- filter -------------------------------------------------------------------
def test_soft_term_drops_section_and_keeps_headings_consistent() -> None:
    rules = bk.Filter.from_data({"doc_terms": ["Acme"]})
    text = (
        "# Guide\n\nGeneral intro.\n\n"
        "## Acme deploys\n\nStep one.\n\n### Detail\n\nMore.\n\n"
        "## Tools\n\n- uv is fine\n- the Acme VPN client\n\n"
        "## Only Acme\n\n"
        "## Empty after filter\n\nAcme only paragraph.\n\n"
        "## End\n\nBye.\n"
    )
    out, dropped = bk.filter_markdown(text, rules)
    assert "Acme" not in out
    assert "Step one" not in out and "### Detail" not in out  # whole section
    assert "## Tools" in out and "- uv is fine" in out
    assert "## Empty after filter" not in out  # heading with nothing left
    assert out.startswith("# Guide") and "## End\n\nBye." in out
    assert dropped >= 4


def test_hard_pattern_drops_file_and_json_entries(
    hub: HubPaths, tmp_path: Path
) -> None:
    _write(
        bk.filter_path(hub),
        json.dumps(
            {
                **EMPTY_FILTER,
                "content_patterns": [r"corp\.example"],
                "name_terms": ["acme"],
                "allow_names": ["acme-ok.md"],
            }
        ),
    )
    _write(hub.agents_dir / "guides" / "hosts.md", "# Hosts\n\ndb.corp.example\n")
    _write(hub.agents_dir / "guides" / "acme-notes.md", "# Notes\n\nx\n")
    _write(hub.agents_dir / "guides" / "acme-ok.md", "# Ok\n\nx\n")
    _write(
        hub.registry,
        json.dumps({"servers": {"a": {"url": "https://corp.example"}, "b": {}}}),
    )
    out = tmp_path / "s"
    ex, _ = bk.build_export(hub, bk.load_filter(hub), out, None)
    assert ".agents/guides/hosts.md" not in ex.included
    assert ".agents/guides/acme-notes.md" not in ex.included
    assert ".agents/guides/acme-ok.md" in ex.included
    servers = json.loads((out / "home/.mcp/servers.json").read_text())["servers"]
    assert servers == {"a": {}, "b": {}}


def test_soft_term_in_skill_script_keeps_whole_skill_home(
    hub: HubPaths, tmp_path: Path
) -> None:
    _write(bk.filter_path(hub), json.dumps({**EMPTY_FILTER, "doc_terms": ["acme"]}))
    _write(hub.skills_dir / "mine" / "run.sh", "#!/bin/sh\ncurl acme\n")
    _write(hub.skills_dir / "doc" / "SKILL.md", "# Doc\n\nok\n\n## Acme\n\nsecret\n")
    ex, _ = bk.build_export(hub, bk.load_filter(hub), tmp_path / "s", None)
    assert not any(p.startswith(".agents/skills/mine") for p in ex.included)
    assert ".agents/skills/doc/SKILL.md" in ex.included
    text = (tmp_path / "s/home/.agents/skills/doc/SKILL.md").read_text()
    assert "Acme" not in text and "ok" in text


def test_memory_index_is_rebuilt_from_kept_facts(hub: HubPaths, tmp_path: Path) -> None:
    _write(bk.filter_path(hub), json.dumps({**EMPTY_FILTER, "doc_terms": ["acme"]}))
    _write(hub.agents_dir / "memory/home/work.md", "Acme deploys on Fridays.\n")
    _write(
        hub.agents_dir / "memory/home/MEMORY.md",
        "# Memory\n\n- [Prefs](pref.md) uv\n- [Work](work.md) fridays\n",
    )
    out = tmp_path / "s"
    bk.build_export(hub, bk.load_filter(hub), out, None)
    index = (out / "home/.agents/memory/home/MEMORY.md").read_text()
    assert "pref.md" in index and "work.md" not in index
    assert not (out / "home/.agents/memory/home/work.md").exists()


def test_missing_filter_fails_closed(hub: HubPaths, remote: Path) -> None:
    _init(hub, remote)
    bk.filter_path(hub).unlink()
    with pytest.raises(bk.FilterMissingError, match="create an empty"):
        bk.run_backup(hub)
    args = argparse.Namespace(
        backup_command="run", no_push=False, dry_run=True, quiet=False
    )
    assert bk.cmd_backup(args, hub) == 2
    assert _remote_commits(remote) == 0


# ---- run: commit, push, rescan ------------------------------------------------
def test_run_commits_pushes_and_skips_unchanged(hub: HubPaths, remote: Path) -> None:
    checkout = _init(hub, remote)
    first = bk.run_backup(hub)
    assert first.status == "pushed" and first.committed
    assert _remote_commits(remote) == 1
    assert (checkout / "home/.agents/AGENTS.md").is_file()
    assert (checkout / "manifest.json").is_file()
    assert not (checkout / "home/.agents/backup-filter.json").exists()

    second = bk.run_backup(hub)  # manifest "generated" must not count
    assert second.status == "no-change" and not second.committed
    assert _remote_commits(remote) == 1

    (hub.agents_dir / "guides" / "intro.md").unlink()  # deletions reach the backup
    third = bk.run_backup(hub)
    assert third.committed and _remote_commits(remote) == 2
    assert not (checkout / "home/.agents/guides/intro.md").exists()
    state = bk.load_state(hub)
    assert state["last_result"] == "pushed" and state["last_push"]
    assert bk.backup_health(hub) == []


def test_secret_rescan_blocks_commit(hub: HubPaths, remote: Path) -> None:
    checkout = _init(hub, remote)
    _write(
        hub.agents_dir / "guides" / "oops.md",
        "# Oops\n\ntoken ghp_abcdefghijklmnopqrstuvwxyz0123\n",
    )
    _write(
        hub.registry,
        json.dumps({"servers": {"db": {"env": {"DB_PASSWORD": "hunter2!x"}}}}),
    )
    result = bk.run_backup(hub)
    assert result.status == "blocked"
    blocked = dict(result.blocked)
    assert "home/.agents/guides/oops.md" in blocked
    assert any("DB_PASSWORD" in h for h in blocked["home/.mcp/servers.json"])
    assert _remote_commits(remote) == 0
    assert not (checkout / "home").exists()  # nothing reached the checkout
    report = bk.report_path(hub).read_text()
    assert "BLOCKED" in report and "oops.md" in report
    assert "ghp_" not in report and "hunter2" not in report
    assert any("BLOCKED" in line for line in bk.backup_health(hub))


def test_skills_trash_is_never_copied_and_never_blocks(
    hub: HubPaths, remote: Path
) -> None:
    # 2026-12-15: an installer's deleted-skill bin (skills/.trash/<id>/...) held a
    # third-party script with a secret-looking line and blocked every backup.
    _init(hub, remote)
    _write(
        hub.agents_dir / "skills" / ".trash" / "123-abc" / "old" / "SKILL.md",
        "---\nname: old\n---\n# Old\n\nx\n",
    )
    _write(
        hub.agents_dir / "skills" / ".trash" / "123-abc" / "old" / "boot.py",
        # built from parts so this file has no home path (test_repo_hygiene)
        'DEFAULT_TOKEN_FILE = "/ho' + 'me/claude/.config/emul/.session_token_cache"\n',
    )
    result = bk.run_backup(hub)
    assert result.status != "blocked"
    assert not any(".trash" in rel for rel, _ in result.blocked)
    assert _remote_commits(remote) == 1


def test_push_failure_leaves_commit_local(hub: HubPaths, tmp_path: Path) -> None:
    missing = tmp_path / "nowhere.git"
    bk.init_backup(hub, str(missing), hub.home / "backup")
    assert not missing.exists()  # init never creates a remote
    result = bk.run_backup(hub)
    assert result.committed and result.status == "committed-not-pushed"
    assert bk.backup_status(hub)["unpushed"] == 1
    assert any("not pushed" in line for line in bk.backup_health(hub))
    no_push = bk.run_backup(hub, push=False)
    assert no_push.status == "committed-not-pushed" and not no_push.pushed


def test_dry_run_writes_no_checkout(hub: HubPaths, remote: Path) -> None:
    checkout = _init(hub, remote)
    result = bk.run_backup(hub, dry_run=True)
    assert result.status == "dry-run" and ".agents/AGENTS.md" in result.files
    assert not (checkout / "home").exists()
    assert _remote_commits(remote) == 0


def test_init_clones_existing_remote(hub: HubPaths, remote: Path) -> None:
    _init(hub, remote)
    bk.run_backup(hub)
    other = HubPaths(hub.home.parent / "other")
    other.agents_dir.mkdir(parents=True)
    note = bk.init_backup(other, str(remote), other.home / "co")
    assert "cloned" in note
    assert (other.home / "co/home/.agents/AGENTS.md").is_file()
    assert bk.load_config(other) == bk.BackupConfig(str(remote), other.home / "co")


# ---- restore ------------------------------------------------------------------
def test_restore_dry_run_then_apply_merges(hub: HubPaths, remote: Path) -> None:
    checkout = _init(hub, remote)
    bk.run_backup(hub)
    new = HubPaths(hub.home.parent / "laptop2")
    _write(new.agents_dir / "AGENTS.md", "# Local rules\n")
    _write(
        new.agents_dir / "chains.json",
        json.dumps({"chains": {"fix": ["b", "c"]}, "local": True}),
    )
    before = (new.agents_dir / "AGENTS.md").read_text()

    steps = bk.plan_restore(new, checkout)
    actions = {s.rel: s.action for s in steps}
    assert actions[".agents/AGENTS.md"] == "side-by-side"
    assert actions[".agents/chains.json"] == "merge"
    assert actions[".mcp/servers.json"] == "create"
    assert not (new.registry).exists()  # dry run wrote nothing

    ctx = bk.apply_restore(new, steps)
    assert (new.agents_dir / "AGENTS.md").read_text() == before
    assert (new.agents_dir / "AGENTS.md.restored").read_text().startswith("# Rules")
    chains = json.loads((new.agents_dir / "chains.json").read_text())
    assert chains == {"chains": {"fix": ["b", "c", "a"]}, "local": True}
    assert new.registry.is_file()
    backed = ctx.backup_root / str((new.agents_dir / "chains.json").resolve()).lstrip(
        "/"
    )
    assert json.loads(backed.read_text())["local"] is True
    lines = "\n".join(bk.restore_checklist(new, checkout, ctx))
    assert "keychain:db/me" in lines
    assert "@x/server@1.2.3" in lines
    assert "find-skills" in lines and "linked" in lines


def test_deep_merge_lists_and_objects() -> None:
    base = {"a": [1, 2], "b": {"x": 1}, "keep": 1}
    assert bk.deep_merge(base, {"a": [2, 3], "b": {"y": 2}}) == {
        "a": [1, 2, 3],
        "b": {"x": 1, "y": 2},
        "keep": 1,
    }


# ---- schedule -----------------------------------------------------------------
def test_schedule_plist_runs_hourly_on_the_calendar(
    hub: HubPaths, tmp_path: Path
) -> None:
    """StartInterval counts awake time only: a laptop that slept overnight went 16 h
    without a backup. A calendar slot missed in sleep runs at the next wake."""
    text = bk.render_schedule_plist(hub, tmp_path / "logs")
    assert bk.BACKUP_LABEL in text
    assert "<key>StartCalendarInterval</key>" in text and "<key>Minute</key>" in text
    assert "<key>StartInterval</key>" not in text and "RunAtLoad" in text
    assert "<string>backup</string>" in text and "<string>--quiet</string>" in text


def test_schedule_print_installs_nothing(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    args = argparse.Namespace(
        backup_command="schedule", action="install", print_only=True
    )
    assert bk.cmd_backup(args, hub) == 0
    assert "workgraph agents backup schedule install" in capsys.readouterr().out
    assert not (hub.home / "Library").exists()


# ---- retention ----------------------------------------------------------------
def test_prune_keeps_newest_per_kind_and_recent(hub: HubPaths) -> None:
    root = hub.backups_dir
    for p in list(root.iterdir()):
        if p.is_dir():
            for f in p.iterdir():
                f.unlink()
            p.rmdir()
    now = datetime(2026, 11, 9, 12, 0, 0)

    def stamp(days: int) -> str:
        return (now - timedelta(days=days)).strftime("%Y%m%d-%H%M%S")

    for d in (1, 30, 40, 50):
        (root / stamp(d)).mkdir()
    for d in (2, 31, 41):
        epoch = int((now - timedelta(days=d)).timestamp())
        _write(root / f"Code-settings.json.{epoch}.bak", "x")
    _write(root / "README.md.pre-workgraph-agents", "x")  # no stamp: kept
    kept, delete = bk.prune_plan(hub, keep=2, days=14, now=now.timestamp())
    gone = {e.path.name for e in delete}
    assert gone == {
        stamp(40),
        stamp(50),
        f"Code-settings.json.{int((now - timedelta(days=41)).timestamp())}.bak",
    }
    assert {e.kind for e in kept} == {"sync", "Code-settings.json"}
    # recent entries are kept even beyond N
    kept1, delete1 = bk.prune_plan(hub, keep=1, days=14, now=now.timestamp())
    assert stamp(1) in {e.path.name for e in kept1}
    assert stamp(30) in {e.path.name for e in delete1}
    assert bk.apply_prune(delete) == 3
    assert (root / "README.md.pre-workgraph-agents").exists()
    assert not (root / stamp(50)).exists()


def test_parse_entry_kinds(tmp_path: Path) -> None:
    cases = {
        "20261108-155549-420087": "sync",
        "servers.json.20261108-204808.pre-prod": "servers.json",
        "servers.20261107212413.json": "servers",
        "cleanup-test-leak-20261106-212321": "cleanup-test-leak",
        "user-data-settings.json.1794075401.bak": "user-data-settings.json",
    }
    for name, kind in cases.items():
        entry = bk.parse_entry(tmp_path / name)
        assert entry is not None and entry.kind == kind, name
    assert bk.parse_entry(tmp_path / "README.md.pre-workgraph-agents") is None


def test_health_when_not_configured(hub: HubPaths) -> None:
    assert "not set up" in bk.backup_health(hub)[0]


def test_parser_registers_subcommands() -> None:
    parser = argparse.ArgumentParser()
    asub = parser.add_subparsers(dest="agents_command")
    bk.add_backup_parser(asub)
    args = parser.parse_args(["backup", "prune", "--keep", "5", "--yes"])
    assert (args.backup_command, args.keep, args.days, args.yes) == (
        "prune",
        5,
        14,
        True,
    )
    args = parser.parse_args(["backup", "run", "--quiet", "--no-push"])
    assert args.quiet and args.no_push and not args.dry_run


def test_stale_run_is_reported(hub: HubPaths, remote: Path) -> None:
    _init(hub, remote)
    bk.run_backup(hub)
    old = (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds")
    state = bk.load_state(hub)
    state["last_run"] = old
    bk.state_path(hub).write_text(json.dumps(state))
    assert any("ago" in line for line in bk.backup_health(hub))


def test_legacy_employer_filter_is_used(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    paths.agents_dir.mkdir(parents=True)
    assert bk.filter_path(paths).name == "backup-filter.json"
    (paths.agents_dir / "employer.json").write_text("{}")
    assert bk.filter_path(paths).name == "employer.json"
    (paths.agents_dir / "backup-filter.json").write_text("{}")
    assert bk.filter_path(paths).name == "backup-filter.json"


@pytest.mark.parametrize(
    ("name", "text", "hit"),
    [
        ("run.sh", 'FOO_TOKEN="abcd1234efgh5678"\n', True),
        ("run.sh", "export MY_API_KEY=abcd1234efgh5678\n", True),
        ("run.sh", 'MY_API_KEY="$(security find-generic-password -w)"\n', False),
        ("run.sh", "export DB_PASSWORD=$DB_PASSWORD_FROM_KEYCHAIN\n", False),
        (
            "call.py",
            'headers = {"Authorization": "Bearer abcdefghijklmnop123"}\n',
            True,
        ),
        ("notes.md", "Token: see the Keychain item for this server\n", False),
        ("notes.md", 'api_token = "abcd1234efgh5678"\n', True),
        # A regex source named *_TOKEN_* is code, not a secret.
        (
            "lib.js",
            "const PHASE_TOKEN_SOURCE = '\\\\d+[A-Za-z]?(?:\\\\.\\\\d+)*';\n",
            False,
        ),
        ("lib.py", 'ID_TOKEN_RE = "(?:[a-z]+)-\\\\w{4,}"\n', False),
        # ...but a real literal on the same kind of name still trips.
        ("lib.js", "const PHASE_TOKEN = 'abcd1234efgh5678';\n", True),
        # A printf/format template in a URL is not a credential.
        ("test.md", "printf 'mongodb+srv://%s:%s@host' u fake\n", False),
        ("test.md", "url = 'mongodb://{user}:{}@host'\n", False),
        ("test.md", "mongodb+srv://admin:hunter2pass@host\n", True),
    ],
)
def test_secret_rescan_rules(tmp_path: Path, name: str, text: str, hit: bool) -> None:
    path = tmp_path / name
    path.write_text(text)
    assert bool(bk.scan_file(path)) is hit


def test_json_filter_checks_numbers() -> None:
    rules = bk.Filter.from_data({"content_patterns": ["123456789012"]})
    out = bk.filter_json({"account": 123456789012, "ok": 1, "flag": True}, rules)
    assert out == {"ok": 1, "flag": True}


# ---- product plan v3 D4: whole-word terms and `backup check` -------------------
@pytest.mark.parametrize(
    ("term", "text", "hit"),
    [
        ("acme", "see acme-api", True),
        ("acme", "acmeApi and more", True),
        ("acme", "ACME42 ticket", True),
        ("acme", "acme_cfg", True),
        ("acme", "myAcme client", True),
        ("acme", "the acmeist", False),
        ("om", "commit often", False),
        ("om", "omnibus", False),
        ("dt", "width", False),
    ],
)
def test_terms_match_whole_word_parts(term: str, text: str, hit: bool) -> None:
    rules = bk.Filter.from_data({**EMPTY_FILTER, "doc_terms": [term]})
    assert rules.soft_hit(text) is hit


def test_substring_term_is_opt_in() -> None:
    rules = bk.Filter.from_data(
        {**EMPTY_FILTER, "doc_terms": [{"term": "acme", "substring": True}]}
    )
    assert rules.soft_hit("the acmeist")
    assert not bk.Filter.from_data({**EMPTY_FILTER, "doc_terms": ["acme"]}).soft_hit(
        "the acmeist"
    )


def test_name_terms_match_whole_parts_and_report_the_term() -> None:
    rules = bk.Filter.from_data(
        {**EMPTY_FILTER, "name_terms": ["om", {"term": "corp", "substring": True}]}
    )
    assert rules.name_term(".agents/guides/om-notes.md") == "om"
    assert rules.name_term(".agents/guides/commit.md") is None
    assert rules.name_term(".agents/guides/megacorp.md") == "corp"


def test_explain_names_term_and_line_never_the_text() -> None:
    rules = bk.Filter.from_data(
        {**EMPTY_FILTER, "doc_terms": ["acme"], "content_patterns": [r"s3cr3t-\d+"]}
    )
    hits = rules.explain("ok\nacme api\nkey s3cr3t-42\n")
    assert hits == [(2, "doc term 'acme'"), (3, "content_patterns[0]")]
    assert "s3cr3t" not in rules.first_hit("key s3cr3t-42")


def test_skip_reason_names_term_and_line(hub: HubPaths, tmp_path: Path) -> None:
    filt = {**EMPTY_FILTER, "doc_terms": ["acme"]}
    (hub.agents_dir / "backup-filter.json").write_text(json.dumps(filt))
    _write(hub.agents_dir / "hub.json", '{"a": 1}')
    _write(hub.home / ".mcp" / "bin" / "tool.sh", "#!/bin/sh\n# x\necho acme\n")
    ex, _ = bk.build_export(hub, bk.load_filter(hub), tmp_path / "out", None)
    reasons = dict(ex.excluded)
    assert reasons[".mcp/bin/tool.sh"] == (
        "filtered term outside Markdown (doc term 'acme', line 3)"
    )


def test_secret_rescan_reports_line(tmp_path: Path) -> None:
    text = '# x\n\nok\napi_token = "abcd1234efgh5678"\n'
    path = _write(tmp_path / "x.md", text)
    hits = bk.scan_file(path)
    assert hits and all("line 4" in h for h in hits)


def test_backup_check_reports_verdicts(hub: HubPaths, tmp_path: Path) -> None:
    filt = {**EMPTY_FILTER, "doc_terms": ["acme"], "name_terms": ["private"]}
    (hub.agents_dir / "backup-filter.json").write_text(json.dumps(filt))
    clean = _write(tmp_path / "c" / "clean.md", "# A\n\nfine\n")
    mixed = _write(tmp_path / "c" / "mixed.md", "# A\n\nfine\n\n## B\n\nacme here\n")
    script = _write(tmp_path / "c" / "run.sh", "echo acme\n")
    named = _write(tmp_path / "c" / "private-notes.md", "# A\n")
    results = {Path(r.path).name: r for r in bk.check_paths(hub, [tmp_path / "c"])}
    assert results[clean.name].verdict == "kept"
    assert results[mixed.name].verdict == "blocks dropped"
    assert results[mixed.name].hits == ["line 7: doc term 'acme'"]
    assert results[script.name].verdict == "left out"
    assert results[named.name].verdict == "left out"
    assert results[named.name].hits == ["name term 'private'"]


def test_backup_check_cli_exit_codes(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (hub.agents_dir / "backup-filter.json").write_text(
        json.dumps({**EMPTY_FILTER, "doc_terms": ["acme"]})
    )
    clean = _write(tmp_path / "clean.md", "# A\n\nfine\n")
    dirty = _write(tmp_path / "dirty.sh", "acme\n")
    ns = argparse.Namespace(backup_command="check", targets=[clean], json=True)
    assert bk.cmd_backup(ns, hub) == 0
    assert json.loads(capsys.readouterr().out)[0]["verdict"] == "kept"
    ns.targets = [clean, dirty]
    ns.json = False
    assert bk.cmd_backup(ns, hub) == 3
    assert "left out" in capsys.readouterr().out


def test_archived_skill_with_sample_key_is_left_out_not_blocking(
    hub: HubPaths, remote: Path
) -> None:
    """2026-11-24 to 2026-12-14: sample keys in retired third-party skills
    (``skills-archive``) blocked every backup run; now only those files stay home."""
    bk.init_backup(hub, str(remote), hub.home / "backup", (".agents/skills-archive",))
    arch = hub.agents_dir / "skills-archive" / "old-skill"
    _write(
        arch / "SKILL.md",
        "# Old\n\nexport API_KEY=sk-abcdefghijklmnopqrstuvwxyz012345\n",
    )
    _write(arch / "notes.md", "# Notes\n\nplain text\n")
    result = bk.run_backup(hub)
    assert result.status == "pushed"
    checkout = hub.home / "backup"
    assert not (checkout / "home/.agents/skills-archive/old-skill/SKILL.md").exists()
    assert (checkout / "home/.agents/skills-archive/old-skill/notes.md").is_file()
    report = bk.report_path(hub).read_text()
    assert "archived skill with a secret-looking value" in report
    assert "sk-abcdef" not in report


def test_secret_outside_the_archive_still_blocks(hub: HubPaths, remote: Path) -> None:
    bk.init_backup(hub, str(remote), hub.home / "backup", (".agents/skills-archive",))
    _write(hub.agents_dir / "skills-archive" / "x" / "SKILL.md", "# x\n\nok\n")
    _write(
        hub.agents_dir / "guides" / "oops.md",
        "# Oops\n\ntoken ghp_abcdefghijklmnopqrstuvwxyz0123\n",
    )
    result = bk.run_backup(hub)
    assert result.status == "blocked"
    assert "home/.agents/guides/oops.md" in dict(result.blocked)
    assert _remote_commits(remote) == 0


def test_worklog_note_starting_with_token_word_is_not_a_secret(
    hub: HubPaths, remote: Path
) -> None:
    _init(hub, remote)
    _write(
        hub.agents_dir / "worklog" / "proj" / "2.json",
        json.dumps({"done": [{"text": "Token refresh: signin.py reads the Keychain"}]}),
    )
    assert bk.run_backup(hub).status == "pushed"
