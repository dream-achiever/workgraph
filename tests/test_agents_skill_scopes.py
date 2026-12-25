# SPDX-License-Identifier: Apache-2.0
"""Skills scoped to some projects (``~/.agents/skill-scopes.json``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import skill_scopes as ss
from workgraph.agents.assets import sync_skills
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.doctor_skills import check_skills


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = HubPaths(tmp_path)
    for name in ("core", "acme-one", "acme-two"):
        d = paths.skills_dir / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: x\n---\n")
    return paths


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _scope(hub: HubPaths, projects: list[str]) -> None:
    ss.config_path(hub).write_text(
        json.dumps({"scopes": [{"skills": ["acme-*"], "projects": projects}]})
    )


def _names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()} if folder.is_dir() else set()


def test_without_scopes_every_client_links_the_central_folder(hub: HubPaths) -> None:
    sync_skills(SyncContext(hub))
    claude = hub.home / ".claude/skills"
    assert claude.resolve() == hub.skills_dir.resolve()
    assert not ss.global_dir(hub).exists()
    assert not ss.state_path(hub).exists()
    assert not hub.skill_store.exists()  # no scopes: the store never moves


def test_scoped_skills_leave_claude_global_list_and_reach_their_repo(
    hub: HubPaths,
) -> None:
    repo = _repo(hub.home / "work/acme")
    other = _repo(hub.home / "work/other")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))

    claude = hub.home / ".claude/skills"
    assert claude.resolve() == ss.global_dir(hub).resolve()
    assert _names(claude) == {"core"}
    # The store moved; ~/.agents/skills (read by Cursor, Codex, ...) is the view.
    assert hub.skills_dir == hub.skill_store
    assert _names(hub.agents_dir / "skills") == {"core"}
    assert (hub.home / ".cursor/skills").resolve() == ss.view_path(hub).resolve()
    assert _names(repo / ".agents/skills") == {"acme-one", "acme-two"}
    # The repo gets the scoped skills, excluded from git status.
    assert _names(repo / ".claude/skills") == {"acme-one", "acme-two"}
    assert (repo / ".claude/skills/acme-one/SKILL.md").is_file()
    exclude = (repo / ".git/info/exclude").read_text()
    assert exclude.splitlines().count("/.claude/skills/") == 1  # one line, folder
    assert "/.claude/skills/acme-one" not in exclude.splitlines()
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert status == ""
    assert not (other / ".claude").exists()
    # Central folder stays whole; doctor accepts the scoped link.
    assert _names(hub.skills_dir) >= {"core", "acme-one", "acme-two"}
    assert not [f for f in check_skills(hub) if "not linked" in f.message]


def test_dry_run_changes_nothing(hub: HubPaths) -> None:
    repo = _repo(hub.home / "work/acme")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))  # first real run links central
    (hub.home / ".claude/skills").unlink()
    (hub.home / ".claude/skills").symlink_to(hub.skills_dir)
    for p in (repo / ".claude/skills").iterdir():
        p.unlink()
    ctx = SyncContext(hub, dry_run=True)
    sync_skills(ctx)
    assert (hub.home / ".claude/skills").resolve() == hub.skills_dir.resolve()
    assert _names(repo / ".claude/skills") == set()
    assert ctx.changes


def test_removing_the_scope_restores_today(hub: HubPaths) -> None:
    repo = _repo(hub.home / "work/acme")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    ss.config_path(hub).unlink()
    sync_skills(SyncContext(hub))
    # The store stays moved; the view lists every skill again (today's list).
    assert _names(hub.home / ".claude/skills") >= {"core", "acme-one", "acme-two"}
    assert _names(hub.agents_dir / "skills") >= {"core", "acme-one", "acme-two"}
    assert not (repo / ".claude/skills").exists()
    assert not (repo / ".agents/skills").exists()
    assert _names(hub.skills_dir) >= {"core", "acme-one", "acme-two"}


def test_never_replaces_a_repo_own_or_tracked_skill(hub: HubPaths) -> None:
    repo = _repo(hub.home / "work/acme")
    own = repo / ".claude/skills/acme-one"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("team skill\n")
    tracked = repo / ".claude/skills/acme-two"
    tracked.mkdir(parents=True)
    (tracked / "SKILL.md").write_text("tracked\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    own_file = own / "SKILL.md"
    subprocess.run(
        ["git", "-C", str(repo), "rm", "-q", "--cached", str(own_file)], check=True
    )
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    assert own_file.read_text() == "team skill\n"
    assert not own.is_symlink() and not tracked.is_symlink()
    assert (tracked / "SKILL.md").read_text() == "tracked\n"


def test_a_skill_written_through_the_client_link_is_adopted(hub: HubPaths) -> None:
    _repo(hub.home / "work/acme")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    new = hub.home / ".claude/skills/fresh"  # e.g. an installer writing here
    new.mkdir()
    (new / "SKILL.md").write_text("---\nname: fresh\ndescription: y\n---\n")
    sync_skills(SyncContext(hub))
    assert (hub.skills_dir / "fresh/SKILL.md").is_file()
    assert (hub.home / ".claude/skills/fresh").is_symlink()


def test_skips_a_repo_whose_skills_folder_is_a_symlink(
    hub: HubPaths, tmp_path: Path
) -> None:
    repo = _repo(hub.home / "work/acme")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (repo / ".claude").symlink_to(outside)
    _scope(hub, ["~/work/acme"])
    ctx = SyncContext(hub)
    sync_skills(ctx)
    assert not any(outside.iterdir())
    assert any("symlink leads outside" in w for w in ctx.warnings)


def test_a_tracked_skills_folder_gets_one_exclude_line_per_link(hub: HubPaths) -> None:
    repo = _repo(hub.home / "work/acme")
    team = repo / ".claude/skills/team"
    team.mkdir(parents=True)
    (team / "SKILL.md").write_text("team\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    lines = (repo / ".git/info/exclude").read_text().splitlines()
    assert "/.claude/skills/" not in lines  # would hide the team's new skills
    assert "/.claude/skills/acme-one" in lines
    assert "/.claude/skills/acme-two" in lines
    sync_skills(SyncContext(hub))  # second run adds no duplicate lines
    again = (repo / ".git/info/exclude").read_text().splitlines()
    assert again.count("/.claude/skills/acme-one") == 1


def test_store_move_keeps_dot_and_installer_folders_in_the_view(hub: HubPaths) -> None:
    (hub.skills_dir / ".system/sys-skill").mkdir(parents=True)  # Codex writes here
    (hub.skills_dir / "synced/app-skill").mkdir(parents=True)  # Claude desktop app
    (hub.skills_dir / ".DS_Store").write_text("")
    _repo(hub.home / "work/acme")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    view = hub.agents_dir / "skills"
    assert _names(view) == {"core", ".system", "synced"}
    assert (view / ".system/sys-skill").is_dir()  # through the link, into the store
    assert (hub.skill_store / "acme-one/SKILL.md").is_file()


def test_a_client_without_project_skills_keeps_the_whole_store(hub: HubPaths) -> None:
    (hub.agents_dir / "clients.toml").write_text(
        '[clients.plain]\ninstalled = ".plain"\nskills = ".plain/skills"\n'
    )
    _repo(hub.home / "work/acme")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    plain = hub.home / ".plain/skills"
    assert plain.resolve() == hub.skill_store.resolve()
    assert _names(plain) >= {"core", "acme-one", "acme-two"}


def test_links_made_before_the_move_are_repointed_to_the_store(hub: HubPaths) -> None:
    repo = _repo(hub.home / "work/acme")
    old_link = repo / ".claude/skills/acme-one"
    old_link.parent.mkdir(parents=True)
    old_link.symlink_to(hub.agents_dir / "skills" / "acme-one")  # pre-move target
    ss.state_path(hub).write_text(json.dumps({"links": [str(old_link)]}))
    _scope(hub, ["~/work/acme"])
    ctx = SyncContext(hub)
    sync_skills(ctx)
    assert old_link.is_symlink()
    assert old_link.resolve() == (hub.skill_store / "acme-one").resolve()
    assert (old_link / "SKILL.md").is_file()
    assert any("re-pointed 1" in c for c in ctx.changes)


def test_a_newer_write_into_the_view_replaces_the_stored_copy(hub: HubPaths) -> None:
    _repo(hub.home / "work/acme")
    _scope(hub, ["~/work/acme"])
    sync_skills(SyncContext(hub))
    fresh = hub.agents_dir / "skills" / "acme-one"  # e.g. a generator's old path
    fresh.mkdir()
    (fresh / "SKILL.md").write_text("---\nname: acme-one\ndescription: new\n---\n")
    ctx = SyncContext(hub)
    sync_skills(ctx)
    assert "description: new" in (hub.skill_store / "acme-one/SKILL.md").read_text()
    assert not (hub.agents_dir / "skills" / "acme-one").exists()  # scoped: not listed
    archived = list(
        (hub.agents_dir / "skills-archive").glob("view-conflict-*/acme-one")
    )
    assert len(archived) == 1
    assert "description: x" in (archived[0] / "SKILL.md").read_text()
    assert any("replaces the stored copy" in w for w in ctx.warnings)


def test_a_broken_scopes_file_is_set_aside(hub: HubPaths) -> None:
    """ADR-0102: skill-scopes.json is read with state.read_json: a broken file
    means no scopes (as before) and is kept as ``.corrupt-<time>``."""
    p = ss.config_path(hub)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"scopes": [', encoding="utf-8")
    assert ss.load(hub) == []
    assert not p.exists()
    [kept] = p.parent.glob("skill-scopes.json.corrupt-*")
    assert kept.read_text(encoding="utf-8") == '{"scopes": ['
