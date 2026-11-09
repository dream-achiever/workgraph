# SPDX-License-Identifier: Apache-2.0
"""Repo-scoped prompt reminders: a trigger with ``repos`` and no ``pattern``
fires on every prompt the developer types inside that repo, first."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workgraph.agents import guard, trigger

PURPOSE = "I am building workgraph for the entire world."


def _registry(home: Path, triggers: dict[str, object]) -> None:
    (home / ".agents").mkdir(parents=True, exist_ok=True)
    (home / ".agents/hooks.json").write_text(json.dumps({"triggers": triggers}))


def test_reminder_fires_first_and_only_inside_the_repo(tmp_path: Path) -> None:
    repo, other = tmp_path / "workgraph", tmp_path / "other"
    (repo / "src").mkdir(parents=True)
    other.mkdir()
    _registry(
        tmp_path,
        {
            "triage": {"pattern": r"\bOPS-\d+\b", "message": "triage {matches}"},
            "purpose": {"message": PURPOSE, "repos": [str(repo)], "first": True},
        },
    )
    loaded = trigger.load_triggers(tmp_path)
    assert set(loaded) == {"triage", "purpose"}
    out = trigger.match_triggers("fix OPS-1 now", loaded, repo / "src")
    assert out == [PURPOSE, "triage OPS-1"]
    assert trigger.match_triggers("fix it", loaded, other) == []
    assert trigger.match_triggers("fix it", loaded, None) == []


def test_reminder_skips_agent_notifications(tmp_path: Path) -> None:
    spec = {"p": {"message": PURPOSE, "repos": [str(tmp_path)]}}
    note = "<task-notification>done</task-notification>"
    assert trigger.match_triggers(note, spec, tmp_path) == []
    assert trigger.match_triggers("[Subagent hand-back] x", spec, tmp_path) == []


def test_prompt_cwd_from_each_client_payload(tmp_path: Path) -> None:
    assert trigger.prompt_cwd({"cwd": str(tmp_path)}) == tmp_path
    assert trigger.prompt_cwd({"workspace_roots": [str(tmp_path)]}) == tmp_path
    assert trigger.prompt_cwd({}) == Path.cwd()


def test_add_list_remove(tmp_path: Path) -> None:
    trigger.add_trigger(tmp_path, "purpose", PURPOSE, repos=[str(tmp_path)], first=True)
    assert trigger.load_triggers(tmp_path)["purpose"]["first"] is True
    with pytest.raises(ValueError, match="pattern"):
        trigger.add_trigger(tmp_path, "x", "msg")
    with pytest.raises(ValueError, match="secret"):
        trigger.add_trigger(tmp_path, "x", "token=ghp_" + "a" * 36, repos=["/r"])
    assert trigger.remove_trigger(tmp_path, "purpose") is True
    assert trigger.load_triggers(tmp_path) == {}


def test_trigger_changes_are_human_only() -> None:
    sev = guard.classify_shell(
        "workgraph agents trigger add p --message m --repo .", {}
    )
    assert sev.severity == "ask"
    assert guard.classify_shell("workgraph agents trigger list", {}).severity == "allow"
