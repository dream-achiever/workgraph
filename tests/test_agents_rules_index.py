# SPDX-License-Identifier: Apache-2.0
"""Rules on request (~/.agents/rules/*.md): index in AGENTS.md + Cursor/VS Code
on-request rule files."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, run_sync
from workgraph.agents import rules_index as ri

VSCODE = "Library/Application Support/Code/User/prompts"


class FakeRunner:
    def __call__(
        self, argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return subprocess.run(
                list(argv), capture_output=True, text=True, check=False, **kwargs
            )
        return subprocess.CompletedProcess(list(argv), 0, "", "")


@pytest.fixture(autouse=True)
def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    monkeypatch.setattr("workgraph.agents.sync.shutil.which", lambda _n: None)


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.registry.parent.mkdir(parents=True, exist_ok=True)
    paths.registry.write_text(json.dumps({"servers": {}}))
    paths.instructions.parent.mkdir(parents=True, exist_ok=True)
    paths.instructions.write_text("# Core\nalways safe\n")
    return paths


def _sync(paths: HubPaths) -> Any:
    return run_sync(paths, run=FakeRunner(), claude_bin="claude", projects=False)


def _rule(paths: HubPaths, slug: str, text: str) -> None:
    folder = paths.agents_dir / "rules"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{slug}.md").write_text(text)


def test_no_rules_folder_changes_nothing(hub: HubPaths) -> None:
    _sync(hub)
    assert "RULES-INDEX" not in hub.instructions.read_text()
    rules = hub.home / ".cursor/rules"
    assert sorted(p.name for p in rules.iterdir()) == [
        "central-agents.mdc"
    ]  # old behaviour
    assert "alwaysApply: true" in (rules / "central-agents.mdc").read_text()


def test_rules_get_index_and_on_request_files(hub: HubPaths) -> None:
    _rule(
        hub,
        "pay",
        '---\ndescription: "Any pay or job \\"offer\\" question"\n---\n\n'
        "## Rule: pay\n\nAsk first.\n",
    )
    _rule(
        hub, "clock", "## Rule: the laptop clock\n\nUse date.\n"
    )  # no front matter: indexed by heading
    _sync(hub)
    core = hub.instructions.read_text()
    assert core.startswith("# Core\nalways safe\n")
    assert '- Any pay or job "offer" question → `~/.agents/rules/pay.md`' in core
    assert "- the laptop clock → `~/.agents/rules/clock.md`" in core
    cursor = (hub.home / ".cursor/rules/central-rule-pay.mdc").read_text()
    assert "alwaysApply: false" in cursor and cursor.endswith(
        "## Rule: pay\n\nAsk first.\n"
    )
    assert json.loads(cursor.splitlines()[1].removeprefix("description: ")).startswith(
        'Any pay or job "offer"'
    )
    central = (hub.home / ".cursor/rules/central-agents.mdc").read_text()
    assert (
        "alwaysApply: true" in central and "rules/pay.md" in central
    )  # the core carries the index
    assert "Ask first." not in central  # the rule body is not always on
    vs = (hub.home / VSCODE / "central-rule-clock.instructions.md").read_text()
    assert "applyTo" not in vs and vs.startswith("---\ndescription: ")
    assert (
        "rules/pay.md" in (hub.home / ".codex/AGENTS.md").read_text()
    )  # block clients get the index


def test_index_is_replaced_in_place_and_idempotent(hub: HubPaths) -> None:
    hub.instructions.write_text(f"# Core\n\n{ri.START}\nstale-line\n{ri.END}\n\ntail\n")
    _rule(hub, "a", '---\ndescription: "A trigger"\n---\nbody\n')
    _sync(hub)
    first = hub.instructions.read_text()
    assert first.count("RULES-INDEX:START") == 1 and "stale-line" not in first
    assert first.index("A trigger") < first.index("tail")
    _sync(hub)
    assert hub.instructions.read_text() == first


def test_stale_generated_rule_is_reported_not_deleted(hub: HubPaths) -> None:
    _rule(hub, "a", '---\ndescription: "A"\n---\nbody\n')
    stale = hub.home / ".cursor/rules/central-rule-gone.mdc"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("x")
    report = _sync(hub)
    assert stale.exists() and any("central-rule-gone.mdc" in w for w in report.warnings)


def test_load_rules_reads_quoted_and_plain_descriptions(hub: HubPaths) -> None:
    _rule(hub, "q", "---\ndescription: 'single quoted'\n---\nb\n")
    _rule(hub, "bad", '---\ndescription: "broken \\x"\n---\nb\n')
    got = {r.slug: r.description for r in ri.load_rules(hub)}
    assert got == {"q": "single quoted", "bad": "broken \\x"}
