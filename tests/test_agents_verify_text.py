# SPDX-License-Identifier: Apache-2.0
"""Grounding check for agent-written text (product plan v3 E4)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import verify_text as vt

SOURCE = (
    "Fixed OMUS-14722 in src/app/x.ts:42 at abc1234f on 2026-11-14.\n"
    "workgraph 0.9.3 indexed 205 files from /home/dev/notes/a.md\n"
)


def _texts(tokens: list[vt.Token]) -> list[str]:
    return [t.text for t in tokens]


def test_extract_kinds_without_double_counting() -> None:
    tokens = vt.extract(
        "See ABC-12 at src/a/b.py:10 (deadbee9), v1.2.3, 2026-11-14 and 340 rows."
    )
    kinds = {t.text: t.kind for t in tokens}
    assert kinds == {
        "ABC-12": "ticket",
        "src/a/b.py:10": "path",
        "deadbee9": "hex-id",
        "v1.2.3": "version",
        "2026-11-14": "date",
        "340": "number",
    }


def test_found_tokens_pass_and_invented_ones_are_flagged() -> None:
    text = (
        "Fixed OMUS-14722 and OMUS-14723 in src/app/x.ts:42 (abc1234f, deadbee9).\n"
        "Upgraded 0.9.3 to 0.9.4; 205 files, 3540 chunks on 2026-11-14.\n"
    )
    bad = vt.unverified(text, SOURCE, home="/home/dev")
    assert _texts(bad) == ["OMUS-14723", "deadbee9", "0.9.4", "3540"]
    assert [t.line for t in bad] == [1, 1, 2, 2]


def test_number_inside_a_longer_number_is_not_found() -> None:
    assert _texts(vt.unverified("12 items", "in 2012", home="")) == ["12"]


def test_home_and_tilde_paths_are_the_same() -> None:
    assert vt.unverified("see ~/notes/a.md", SOURCE, home="/home/dev") == []
    src = "see ~/notes/a.md"
    assert vt.unverified("in /home/dev/notes/a.md", src, home="/home/dev") == []


def test_mark_flags_tokens_and_lists_them() -> None:
    text = "Ticket OMUS-1 and 2012 and 12.\n"
    bad = vt.unverified(text, "2012", home="")
    marked = vt.mark(text, bad)
    assert "OMUS-1 ⚠" in marked and "12. ⚠" not in marked and "2012 ⚠" not in marked
    assert "and 12 ⚠." in marked
    assert "`OMUS-1`, `12`" in marked
    assert "every id" in vt.mark("ok\n", [])


def test_cli_exit_codes_json_and_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "src.txt"
    src.write_text(SOURCE)
    good = tmp_path / "good.md"
    good.write_text("Fixed OMUS-14722.\n")
    bad = tmp_path / "bad.md"
    bad.write_text("Fixed OMUS-99.\n")
    hub = HubPaths(tmp_path / "home")

    def run(file: Path, **kw: object) -> int:
        ns = argparse.Namespace(
            file=str(file), sources=[str(src)], json=False, out=None
        )
        for key, value in kw.items():
            setattr(ns, key, value)
        return vt.cmd_verify_text(ns, hub)

    assert run(good) == 0
    capsys.readouterr()
    assert run(bad, json=True) == 4
    assert json.loads(capsys.readouterr().out)["unverified"][0]["text"] == "OMUS-99"
    out = tmp_path / "marked.md"
    assert run(bad, out=out) == 4
    assert "OMUS-99 ⚠" in out.read_text()


def test_parser_registered() -> None:
    from workgraph.agents.cli import add_agents_parser

    parser = argparse.ArgumentParser()
    add_agents_parser(parser.add_subparsers(dest="command"))
    ns = parser.parse_args(["agents", "verify-text", "x.md", "--sources", "a", "b"])
    assert ns.agents_command == "verify-text" and ns.sources == ["a", "b"]


def test_slash_joined_words_are_not_paths_and_date_forms_match() -> None:
    text = (
        "Waves E6/E7 and done/next/gaps; file docs/a.md; dir ~/dev/x "
        "at 2026-11-14 16:26"
    )
    kinds = {t.text: t.kind for t in vt.extract(text)}
    assert "E6/E7" not in kinds and "done/next/gaps" not in kinds
    assert kinds["docs/a.md"] == "path" and kinds["~/dev/x"] == "path"
    src = "docs/a.md ~/dev/x updated 2026-11-14T16:26"
    assert vt.unverified(text, src, home="/h") == []
