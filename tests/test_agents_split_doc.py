# SPDX-License-Identifier: Apache-2.0
"""Doc splitter (product plan v3 E8)."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import split_doc as sd

DOC = """# Guide

Intro text.

## First part

The first part does a thing. More words.
See [other](other.md) and [web](https://x.example) and [here](#first-part).

```md
## Not a heading
```

## Second: part

Second body.

## First part

Same title twice.
"""


def test_plan_splits_on_headings_outside_code(tmp_path: Path) -> None:
    doc = tmp_path / "guide.md"
    doc.write_text(DOC)
    plan = sd.plan_split(doc)
    assert [p.slug for p in plan.parts] == ["first-part", "second-part", "first-part-2"]
    assert plan.parts[0].summary == "The first part does a thing."
    assert "- [First part](guide/first-part.md): The first part does a thing." in (
        plan.index_lines
    )


def test_apply_writes_parts_index_and_backup(tmp_path: Path) -> None:
    hub = HubPaths(tmp_path / "home")
    doc = tmp_path / "guide.md"
    doc.write_text(DOC)
    backup = sd.apply_split(hub, sd.plan_split(doc))
    assert (backup / "guide.md").read_text() == DOC
    part = (tmp_path / "guide" / "first-part.md").read_text()
    assert part.startswith("# First part\n\nPart of [guide.md](../guide.md).")
    assert "[other](../other.md)" in part and "(https://x.example)" in part
    assert "(#first-part)" in part and "## Not a heading" in part
    index = doc.read_text()
    assert index.startswith("# Guide\n\nIntro text.\n\n## Parts")
    with pytest.raises(ValueError, match="already exists"):
        doc.write_text(DOC)
        sd.plan_split(doc)


def test_skill_parts_go_to_references_and_front_matter_stays(tmp_path: Path) -> None:
    skill = tmp_path / "s" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text(
        "---\nname: s\ndescription: d\n---\n# S\n\n## Step one\n\nDo it.\n"
    )
    plan = sd.plan_split(skill)
    assert plan.parts[0].path == skill.parent / "references" / "step-one.md"
    assert plan.index_lines[:4] == ["---", "name: s", "description: d", "---"]


def test_refuses_without_headings_and_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc = tmp_path / "flat.md"
    doc.write_text("# T\n\nno sections\n")
    with pytest.raises(ValueError, match="no level-2 heading"):
        sd.plan_split(doc)
    doc.write_text(DOC)
    ns = argparse.Namespace(file=doc, level=2, apply=False, json=False)
    assert sd.cmd_split_doc(ns, HubPaths(tmp_path / "home")) == 0
    assert "dry run" in capsys.readouterr().out
    assert doc.read_text() == DOC and not (tmp_path / "flat").exists()
