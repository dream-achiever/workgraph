# SPDX-License-Identifier: Apache-2.0
"""Product plan v2 hub pieces: memory, restarts, review, session block, staged
MCP changes, run-and-paste steps, new doctor checks, the session hook."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from workgraph.agents import (
    doctor,
    hooks,
    mcp_stage,
    memory,
    restart,
    review,
    todo,
    worklog,
)
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.path_check import shadowed_commands


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    hub.mcp_dir.mkdir(parents=True)
    hub.registry.write_text(json.dumps({"servers": {"old": {"command": "x"}}}))
    return hub


# ---- B6.4 memory --------------------------------------------------------------
def test_memory_moves_and_links(paths: HubPaths) -> None:
    project = paths.home / ".claude/projects/-Users-me-dev-app"
    (project / "memory").mkdir(parents=True)
    (project / "memory/MEMORY.md").write_text("- fact\n")
    ctx = SyncContext(paths)
    memory.sync_memory(ctx)
    target = paths.agents_dir / "memory/Users-me-dev-app"
    assert (project / "memory").is_symlink()
    assert (target / "MEMORY.md").read_text() == "- fact\n"
    assert ctx.changes and ctx.changes[0].startswith("memory:")
    again = SyncContext(paths)
    memory.sync_memory(again)
    assert not again.changes  # idempotent


def test_memory_clash_keeps_both(paths: HubPaths) -> None:
    project = paths.home / ".claude/projects/-x-y"
    (project / "memory").mkdir(parents=True)
    (project / "memory/a.md").write_text("new\n")
    central = paths.agents_dir / "memory/x-y"
    central.mkdir(parents=True)
    (central / "a.md").write_text("old\n")
    memory.sync_memory(SyncContext(paths))
    assert (central / "a.md").read_text() == "old\n"
    assert (central / "a.from-claude.md").read_text() == "new\n"


def test_memory_dry_run_changes_nothing(paths: HubPaths) -> None:
    project = paths.home / ".claude/projects/-x-z"
    (project / "memory").mkdir(parents=True)
    ctx = SyncContext(paths, dry_run=True)
    memory.sync_memory(ctx)
    assert ctx.changes and not (project / "memory").is_symlink()


# ---- B3.6 restart tracker -----------------------------------------------------
def test_restart_pending_only_for_processes_older_than_the_change(
    paths: HubPaths,
) -> None:
    restart.record_changes(paths, ["cursor: +db", "claude: +db", "imported x"], now=100)
    procs = [
        (50.0, "/Applications/Cursor.app/Contents/MacOS/Cursor"),
        (150.0, "/usr/local/bin/claude --resume"),
    ]
    pending = restart.pending_restarts(paths, processes=lambda: procs)
    assert [c for c, _ in pending] == ["cursor"]
    # claude restarted after the change: forgotten
    assert "claude" not in json.loads(restart.state_path(paths).read_text())


def test_restart_closed_client_needs_nothing(paths: HubPaths) -> None:
    restart.record_changes(paths, ["vscode: +db"], now=100)
    assert restart.pending_restarts(paths, processes=lambda: [(1.0, "bash")]) == []


# ---- B3.1 staged MCP changes --------------------------------------------------
def test_stage_then_apply(paths: HubPaths) -> None:
    staged = mcp_stage.stage(
        paths, "add", "db-qa", {"command": "npx", "args": ["db"]}, agent="claude"
    )
    assert staged.is_file() and oct(staged.stat().st_mode & 0o777) == "0o600"
    assert "db-qa" not in json.loads(paths.registry.read_text())["servers"]
    titles = [i["title"] for _, i in todo.list_items(paths)]
    assert "Apply staged MCP change: add db-qa" in titles
    seen: list[list[str]] = []
    applied = mcp_stage.apply_pending(
        SyncContext(paths), confirm=lambda rec, diff: seen.append(diff) or True
    )
    assert applied == ["db-qa"]
    assert any("+" in line and "npx" in line for line in seen[0])
    assert "db-qa" in json.loads(paths.registry.read_text())["servers"]
    assert mcp_stage.list_staged(paths) == []


def test_stage_validates_like_add(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="secret"):
        mcp_stage.stage(
            paths, "add", "x", {"command": "a", "env": {"TOKEN": "ghp_" + "a" * 36}}
        )
    with pytest.raises(ValueError, match="exists"):
        mcp_stage.stage(paths, "add", "old", {"command": "a"})
    with pytest.raises(ValueError, match="no server"):
        mcp_stage.stage(paths, "remove", "missing")


def test_declined_change_stays_staged(paths: HubPaths) -> None:
    mcp_stage.stage(paths, "remove", "old", agent="codex")
    assert mcp_stage.apply_pending(SyncContext(paths), confirm=lambda r, d: False) == []
    assert len(mcp_stage.list_staged(paths)) == 1


# ---- B2 run-and-paste ---------------------------------------------------------
def test_run_and_paste_output_round_trip(paths: HubPaths) -> None:
    iid, _ = todo.add_item(paths, "Read keys", "app keys --names", kind="run-and-paste")
    todo.close_item(paths, iid, "done", output="key_a\nkey_b\n")
    assert todo.read_output(paths, iid) == "key_a\nkey_b\n"
    assert oct(todo.output_path(paths, iid).stat().st_mode & 0o777) == "0o600"


def test_run_and_paste_refuses_secret_output(paths: HubPaths) -> None:
    iid, _ = todo.add_item(paths, "Dump", "x", kind="run-and-paste")
    with pytest.raises(ValueError, match="secret"):
        todo.close_item(paths, iid, "done", output="password=hunter2hunter2\n")
    assert todo.list_items(paths)[0][1]["status"] == "open"


def test_run_and_paste_needs_a_command(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="command"):
        todo.add_item(paths, "t", "", kind="run-and-paste")


# ---- B2 session block, C5 review ----------------------------------------------
def test_session_block_lists_what_waits(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert review.session_block(paths, "proj") == ""
    todo.add_item(paths, "Approve", "workgraph agents mcp apply-pending")
    worklog.start_item(paths, "Port gate", "proj", agent="claude")
    text = review.session_block(paths, "proj")
    assert "1 step(s) wait" in text
    assert "Port gate" in text


def test_review_writes_every_section(paths: HubPaths) -> None:
    todo.add_item(paths, "Approve", "x")
    sections = review.write_review(paths)
    text = review.review_path(paths).read_text()
    assert "## Steps waiting for the developer (1)" in text
    assert {s.title for s in sections} >= {"Lessons waiting for review", "Backup"}
    assert not review.review_due(paths)


def test_review_flags_old_inferred_facts(paths: HubPaths) -> None:
    fact = paths.agents_dir / "memory/p/f.md"
    fact.parent.mkdir(parents=True)
    fact.write_text("- inferred: the grant is missing\n")
    old = time.time() - 30 * 86400
    os.utime(fact, (old, old))
    assert review.inferred_lines(paths, time.time())


# ---- doctor additions ---------------------------------------------------------
def test_path_shadowing(tmp_path: Path) -> None:
    mine, system = tmp_path / "mcp-bin", tmp_path / "usr-bin"
    for folder in (mine, system):
        folder.mkdir()
        tool = folder / "git"
        tool.write_text("#!/bin/sh\n")
        tool.chmod(0o755)
    found = shadowed_commands(f"{mine}:{system}", system_dirs=(str(system),))
    assert [name for name, _, _ in found] == ["git"]


def test_doctor_reports_staged_changes_and_old_steps(paths: HubPaths) -> None:
    mcp_stage.stage(paths, "remove", "old", agent="claude")
    data = json.loads(todo.queue_path(paths).read_text())
    for item in data["items"].values():
        item["created"] = "2020-01-01 00:00"
    todo.queue_path(paths).write_text(json.dumps(data))
    areas = {(f.area, f.level) for f in doctor.run_doctor(paths)}
    assert ("mcp", "info") in areas and ("todo", "warn") in areas


def test_doctor_flags_near_duplicate_skills(paths: HubPaths) -> None:
    body = "---\nname: {n}\ndescription: d\n---\n" + "Run the steps in order. " * 40
    for name in ("a", "b"):
        skill = paths.skills_dir / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(body.format(n=name))
    messages = [f.message for f in doctor.check_skill_size(paths)]
    assert any("near duplicates" in m for m in messages)


def test_doctor_flags_proxied_server_without_allowlist(paths: HubPaths) -> None:
    paths.registry.write_text(
        json.dumps(
            {
                "servers": {
                    "odd-prod": {
                        "command": "some-unknown-server",
                        "workgraph": {"environments": ["prod"], "access": "read-only"},
                    }
                }
            }
        )
    )
    assert any("allow-list" in f.message for f in doctor.check_readonly_proxy(paths))


# ---- session hook -------------------------------------------------------------
def test_session_hook_only_for_clients_with_the_event(paths: HubPaths) -> None:
    built = hooks.builtin_hooks(SyncContext(paths))
    session = built["workgraph-session"]
    assert session["event"] == "session_start"
    assert session["clients"] == ["claude", "junie"]  # junie: ADR-0068
    (paths.agents_dir / "guard.json").write_text(json.dumps({"session_hook": False}))
    assert "workgraph-session" not in hooks.builtin_hooks(SyncContext(paths))


def test_capability_map_lists_guides(paths: HubPaths) -> None:
    from workgraph.agents.capabilities import render_markdown, scan_guides

    guides = paths.agents_dir / "guides"
    guides.mkdir()
    (guides / "setup.md").write_text("\n# Complete setup\n\nsteps\n")
    assert scan_guides(guides) == {"setup.md": "Complete setup"}
    cap = {"skills": {}, "mcp_servers": {}, "mcp_used_by": {}, "chains": {},
           "lessons_pending": {}, "hooks": {},
           "guides": scan_guides(guides)}  # fmt: skip
    assert "`setup.md`: Complete setup" in render_markdown(cap)


def test_doctor_shadowing_only_for_launcher_folders(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launchers, jdk, system = paths.mcp_dir / "bin", tmp_path / "jdk", tmp_path / "sys"
    for folder, name in ((launchers, "git"), (jdk, "java"), (system, "git")):
        folder.mkdir(parents=True, exist_ok=True)
        tool = folder / name
        tool.write_text("#!/bin/sh\n")
        tool.chmod(0o755)
    (system / "java").write_text("#!/bin/sh\n")
    (system / "java").chmod(0o755)
    monkeypatch.setenv("PATH", f"{launchers}:{jdk}:{system}")
    monkeypatch.setattr(
        "workgraph.agents.path_check.DEFAULT_SYSTEM_DIRS", (str(system),), raising=False
    )
    from workgraph.agents import path_check

    real = path_check.shadowed_commands
    monkeypatch.setattr(
        path_check,
        "shadowed_commands",
        lambda env, system_dirs=(str(system),): real(env, system_dirs=system_dirs),
    )
    names = [f.message.split(":")[0] for f in doctor.check_path_shadowing(paths)]
    assert names == ["git"]  # the MCP launcher, not the deliberate JDK override


@pytest.mark.parametrize(
    ("head", "gstack"),
    [
        ("---\nname: a\npreamble-tier: 2\ndescription: Manage.\n---\nbody", True),
        ("---\nname: b\ndescription: Review things. (gstack)\n---\n", True),
        ("---\nname: c\ndescription: Mine.\n---\npreamble-tier: in body only\n", False),
    ],
)
def test_gstack_skill_detection(head: str, gstack: bool) -> None:
    from workgraph.agents.backup import is_gstack_skill

    assert is_gstack_skill(head) is gstack
