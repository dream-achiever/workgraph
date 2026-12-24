# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents cap``: scoped capability-map lookup
(replaces 'read CAPABILITIES.md')."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from workgraph.agents import capabilities
from workgraph.agents import capmap_lookup as cl
from workgraph.agents.context import HubPaths

CAP = {
    "chains": {
        "prod-issue-triage": {
            "when": "A Jira key from a production issue",
            "steps": [
                {
                    "use": "skill:omdr-oadr-triage",
                    "input": "Jira key",
                    "output": "scope",
                    "status": "ok",
                },
                {
                    "use": "mcp:gitlab",
                    "input": "tag",
                    "output": "deploys",
                    "status": "missing",
                },
            ],
        },
        "code-change-delivery": {"when": "You change code", "steps": []},
    },
    "skills": {
        "omdr-oadr-triage": {
            "description": "Campaign production triage",
            "path": "/s/x/SKILL.md",
            "mcp": ["Telecontext"],
            "skills": ["rca-fix-design"],
        },
        "rca-fix-design": {
            "description": "Fix design after an RCA",
            "mcp": [],
            "skills": [],
        },
    },
    "mcp_servers": {
        "Telecontext": {
            "transport": "http",
            "health": "ok",
            "notes": "Jira and Confluence",
        }
    },
    "mcp_used_by": {"Telecontext": ["omdr-oadr-triage"]},
}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path)
    hub.agents_dir.mkdir(parents=True, exist_ok=True)
    (hub.agents_dir / "capabilities.json").write_text(json.dumps(CAP))
    return hub


def parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    cl.add_cap_parser(parser.add_subparsers())
    return parser.parse_args(["cap", *argv])


def run(
    paths: HubPaths, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, str]:
    rc = cl.cmd_cap(parse(*argv), paths)
    return rc, capsys.readouterr().out


def test_chains_lists_one_line_each(paths, capsys):
    rc, out = run(paths, capsys, "--chains")
    assert rc == 0 and out.splitlines() == [
        "prod-issue-triage: A Jira key from a production issue",
        "code-change-delivery: You change code",
    ]


def test_one_chain_prints_ordered_steps_and_flags_non_ok(paths, capsys):
    rc, out = run(paths, capsys, "--chain", "prod-issue-triage")
    assert rc == 0
    assert "1. skill:omdr-oadr-triage  in: Jira key  out: scope" in out
    assert "2. mcp:gitlab" in out and "[missing]" in out
    assert "code-change-delivery" not in out  # only the slice asked for


def test_skill_and_mcp_slices(paths, capsys):
    rc, out = run(paths, capsys, "--skill", "omdr-oadr-triage")
    assert rc == 0 and "mcp: Telecontext" in out and "skills: rca-fix-design" in out
    rc, out = run(paths, capsys, "--mcp", "Telecontext")
    assert (
        rc == 0
        and "transport=http" in out
        and "used by skills: omdr-oadr-triage" in out
    )


def test_words_must_all_match_across_kinds(paths, capsys):
    rc, out = run(paths, capsys, "production", "triage")
    assert (
        rc == 0 and "chain prod-issue-triage" in out and "skill omdr-oadr-triage" in out
    )
    assert "rca-fix-design:" not in out


def test_skill_limit_says_how_many_more(paths, capsys):
    rc, out = run(paths, capsys, "design", "--limit", "0")
    assert rc == 0 and "1 more skill(s)" in out


@pytest.mark.parametrize(
    "argv", [("--chain", "nope"), ("--skill", "nope"), ("--mcp", "nope"), ("zzz",), ()]
)
def test_unknown_or_empty_exits_1(paths, capsys, argv):
    rc, out = run(paths, capsys, *argv)
    assert rc == 1 and "nothing matched" in out


def test_missing_or_broken_file_says_run_sync(tmp_path, capsys):
    hub = HubPaths(tmp_path)
    assert cl.cmd_cap(parse("--chains"), hub) == 1
    assert "workgraph agents sync" in capsys.readouterr().out
    hub.agents_dir.mkdir(parents=True, exist_ok=True)
    (hub.agents_dir / "capabilities.json").write_text("[1, 2]")
    assert cl.load(hub) == {}


def test_pointer_routes_to_scoped_lookup_not_whole_file():
    assert "workgraph agents cap --chains" in capabilities.POINTER
    assert "read `~/.agents/CAPABILITIES.md`. It lists" not in capabilities.POINTER
    assert (
        "Production safety" in capabilities.POINTER
    )  # the rest of the pointer is unchanged
