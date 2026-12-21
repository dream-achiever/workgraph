# SPDX-License-Identifier: Apache-2.0
"""Doctor and capabilities read YAML values folded over indented lines, and
an ellipsis in an instruction path is an example, not a missing path."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents import capabilities, doctor, doctor_checks
from workgraph.agents.context import HubPaths

FOLDED = (
    "---\nname: a\ndescription:\n  React patterns.\n  Use when X.\n"
    "license: MIT\n---\nbody\n"
)


def test_a_description_over_indented_lines_is_read() -> None:
    for parse in (doctor._front_matter, capabilities._front_matter):
        meta = parse(FOLDED)
        assert meta["description"] == "React patterns. Use when X."
        assert meta["license"] == "MIT"
        assert (
            parse("---\nname: a\ndescription: >\n  one\n  two\n---\n")["description"]
            == "one two"
        )
        # one-line values behave exactly as before
        assert parse('---\nname: a\ndescription: "x: y"\n---\n') == {
            "name": "a",
            "description": "x: y",
        }


def test_folded_description_is_not_reported_missing(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    skill = paths.skills_dir / "folded"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(FOLDED.replace("name: a", "name: folded"))
    msgs = [f.message for f in doctor.check_skills(paths)]
    assert not any("no description" in m for m in msgs)


def test_an_ellipsis_path_is_an_example(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    paths.instructions.parent.mkdir(parents=True, exist_ok=True)
    paths.instructions.write_text(
        "never in a client's own folder (`~/.claude/…`) nor `~/nope/missing.md`\n"
    )
    msgs = " ".join(f.message for f in doctor.check_instruction_paths(paths))
    assert "~/nope/missing.md" in msgs and "…" not in msgs


def test_guard_error_before_the_current_build_is_info(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    import time

    paths = HubPaths(tmp_path)
    log = paths.agents_dir / "guard" / "errors.log"
    log.parent.mkdir(parents=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3600))
    log.write_text(f"{stamp} claude: TypeError('x')\n")
    monkeypatch.setattr(doctor_checks, "_guard_built", lambda: time.time() - 7200)
    [f] = doctor.check_guard_log(paths)
    assert (f.level, f.message[:26]) == ("error", "guard failed open recently")
    monkeypatch.setattr(doctor_checks, "_guard_built", lambda: time.time() - 60)
    [f] = doctor.check_guard_log(paths)
    assert f.level == "info" and "before the current build" in f.message
