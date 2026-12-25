# SPDX-License-Identifier: Apache-2.0
"""Every `workgraph ...` command line written in this repo still parses.

scripts/cli_replay.py collects them (docs, shell scripts, hook configs,
``["workgraph", ...]`` argv lists) and parses each with the live tree. A
line that names real commands but leaves out a value (a mention in prose)
passes; a line naming an unknown command, flag or value fails. The few
lines that never parsed (plans for commands not built, module paths) are
frozen in tests/fixtures/cli_replay_known_fail.json, which may only shrink.

``scripts/cli_replay.py --hub`` replays the hub's schedule.json, hooks,
chains, rules and skills on this Mac as well.
"""

from __future__ import annotations

import argparse
import json
import shlex
from pathlib import Path

import pytest

from helpers_cli_scripts import load
from workgraph.__main__ import build_parser

KNOWN = Path(__file__).resolve().parent / "fixtures" / "cli_replay_known_fail.json"


def _failures() -> list[str]:
    rp = load("cli_replay")
    results = rp.replay(build_parser(), rp.repo_lines())
    assert len(results) > 300, "the collector found too few command lines"
    return sorted(shlex.join(r.argv) for r in results if r.outcome == "fail")


def test_every_command_line_in_the_repo_still_parses() -> None:
    known = set(json.loads(KNOWN.read_text(encoding="utf-8"))["lines"])
    new = [line for line in _failures() if line not in known]
    assert new == [], f"command lines that no longer parse: {new}"


def test_the_known_failures_only_shrink() -> None:
    known = json.loads(KNOWN.read_text(encoding="utf-8"))["lines"]
    now = set(_failures())
    fixed = [line for line in known if line not in now]
    assert fixed == [], f"these parse now: drop them from {KNOWN.name}: {fixed}"


def test_placeholders_are_filled_and_prose_is_skipped() -> None:
    rp = load("cli_replay")
    lines = [
        rp.Line("a.md:1", "workgraph agents health status <feature> --json"),
        rp.Line("a.md:2", "workgraph agents study site watch --period PERIOD"),
        rp.Line("a.md:3", "workgraph itself"),
        rp.Line("a.md:4", "workgraph agents lessons add"),
        rp.Line("a.md:5", "workgraph agents work start/log"),
        rp.Line("a.md:6", "workgraph agents sync 2>&1 \\| grep x"),
        rp.Line("a.md:7", "workgraph agents no-such-command"),
    ]
    got = {r.line.origin: r for r in rp.replay(build_parser(), lines)}
    assert got["a.md:1"].outcome == "parses"
    assert got["a.md:2"].outcome == "parses"  # 'x' retried with a real choice
    assert "a.md:3" not in got  # not a command line
    assert got["a.md:4"].outcome == "mention"
    assert got["a.md:5"].argv[:3] == ("agents", "work", "start")  # the first one
    assert got["a.md:6"].outcome == "parses"
    assert got["a.md:7"].outcome == "fail"


def test_hub_lines_read_schedule_hooks_and_skills(tmp_path: Path) -> None:
    rp = load("cli_replay")
    (tmp_path / "schedule.json").write_text(
        json.dumps(
            {
                "jobs": {
                    "h": {
                        "steps": [
                            {"argv": ["/bin/workgraph", "agents", "health", "run"]}
                        ]
                    }
                }
            }
        )
    )
    (tmp_path / "hooks.json").write_text(json.dumps({"x": "workgraph agents doctor"}))
    (tmp_path / "skills" / "s").mkdir(parents=True)
    (tmp_path / "skills" / "s" / "SKILL.md").write_text(
        "Run `workgraph agents cap --chains`.\n"
    )
    texts = sorted(line.text for line in rp.hub_lines(tmp_path))
    assert texts == [
        "workgraph agents cap --chains",
        "workgraph agents doctor",
        "workgraph agents health run",
    ]


# --- the aliases added for consistency: the positional keeps working, the
# flag means the same, and a bare call keeps the old default ---------------

ALIASES = [
    (["agents", "health", "status"], "feature", "--feature", "study", ""),
    (["agents", "health", "features"], "feature", "--feature", "agents/", ""),
    (["agents", "study", "site", "index"], "host", "--host", "example.org", ""),
    (["agents", "study", "site", "status"], "host", "--host", "example.org", ""),
    (["agents", "study", "site", "alive"], "host", "--host", "example.org", ""),
    (["agents", "study", "site", "retry"], "host", "--host", "example.org", ""),
    (["agents", "study", "site", "rescore"], "host", "--host", "example.org", ""),
    (["agents", "study", "bookmarks", "companies"], "company", "--company", "acme", ""),
    (["agents", "study", "target", "plan"], "company", "--company", "acme", None),
    (["agents", "study", "target", "gate"], "company", "--company", "acme", None),
    (["agents", "study", "readiness"], "company", "--company", "acme", None),
    (["agents", "career", "offer", "rehearse"], "company", "--company", "acme", None),
    (["agents", "precommit", "install"], "repo", "--repo", "/r", "."),
    (["agents", "precommit", "run"], "repo", "--repo", "/r", "."),
    (["agents", "precommit", "baseline"], "repo", "--repo", "/r", "."),
    (["agents", "precommit", "status"], "repo", "--repo", "/r", "."),
    (["agents", "study", "tutor"], "concept", "--concept", "caching", ""),
]


def _parse(argv: list[str]) -> argparse.Namespace:
    return build_parser().parse_args(argv)


@pytest.mark.parametrize(("path", "dest", "flag", "value", "default"), ALIASES)
def test_a_positional_and_its_flag_alias_mean_the_same(
    path: list[str], dest: str, flag: str, value: str, default: str | None
) -> None:
    positional = _parse([*path, value])
    flagged = _parse([*path, flag, value])
    bare = _parse(path)
    assert getattr(positional, dest) == value
    assert vars(flagged) == vars(positional)
    assert getattr(bare, dest) == default  # what a bare call gave before


def test_max_sites_is_another_spelling_of_sites() -> None:
    base = ["agents", "study", "site", "index"]
    assert _parse([*base, "--max-sites", "2"]).sites == 2
    assert _parse([*base, "--sites", "2"]).sites == 2
    assert _parse(base).sites == 3
