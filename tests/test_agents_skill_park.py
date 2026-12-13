# SPDX-License-Identifier: Apache-2.0
"""Park unused third-party skills (workgraph.agents.skill_park)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from workgraph.__main__ import build_parser
from workgraph.agents import skill_park as sp
from workgraph.agents.assets import sync_skills
from workgraph.agents.cli import cmd_agents
from workgraph.agents.context import HubPaths, SyncContext

OLD = "2026-01-01T00:00:00.000Z"


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("HOME", str(tmp_path))
    return HubPaths(tmp_path)


def _skill(root: Path, name: str, desc: str = "does a thing", body: str = "") -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n"
    )
    return d


def _lock(hub: HubPaths, names: dict[str, str]) -> None:
    hub.agents_dir.mkdir(parents=True, exist_ok=True)
    skills = {n: {"source": "org/pack", "installedAt": at} for n, at in names.items()}
    (hub.agents_dir / ".skill-lock.json").write_text(json.dumps({"skills": skills}))


def _transcript(hub: HubPaths, line: dict[str, object]) -> None:
    f = hub.home / ".claude" / "projects" / "p" / "s.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as fh:
        fh.write(json.dumps(line) + "\n")


def _world(hub: HubPaths) -> None:
    root = hub.skills_dir
    for n in ("unused", "used", "named", "young", "listed-only"):
        _skill(root, n)
    _skill(root, "mine", body="see skill `named` first")
    gst = _skill(root, "gst", desc="a gstack thing (gstack)")
    old = time.time() - 30 * 86400
    os.utime(gst, (old, old))
    ext = hub.home / "repo" / "my-team-skill"
    _skill(ext.parent, ext.name)
    os.symlink(ext, root / "my-team-skill")
    for keep in ("gstack", "graphify"):
        _skill(root, keep)
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    _lock(hub, {"unused": OLD, "used": OLD, "named": OLD, "young": now,
                "listed-only": OLD})  # fmt: skip
    _transcript(hub, {"type": "assistant", "content": [{"type": "tool_use",
                "name": "Skill", "input": {"skill": "used"}}]})  # fmt: skip
    # A skill list sent with a prompt names skills but is not a tool call.
    _transcript(hub, {"type": "attachment", "text": "skills/listed-only/SKILL.md"})


def test_candidates_only_unused_old_unreferenced_third_party(hub: HubPaths) -> None:
    _world(hub)
    found = {c.name: c.owner for c in sp.candidates(hub)}
    assert found == {"unused": "org/pack", "listed-only": "org/pack", "gst": "gstack"}


def test_old_transcript_does_not_count_as_used(hub: HubPaths) -> None:
    _world(hub)
    f = hub.home / ".claude" / "projects" / "p" / "s.jsonl"
    old = time.time() - 40 * 86400
    os.utime(f, (old, old))
    assert "used" in {c.name for c in sp.candidates(hub, days=30)}


def test_park_moves_records_and_unpark_restores(hub: HubPaths) -> None:
    _world(hub)
    moved = sp.park(hub, sp.candidates(hub))
    assert len(moved) == 3
    assert not (hub.skills_dir / "unused").exists()
    assert (sp.parked_dir(hub) / "unused" / "SKILL.md").is_file()
    assert set(sp.load_parked(hub)) == {"unused", "listed-only", "gst"}
    assert sp.unpark(hub, ["unused"]) == ["unused"]
    assert (hub.skills_dir / "unused" / "SKILL.md").is_file()
    assert "unused" not in sp.load_parked(hub)


def test_park_moves_a_symlink_not_its_target(hub: HubPaths) -> None:
    target = hub.home / "ai-tools" / "gstack" / "skills" / "gstack-x"
    _skill(target.parent, target.name)
    hub.skills_dir.mkdir(parents=True)
    os.symlink(target, hub.skills_dir / "gstack-x")
    old = time.time() - 30 * 86400
    os.utime(hub.skills_dir / "gstack-x", (old, old), follow_symlinks=False)
    found = sp.candidates(hub)
    assert [c.name for c in found] == ["gstack-x"]
    sp.park(hub, found)
    assert (target / "SKILL.md").is_file()  # the checkout is untouched
    assert (sp.parked_dir(hub) / "gstack-x").is_symlink()


def test_sync_parks_again_what_an_installer_put_back(hub: HubPaths) -> None:
    _world(hub)
    sp.park(hub, sp.candidates(hub))
    _skill(hub.skills_dir, "unused")  # e.g. `npx skills update`
    dry = SyncContext(hub, dry_run=True)
    sync_skills(dry)
    assert (hub.skills_dir / "unused").exists()
    assert any("would park again 1" in c for c in dry.changes)
    ctx = SyncContext(hub)
    sync_skills(ctx)
    assert not (hub.skills_dir / "unused").exists()
    assert any("parked again 1" in c for c in ctx.changes)


def test_sync_without_parked_list_changes_nothing(hub: HubPaths) -> None:
    _world(hub)
    ctx = SyncContext(hub)
    sync_skills(ctx)
    assert not any("park" in c for c in ctx.changes)
    assert (hub.skills_dir / "unused").exists()
    assert not sp.parked_file(hub).exists()


def _front(root: Path, name: str, extra: str) -> Path:
    d = root / name
    d.mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: x\n{extra}---\nbody\n"
    (d / "SKILL.md").write_text(text)
    old = time.time() - 30 * 86400
    os.utime(d, (old, old))
    return d


def test_copied_in_pack_with_vendor_front_matter_is_third_party(hub: HubPaths) -> None:
    root = hub.skills_dir
    _front(root, "ecc", "metadata:\n  origin: ECC\n")
    _front(root, "vercel", "metadata:\n  author: vercel\n")
    _front(root, "anthropic", "license: Complete terms in LICENSE.txt\n")
    _front(root, "mine-local", "metadata:\n  origin: local\n")
    _front(root, "mine", "")
    found = {c.name: c.owner for c in sp.candidates(hub)}
    assert found == {"ecc": "ECC", "vercel": "vercel",
                     "anthropic": "license: Complete terms in LICENSE.txt"}  # fmt: skip


def test_skill_list_request_copy_and_tool_output_are_not_use(hub: HubPaths) -> None:
    root = hub.skills_dir
    for n in ("listed", "blob", "output", "called"):
        _front(root, n, "metadata:\n  origin: ECC\n")
    names = "skills/listed/SKILL.md skills/blob/SKILL.md skills/output/SKILL.md"
    _transcript(hub, {"attachment": {"type": "skill_listing", "content": names},
                      "note": "tool_use"})  # fmt: skip
    _transcript(hub, {"type": "api-request-blob", "body": f"tool_use {names}"})
    _transcript(hub, {"type": "user", "content": [{"type": "tool_result",
                "tool_use_id": "1", "content": names}]})  # fmt: skip
    read = {"file_path": "skills/called/SKILL.md"}
    _transcript(hub, {"type": "assistant", "content": [{"type": "tool_use",
                "name": "Read", "input": read}]})  # fmt: skip
    assert {c.name for c in sp.candidates(hub)} == {"listed", "blob", "output"}


def _run(hub: HubPaths, *argv: str) -> int:
    args = build_parser().parse_args(["agents", "--home", str(hub.home), *argv])
    return cmd_agents(args)


def test_cli_dry_run_json_yes_and_unpark(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    _world(hub)
    assert _run(hub, "skills", "park") == 0
    out = capsys.readouterr().out
    assert "3 unused third-party skill(s)" in out and "dry run" in out
    assert (hub.skills_dir / "unused").exists()
    assert _run(hub, "skills", "park", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert {s["skill"] for s in data["skills"]} == {"unused", "listed-only", "gst"}
    assert _run(hub, "skills", "park", "--yes") == 0
    assert "parked 3" in capsys.readouterr().out
    assert _run(hub, "skills", "unpark", "--list") == 0
    assert "3 parked skill(s)" in capsys.readouterr().out
    assert _run(hub, "skills", "unpark", "nope") == 1
    assert _run(hub, "skills", "unpark", "--all") == 0
    assert sp.load_parked(hub) == {}
    assert (hub.skills_dir / "gst").exists()


def test_cli_archive_still_works(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(hub, "skills", "archive", "--merged") == 0
    assert "no finished e2e skill found" in capsys.readouterr().out
