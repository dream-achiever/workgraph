# SPDX-License-Identifier: Apache-2.0
"""Project agent files (``agents/projects.py``): team profiles, workspace
roots, hiding, hooks, skill approval, the index and re-hide. git is a
scripted runner given to ``SyncContext``; no real repo command runs."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import projects as pj
from workgraph.agents.context import HubPaths, SyncContext


class Git:
    """Answers ``git -C repo <args>`` from a table; unknown commands succeed
    with empty output."""

    def __init__(self, table: dict[tuple[str, ...], Any] | None = None) -> None:
        self.table = dict(table or {})
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        args = tuple(argv[3:])
        self.calls.append(args)
        got = self.table.get(args, "")
        if isinstance(got, tuple):
            rc, out, err = got
        else:
            rc, out, err = 0, got, ""
        return subprocess.CompletedProcess(argv, rc, out, err)


def _ctx(tmp_path: Path, git: Git | None = None, dry: bool = False) -> SyncContext:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    return SyncContext(paths, dry_run=dry, run=git or Git())


def _repo(root: Path, name: str) -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    return repo


def test_find_repos_and_resolve_repo(tmp_path: Path) -> None:
    roots = tmp_path / "code"
    a = _repo(roots, "a")
    _repo(roots, "old.broken-bak")
    (roots / "plain").mkdir()
    assert list(pj.find_repos([str(roots), str(tmp_path / "none")])) == [a]
    ctx = _ctx(tmp_path)
    pj.save_project_config(ctx, pj.ProjectConfig(roots=[str(roots)]))
    assert pj.resolve_repo(ctx, Path("a")) == a.resolve()
    assert pj.resolve_repo(ctx, Path("zzz")) == Path("zzz").resolve()
    assert pj.resolve_repo(ctx, a) == a.resolve()


def test_team_profile_and_mcp_reading(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    (repo / ".workgraph").mkdir(parents=True)
    assert pj._team_profile_servers(tmp_path / "none") == {}
    prof = repo / pj.TEAM_PROFILE
    prof.write_text("not = [toml")
    assert pj._team_profile_servers(repo) == {}
    prof.write_text('servers = "x"\n')
    assert pj._team_profile_servers(repo) == {}
    prof.write_text(
        '[servers.db]\ncommand = "db-mcp"\n[servers.web]\nurl = "http://x"\n'
        "[servers.bad]\nother = 1\n"
    )
    assert set(pj._team_profile_servers(repo)) == {"db", "web"}
    assert pj._read_mcp("[1]") == {}
    assert pj._read_mcp("nope") == {}
    assert pj._read_mcp('{"servers": []}') == {}
    assert pj._read_mcp('{"servers": {"a": {}}}') == {"a": {}}


def test_workspace_root_files_move_centrally(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    root = tmp_path / "My Work"
    (root / ".cursor").mkdir(parents=True)
    (root / "CLAUDE.md").write_text("rules")
    (root / ".mcp.json").write_text('{"mcpServers": {"ws": {"command": "x"}}}')
    (root / "AGENTS.md").mkdir()  # a folder with the name is left alone
    result = pj.ProjectSyncResult()
    cfg = pj.ProjectConfig(roots=[str(root), str(tmp_path / "missing")])
    pj._move_workspace_root_files(ctx, cfg, result)
    store = ctx.paths.projects_dir / "_workspace-My-Work" / "files"
    assert (store / "CLAUDE.md").read_text() == "rules"
    assert not (root / "CLAUDE.md").exists()
    assert result.servers["ws"][0] == "workspace My Work"


def test_hide_tracked_and_hooks(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "r")
    git = Git(
        {
            ("config", "--get", "core.sparseCheckout"): "true\n",
            ("sparse-checkout", "list"): "/*\n!/CLAUDE.md\n",
            ("sparse-checkout", "set", "--no-cone", "/*", "!/AGENTS.md",
             "!/CLAUDE.md"): (1, "", "sparse error"),
            ("rev-parse", "--git-common-dir"): ".git\n",
        }
    )  # fmt: skip
    ctx = _ctx(tmp_path, git)
    pj._hide_tracked(ctx, repo, ["CLAUDE.md"])  # unchanged: nothing to do
    assert not any(c[:2] == ("sparse-checkout", "set") for c in git.calls)
    pj._hide_tracked(ctx, repo, ["AGENTS.md"])
    assert any("sparse-checkout failed in r: sparse error" in w for w in ctx.warnings)
    dry = _ctx(tmp_path, git, dry=True)
    git.calls.clear()
    pj._hide_tracked(dry, repo, ["X.md"])
    assert not any(c[:2] == ("sparse-checkout", "set") for c in git.calls)

    cfg = pj.ProjectConfig(git_hooks=False)
    pj._install_hooks(ctx, repo, cfg, "wg sync")
    assert not (repo / ".git" / "hooks").exists()
    cfg.git_hooks = True
    git.table[("config", "--get", "core.hooksPath")] = ".githooks\n"
    pj._install_hooks(ctx, repo, cfg, "wg sync")
    assert not (repo / ".git" / "hooks").exists()  # team-tracked hooks win
    del git.table[("config", "--get", "core.hooksPath")]
    hooks = repo / ".git" / "hooks"
    hooks.mkdir()
    (hooks / "post-merge").write_text("#!/bin/sh\necho mine\n")
    pj._install_hooks(ctx, repo, cfg, "wg sync")
    assert (hooks / "post-merge").read_text() == "#!/bin/sh\necho mine\n"
    assert pj.HOOK_TAG in (hooks / "post-checkout").read_text()
    assert any("existing post-merge hook left untouched" in m for m in ctx.lines)
    pj._install_hooks(ctx, repo, cfg, "wg sync")  # ours already: kept quietly


def test_drop_stale_merge(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    repo = tmp_path / "r"
    out = tmp_path / "AGENTS.md"
    pj._drop_stale_merge(ctx, repo, out)  # nothing there
    out.write_text("# hand written\n")
    pj._drop_stale_merge(ctx, repo, out)
    assert out.exists()
    out.write_text("# Project instructions: r\n...")
    pj._drop_stale_merge(_ctx(tmp_path, dry=True), repo, out)
    assert out.exists()
    pj._drop_stale_merge(ctx, repo, out)
    assert not out.exists()
    assert any("removed (nothing left to merge)" in c for c in ctx.changes)


def test_stage_and_approve_skills(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    repo = tmp_path / "proj"
    store = ctx.paths.projects_dir / "proj"
    files = {"SKILL.md": "# s\n", "ref/a.md": "a"}
    pj._stage_skills(ctx, repo, store, {"s": files})
    pending = store / pj.SKILLS_PENDING / "s"
    assert (pending / "ref" / "a.md").read_text() == "a"
    assert pj.pending_skills(ctx) == ["proj/s"]
    ctx.warnings.clear()
    pj._stage_skills(ctx, repo, store, {"s": files})  # unchanged: no new warning
    assert ctx.warnings == []
    pj._stage_skills(ctx, repo, store, {"s": {**files, "SKILL.md": "# v2\n"}})
    assert (pending / "SKILL.md").read_text() == "# v2\n"
    pj._stage_skills(_ctx(tmp_path, dry=True), repo, store, {"t": files})
    assert not (store / pj.SKILLS_PENDING / "t").exists()

    with pytest.raises(ValueError, match="expected <repo>/<skill>"):
        pj.approve_skill(ctx, "/s")
    with pytest.raises(ValueError, match="no pending skill"):
        pj.approve_skill(ctx, "proj/none")
    (pending / "SKILL.md").write_text("edited")
    with pytest.raises(ValueError, match="edited after staging"):
        pj.approve_skill(ctx, "proj/s")
    (pending / "SKILL.md").write_text("# v2\n")
    digest = pj.approve_skill(ctx, "proj/s")
    installed = ctx.paths.skills_dir / "s"
    assert (installed / "SKILL.md").read_text() == "# v2\n"
    assert "approved" in (installed / ".managed-from").read_text()
    assert json.loads((store / pj.SKILLS_APPROVED).read_text())["s"] == digest

    # approved content installs on the next sync and clears a stale stage
    stale = store / pj.SKILLS_PENDING / "s"
    stale.mkdir(parents=True)
    pj._stage_skills(ctx, repo, store, {"s": {**files, "SKILL.md": "# v2\n"}})
    assert not stale.exists()
    (store / pj.SKILLS_APPROVED).write_text("[]")
    assert pj._approvals(store) == {}
    assert pj.pending_skills(_ctx(tmp_path / "other")) == []


def test_merge_skill_dirs_prefers_real_skill_over_pointer() -> None:
    real = {"SKILL.md": "---\nname: s\n---\nreal body\n", "references/a.md": "a"}
    pointer = {
        "SKILL.md": "---\nname: s\n---\nRead `.claude/skills/s/SKILL.md` first.\n"
    }
    # pointers listed before and after the real folder (source order) both lose
    dirs = {
        ".agents/skills/": pointer,
        ".claude/skills/": real,
        ".github/skills/": pointer,
    }
    assert pj._merge_skill_dirs("s", dirs) == real
    # a pointer to a folder that is not in the repo is kept: nothing better exists
    assert pj._merge_skill_dirs("s", {".agents/skills/": pointer}) == pointer
    assert (
        pj._merge_skill_dirs(
            "s", {".agents/skills/": pointer, ".github/skills/": pointer}
        )
        == pointer
    )


def test_merge_skill_dirs_without_pointers_merges_in_source_order() -> None:
    first = {"SKILL.md": "one\n", "a.md": "a"}
    second = {"SKILL.md": "two\n", "b.md": "b"}
    merged = pj._merge_skill_dirs(
        "s", {".github/skills/": first, ".claude/skills/": second}
    )
    assert merged == {
        "SKILL.md": "two\n",
        "a.md": "a",
        "b.md": "b",
    }  # last copy wins, as before


def test_link_skill_sources(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src = tmp_path / "skills"
    for name in ("one", "two", "three", "nope"):
        (src / name).mkdir(parents=True)
    for name in ("one", "two", "three"):
        (src / name / "SKILL.md").write_text("x")
    ctx.paths.skills_dir.mkdir(parents=True, exist_ok=True)
    (ctx.paths.skills_dir / "two").mkdir()  # a real central skill: kept
    (ctx.paths.skills_dir / "three").symlink_to(tmp_path)  # a stale link: replaced
    cfg = pj.ProjectConfig(skill_sources=[f"{src}/*", str(tmp_path / "missing")])
    pj._link_skill_sources(ctx, cfg)
    assert (ctx.paths.skills_dir / "one").resolve() == (src / "one").resolve()
    assert (ctx.paths.skills_dir / "three").resolve() == (src / "three").resolve()
    assert not (ctx.paths.skills_dir / "two").is_symlink()
    assert any("skill two already exists centrally" in w for w in ctx.warnings)
    ctx.changes.clear()
    pj._link_skill_sources(ctx, cfg)  # already linked: no change
    assert ctx.changes == []
    pj._link_skill_sources(_ctx(tmp_path / "dry", dry=True), cfg)


def test_write_index(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    repo = tmp_path / "r"
    pj._write_index(ctx, [(repo, tmp_path / "out.md")])  # no AGENTS.md: nothing
    agents = ctx.paths.instructions
    agents.parent.mkdir(parents=True, exist_ok=True)
    agents.write_text("# Global\n")
    pj._write_index(ctx, [(repo, tmp_path / "out.md")])
    first = agents.read_text()
    assert pj.IDX_START in first and "| `r` |" in first
    pj._write_index(ctx, [(tmp_path / "s", tmp_path / "o2.md")])
    second = agents.read_text()
    assert second.count(pj.IDX_START) == 1 and "| `s` |" in second
    assert "| `r` |" not in second


def test_write_index_compact_lists_names_not_rows(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    agents = ctx.paths.instructions
    agents.parent.mkdir(parents=True, exist_ok=True)
    agents.write_text("# Global\n")
    store = ctx.paths.projects_dir
    index = [
        (tmp_path / "b-repo", store / "b-repo" / "AGENTS.md"),
        (tmp_path / "a-repo", store / "a-repo" / "AGENTS.md"),
    ]
    pj._write_index(ctx, index, style="compact")
    text = agents.read_text()
    assert text.count(pj.IDX_START) == 1 and pj.IDX_END in text
    assert "| Repo | Path |" not in text and "| `a-repo` |" not in text
    assert f"`{store}/<repo>/AGENTS.md`" in text
    assert "`a-repo`, `b-repo`" in text  # sorted, one line
    assert "**Redirect rule.**" in text  # same instructions as the table style


def test_write_index_compact_names_odd_paths(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    agents = ctx.paths.instructions
    agents.parent.mkdir(parents=True, exist_ok=True)
    agents.write_text("# Global\n")
    odd = tmp_path / "elsewhere" / "AGENTS.md"
    pj._write_index(ctx, [(tmp_path / "x", odd)], style="compact")
    assert f"`x` → `{odd}`" in agents.read_text()


def test_write_index_switches_style_in_place(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    agents = ctx.paths.instructions
    agents.parent.mkdir(parents=True, exist_ok=True)
    agents.write_text("# Global\n\ntail\n")
    index = [(tmp_path / "r", ctx.paths.projects_dir / "r" / "AGENTS.md")]
    pj._write_index(ctx, index)
    pj._write_index(ctx, index, style="compact")
    text = agents.read_text()
    assert text.count(pj.IDX_START) == 1 and "| `r` |" not in text
    pj._write_index(ctx, index)  # back to the default table
    assert "| `r` |" in agents.read_text()


def test_project_config_index_style_round_trip() -> None:
    assert pj.ProjectConfig().index_style == "table"
    # old config files stay as they are
    assert "index_style" not in pj.ProjectConfig().to_mapping()
    cfg = pj.ProjectConfig.from_mapping({"roots": [], "index_style": "compact"})
    assert cfg.index_style == "compact" and "index_style" not in cfg.extra
    assert cfg.to_mapping()["index_style"] == "compact"


def _rehide_git(since: str = "abc", **over: Any) -> Git:
    table: dict[tuple[str, ...], Any] = {
        ("cat-file", "-t", since): "commit\n",
        ("diff", "--name-only", since, "HEAD"): "CLAUDE.md\nsrc/a.py\n",
        ("diff", "--name-only", "HEAD"): "",
        ("rev-parse", "--abbrev-ref", "@{u}"): "origin/main\n",
        ("log", "-1", "--format=%H", f"{since}..HEAD", "--", "CLAUDE.md"): "def\n",
        ("merge-base", "--is-ancestor", "def", "@{u}"): "",
        ("rev-parse", "HEAD"): "head123\n",
    }
    for key, value in over.items():
        table[tuple(key.split("|"))] = value
    return Git(table)


def test_rehide_status_reasons(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    keep = list(pj.DEFAULT_KEEP_GLOBS)
    ctx = _ctx(tmp_path, _rehide_git())
    assert pj.rehide_status(ctx, repo, "", keep) == (False, "no unhide baseline commit")
    assert pj.rehide_status(ctx, repo, "abc", keep) == (
        True,
        "agent files committed and pushed (CLAUDE.md)",
    )
    git = _rehide_git(**{"diff|--name-only|abc|HEAD": "src/a.py\n"})
    assert pj.rehide_status(_ctx(tmp_path, git), repo, "abc", keep)[1] == (
        "no agent-file commit since unhide"
    )
    git = _rehide_git(**{"diff|--name-only|HEAD": "AGENTS.md\n"})
    assert (
        "uncommitted agent-file edits: AGENTS.md"
        in pj.rehide_status(_ctx(tmp_path, git), repo, "abc", keep)[1]
    )
    git = _rehide_git(**{"rev-parse|--abbrev-ref|@{u}": (128, "", "no upstream")})
    assert pj.rehide_status(_ctx(tmp_path, git), repo, "abc", keep)[1] == (
        "branch has no upstream to push to"
    )
    git = _rehide_git(**{"merge-base|--is-ancestor|def|@{u}": (1, "", "")})
    assert pj.rehide_status(_ctx(tmp_path, git), repo, "abc", keep)[1] == (
        "agent-file commit not pushed to origin/main"
    )


def test_auto_rehide_hide_and_unhide(tmp_path: Path) -> None:
    roots = tmp_path / "code"
    repo = _repo(roots, "r").resolve()
    gone = roots / "gone"
    git = _rehide_git()
    ctx = _ctx(tmp_path, git)
    cfg = pj.ProjectConfig(roots=[str(roots)], unhidden_repos=[str(repo), str(gone)])
    pj._auto_rehide(ctx, cfg)  # no baseline yet: start counting from HEAD
    assert cfg.extra["unhidden_at"][str(repo)] == "head123"
    cfg.extra["unhidden_at"][str(repo)] = "abc"
    pj._auto_rehide(ctx, cfg)
    assert cfg.unhidden_repos == [str(gone)]
    assert any("re-hid r" in c for c in ctx.changes)
    cfg.extra = {"unhidden_at": "broken"}
    cfg.unhidden_repos = [str(repo)]
    git.table[("diff", "--name-only", "HEAD")] = "CLAUDE.md\n"
    git.table[("rev-parse", "HEAD")] = (1, "", "")
    pj._auto_rehide(ctx, cfg)  # no HEAD: no baseline written
    assert cfg.extra["unhidden_at"] == {}
    pj._auto_rehide(ctx, pj.ProjectConfig())

    with pytest.raises(ValueError, match="not a git repo"):
        pj.unhide_project(ctx, tmp_path / "plain")
    git.table[("config", "--get", "core.sparseCheckout")] = "true\n"
    git.table[("sparse-checkout", "disable")] = (1, "", "locked index")
    with pytest.raises(RuntimeError, match="sparse-checkout disable failed"):
        pj.unhide_project(ctx, repo)
    git.table[("sparse-checkout", "disable")] = ""
    git.table[("rev-parse", "--git-common-dir")] = str(repo / ".git") + "\n"
    git.table[("rev-parse", "HEAD")] = "h1\n"
    store = ctx.paths.projects_dir / "r" / "files"
    (store / ".cursor").mkdir(parents=True)
    (store / "CLAUDE.md").write_text("mine")
    (store / "CLAUDE.md.20260101.bak").write_text("old")
    (repo / "AGENTS.md").write_text("present")
    (store / "AGENTS.md").write_text("central")
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "post-merge").write_text(f"x {pj.HOOK_TAG}\n")
    (hooks / "post-checkout").write_text("someone else's\n")
    done = pj.unhide_project(ctx, repo)
    assert "tracked agent files restored" in done
    assert "1 local-only agent file(s) copied back" in done
    assert "removed post-merge hook" in done
    assert (repo / "CLAUDE.md").read_text() == "mine"
    assert (repo / "AGENTS.md").read_text() == "present"
    assert (hooks / "post-checkout").exists()
    saved = pj.load_project_config(ctx)
    assert str(repo) in saved.unhidden_repos
    assert saved.extra["unhidden_at"][str(repo)] == "h1"
    pj.unhide_project(ctx, repo)  # twice: listed once
    assert pj.load_project_config(ctx).unhidden_repos.count(str(repo)) == 1

    assert pj.hide_project(ctx, repo) == [
        "will be hidden again on the next `workgraph agents sync`"
    ]
    assert pj.hide_project(ctx, repo) == ["already hidden (not in unhidden_repos)"]
    pj.save_project_config(ctx, pj.ProjectConfig(roots=[str(roots)]))
    assert pj.hidden_repos(ctx) == [repo]


def test_sync_projects_without_roots_and_with_unhidden(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert pj.sync_projects(ctx, hook_command="x").index == []
    roots = tmp_path / "code"
    repo = _repo(roots, "r")
    (repo / "CLAUDE.md").write_text("local rules")
    pj.save_project_config(
        ctx, pj.ProjectConfig(roots=[str(roots)], unhidden_repos=[str(repo)])
    )
    pj.sync_projects(ctx, hook_command="x")
    assert (repo / "CLAUDE.md").exists()  # unhidden: left alone


def test_stored_files_of_deleted_repo_folders_are_not_merged(tmp_path: Path) -> None:
    """A local-only file whose repo folder was deleted (old build copies) stays
    in the central store but no longer reaches the merged project file."""
    ctx = _ctx(tmp_path)
    roots = tmp_path / "code"
    repo = _repo(roots, "r")
    (repo / "kept").mkdir()
    store = ctx.paths.projects_dir / "r" / "files"
    for rel, body in {
        "AGENTS.md": "root rule",
        "kept/AGENTS.md": "kept rule",
        ".builds/eu/AGENTS.md": "stale rule",
    }.items():
        (store / rel).parent.mkdir(parents=True, exist_ok=True)
        (store / rel).write_text(body)
    pj.save_project_config(ctx, pj.ProjectConfig(roots=[str(roots)]))
    pj.sync_projects(ctx, hook_command="x")
    merged = (ctx.paths.projects_dir / "r" / "AGENTS.md").read_text()
    assert "root rule" in merged and "kept rule" in merged
    assert "stale rule" not in merged and ".builds/eu" not in merged
    assert (store / ".builds/eu/AGENTS.md").is_file()  # never deleted


def test_stale_store_file_rules() -> None:
    repo = Path("/nonexistent-repo")
    assert not pj._stale_store_file(repo, "AGENTS.md")  # repo root: never stale
    assert not pj._stale_store_file(repo, ".kiro/settings/mcp.json")  # MCP config
    assert not pj._stale_store_file(repo, ".claude/skills/x/SKILL.md")  # skills
    assert pj._stale_store_file(repo, ".builds/eu/AGENTS.md")


def test_write_index_adds_always_notes_only_when_present(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    agents = ctx.paths.instructions
    agents.parent.mkdir(parents=True, exist_ok=True)
    agents.write_text("# Global\n")
    repo, other = tmp_path / "r", tmp_path / "s"
    pj._write_index(ctx, [(repo, tmp_path / "o.md"), (other, tmp_path / "o2.md")])
    before = agents.read_text()
    assert "Always, inside these repos" not in before  # no note: block as before
    note = ctx.paths.projects_dir / "r" / pj.ALWAYS_FILE
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("Incident -> skill omdr-oadr-triage,\n orchestrator first.\n")
    pj._write_index(ctx, [(repo, tmp_path / "o.md"), (other, tmp_path / "o2.md")])
    after = agents.read_text()
    assert "- `r`: Incident -> skill omdr-oadr-triage, orchestrator first." in after
    assert "- `s`:" not in after and after.count(pj.IDX_START) == 1
    note.write_text("x" * (pj.ALWAYS_MAX + 1))
    pj._write_index(ctx, [(repo, tmp_path / "o.md")])
    assert any("over" in w for w in ctx.warnings)
