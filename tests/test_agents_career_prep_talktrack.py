# SPDX-License-Identifier: Apache-2.0
"""Portfolio talk track from a local repo, with a grounding gate (ADR-0081)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_prep, talktrack
from workgraph.agents.career import config as cfgmod


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "ragbot"
    (r / "src" / "ragbot" / "retrieval").mkdir(parents=True)
    (r / "src" / "ragbot" / "evals.py").write_text("", encoding="utf-8")
    (r / "src" / "ragbot" / "_private.py").write_text("", encoding="utf-8")
    (r / "tests").mkdir()
    (r / "README.md").write_text(
        "# ragbot\n\nA retrieval assistant that answers support tickets from the "
        "product manual. It ranks passages with hybrid search and cites sources.\n",
        encoding="utf-8",
    )
    (r / "pyproject.toml").write_text(
        '[project]\nname = "ragbot"\ndescription = "Grounded answers for support"\n',
        encoding="utf-8",
    )
    adr = r / "docs" / "architecture" / "adr"
    adr.mkdir(parents=True)
    (adr / "0001-hybrid-search.md").write_text(
        "# ADR-0001: Hybrid search\n\n- **Status:** Accepted\n"
        "- **Date:** 2026-01-01\n\n"
        "## Context\n\nKeyword search alone missed paraphrased questions, so passages "
        "are ranked with keyword and vector scores together.\n\n## Decision\n\nMore.\n",
        encoding="utf-8",
    )
    (adr / "README.md").write_text("# Index\n", encoding="utf-8")
    return r


def test_gather_reads_readme_description_adrs_and_modules(repo: Path) -> None:
    f = talktrack.gather(repo)
    assert f.name == "ragbot"
    assert f.description == "Grounded answers for support"
    assert "hybrid search" in f.readme
    assert f.adrs == [
        {
            "title": "ADR-0001: Hybrid search",
            "summary": "Keyword search alone missed paraphrased questions, so "
            "passages are ranked with keyword and vector scores together.",
        }
    ]
    assert f.modules == ["evals", "retrieval"]


def test_gather_refuses_a_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        talktrack.gather(tmp_path / "nope")


def test_skeleton_has_every_section_and_the_facts(repo: Path) -> None:
    md = talktrack.skeleton(talktrack.gather(repo))
    for title, _ in talktrack.SECTIONS:
        assert f"## {title}" in md
    assert "ADR-0001: Hybrid search" in md and "evals, retrieval" in md


def test_gate_drops_sentences_not_in_the_repo(repo: Path) -> None:
    text = talktrack.corpus(talktrack.gather(repo))
    md = (
        "## 60-second pitch\n\n"
        "ragbot answers support tickets from the product manual. "
        "It serves twelve million enterprise customers across Antarctica.\n"
        "- Passages are ranked with hybrid search.\n"
        "- Kubernetes autoscaling handles Black Friday traffic spikes.\n"
    )
    kept, dropped = talktrack.gate(md, text)
    assert "## 60-second pitch" in kept
    assert "answers support tickets" in kept and "Antarctica" not in kept
    assert "- Passages are ranked with hybrid search." in kept
    assert "Kubernetes" not in kept
    assert len(dropped) == 2


def test_with_model_writes_gated_track_and_lists_drops(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from workgraph.agents.career import cli

    reply = "<think>plan</think>\n" + "\n\n".join(
        f"## {t}\n\nragbot ranks passages with hybrid search. "
        "Quantum blockchain synergy unlocked enormous shareholder value."
        for t, _ in talktrack.SECTIONS
    )

    def chat(model: str, system: str, user: str, tokens: int) -> str:
        assert "Hybrid search" in user
        return reply

    monkeypatch.setattr(cli, "try_models", lambda p, c: (chat, "m:1", []))
    paths = HubPaths(tmp_path / "home")
    code = _run(["talktrack", str(repo)], paths)
    assert code == 0
    out = paths.agents_dir / "career" / "talktracks" / "ragbot.md"
    md = out.read_text(encoding="utf-8")
    assert md.startswith("# Talk track: ragbot")
    assert md.count("hybrid search") == len(talktrack.SECTIONS)
    assert "## Dropped by the grounding gate" in md
    assert "think" not in md
    assert oct(os.stat(out).st_mode)[-3:] == "600"
    assert "dropped 6 sentence(s)" in capsys.readouterr().out


def test_model_failure_falls_back_to_skeleton(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli

    def chat(*a: Any) -> str:
        raise RuntimeError("timeout")

    monkeypatch.setattr(cli, "try_models", lambda p, c: (chat, "m:1", []))
    target = tmp_path / "out" / "track.md"
    assert _run(["talktrack", str(repo), "--out", str(target)], HubPaths(tmp_path)) == 0
    assert "_Fill in:" in target.read_text(encoding="utf-8")


def test_no_model_never_calls_a_model(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli

    def boom(*a: Any) -> Any:
        raise AssertionError("no model with --no-model")

    monkeypatch.setattr(cli, "try_models", boom)
    target = tmp_path / "t.md"
    assert (
        _run(
            ["talktrack", str(repo), "--no-model", "--out", str(target)],
            HubPaths(tmp_path),
        )
        == 0
    )
    assert "## Facts from the repo" in target.read_text(encoding="utf-8")


def _run(argv: list[str], paths: HubPaths) -> int:
    p = argparse.ArgumentParser()
    cli_prep.add_parsers(p.add_subparsers(dest="career_command"))
    args = p.parse_args(argv)
    return cli_prep.HANDLERS["talktrack"](args, paths, cfgmod.CareerConfig())
