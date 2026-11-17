# SPDX-License-Identifier: Apache-2.0
"""Search over the hub's own knowledge (plan v3 E7, ADR-0067)."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from workgraph.agents import hub_search as hs
from workgraph.agents.context import HubPaths


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path)
    skill = hub.skills_dir / "deploy-check"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: deploy-check\n---\n# Deploy check\n\nIntro.\n\n"
        "## Rollback\n\nRun the rollback runbook when the canary fails.\n\n"
        "```\n# not a heading inside a fence\nrollback canary\n```\n"
    )
    memory = hub.agents_dir / "memory" / "proj"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text("# Memory\n\n- canary deploys need VPN\n")
    guides = hub.agents_dir / "guides"
    guides.mkdir()
    (guides / "vpn.md").write_text("# VPN\n\nConnect first.\n")
    lessons = hub.agents_dir / "lessons"
    lessons.mkdir()
    (lessons / "ledger.json").write_text(
        json.dumps(
            {
                "lessons": {
                    "abc123": {
                        "component": "rules",
                        "mistake": "Ran a rollback on the wrong cluster.",
                        "fix": "Check the context first.",
                        "status": "pending",
                    }
                }
            }
        )
    )
    notes = tmp_path / "notes" / "postmortems"
    notes.mkdir(parents=True)
    (notes / "pm-1.md").write_text(
        "# Postmortem 1\n\n## Timeline\n\ncanary rollback at 10:02\n"
    )
    (hub.agents_dir / "search.json").write_text(json.dumps({"folders": ["~/notes"]}))
    return hub


def test_split_sections_ignores_fenced_headings() -> None:
    text = "# A\nx\n```\n# fake\n```\n## B\ny\n"
    sections = hs.split_sections("skill", Path("f.md"), text)
    assert [s.heading for s in sections] == ["A", "B"]
    assert sections[1].line == 6


def test_search_ranks_sections_and_names_file_and_heading(paths: HubPaths) -> None:
    hits = hs.search(paths, "rollback canary")
    top = hits[0]
    assert top.section in {"Rollback", "Timeline"}
    assert top.score >= 2
    kinds = {h.kind for h in hits}
    assert {"skill", "lesson", "folder", "memory"} <= kinds
    skill_hit = next(h for h in hits if h.kind == "skill")
    assert skill_hit.file == "~/.agents/skills/deploy-check/SKILL.md"
    assert skill_hit.section == "Rollback"
    assert skill_hit.line == 10
    lesson = next(h for h in hits if h.kind == "lesson")
    assert lesson.section.startswith("lesson abc123")


def test_kinds_filter_and_limit(paths: HubPaths) -> None:
    hits = hs.search(paths, "canary", kinds={"memory"})
    assert [h.kind for h in hits] == ["memory"]
    assert len(hs.search(paths, "canary", limit=1)) == 1


def test_empty_query_raises(paths: HubPaths) -> None:
    with pytest.raises(ValueError):
        hs.search(paths, "  ")


def test_broken_config_is_ignored(paths: HubPaths) -> None:
    (paths.agents_dir / "search.json").write_text("{nope")
    assert all(h.kind != "folder" for h in hs.search(paths, "canary"))


def test_format_has_provenance(paths: HubPaths) -> None:
    text = hs.format_hits("vpn", hs.search(paths, "vpn"))
    assert "source=local_scan" in text and "corpus=hub" in text
    assert "never evidence" in text


def test_cli(paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    args = Namespace(query=["vpn"], limit=5, kind=None, corpus="hub", json=True)
    assert hs.cmd_search(args, paths) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["source"] == "local_scan" and data["hits"]
    args = Namespace(query=["zzzunknown"], limit=5, kind=None, corpus="hub", json=False)
    assert hs.cmd_search(args, paths) == 1


def test_mcp_tool_hub_corpus(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from workgraph.mcp.server import create_mcp_server

    monkeypatch.setattr(HubPaths, "default", classmethod(lambda cls: paths))
    monkeypatch.setenv("WORKGRAPH_DATA_DIR", str(tmp_path / "data"))
    app = create_mcp_server(config_path=tmp_path / "workgraph.toml")
    tool = app._tool_manager.get_tool("workgraph_search")
    assert tool is not None
    fn = tool.fn
    out = fn(pattern="rollback", corpus="hub")
    assert "corpus=hub" in out and "deploy-check" in out
    assert fn(pattern="x", corpus="other").startswith("error:")
