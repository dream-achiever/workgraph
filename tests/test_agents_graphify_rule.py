# SPDX-License-Identifier: Apache-2.0
"""graphify's always-on rule lives once in ~/.agents/AGENTS.md (not per repo)."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents import graphify_rule as gr
from workgraph.agents.context import HubPaths, SyncContext

RULE = (
    "## graphify\n\nThis project has a knowledge graph at graphify-out/.\n"
    "- `graphify def NAME`\n"
)


def _fake_graphify(tmp: Path) -> str:
    env = tmp / "tools" / "graphifyy"
    rule = env / "lib" / "python3.14" / "site-packages" / gr.RULE_FILE
    rule.parent.mkdir(parents=True)
    rule.write_text(RULE, encoding="utf-8")
    exe = env / "bin" / "graphify"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    link = tmp / "bin" / "graphify"
    link.parent.mkdir()
    link.symlink_to(exe)
    return str(link)


def _ctx(tmp: Path) -> SyncContext:
    paths = HubPaths(tmp / "home")
    paths.instructions.parent.mkdir(parents=True, exist_ok=True)
    paths.instructions.write_text("# Global\n\nmine\n", encoding="utf-8")
    return SyncContext(paths)


def test_rule_is_written_once_and_kept_on_rerun(tmp_path: Path) -> None:
    exe, ctx = _fake_graphify(tmp_path), _ctx(tmp_path)
    gr.sync_graphify_rule(ctx, which=exe)
    gr.sync_graphify_rule(ctx, which=exe)
    text = ctx.paths.instructions.read_text(encoding="utf-8")
    assert text.startswith("# Global\n\nmine\n")
    assert text.count(gr.START) == 1 and text.count("## graphify") == 1
    assert "`graphify def NAME`" in text and "never run" in text


def test_rule_is_removed_when_graphify_is_not_installed(tmp_path: Path) -> None:
    exe, ctx = _fake_graphify(tmp_path), _ctx(tmp_path)
    gr.sync_graphify_rule(ctx, which=exe)
    gr.sync_graphify_rule(ctx, which="")
    text = ctx.paths.instructions.read_text(encoding="utf-8")
    assert gr.START not in text and "mine" in text


def test_per_repo_graphify_copies_are_recognised() -> None:
    assert gr.is_graphify_file(".cursor/rules/graphify.mdc", "see graphify-out/")
    assert not gr.is_graphify_file(".cursor/rules/team.mdc", "see graphify-out/")
    assert not gr.is_graphify_file(".cursor/rules/graphify.mdc", "team text")
    mixed = "# Team\n\nrules\n\n## graphify\n\nuse graphify-out/\n\n## Build\n\nmvn\n"
    assert gr.strip_graphify_section(mixed) == "# Team\n\nrules\n\n## Build\n\nmvn\n"
