# SPDX-License-Identifier: Apache-2.0
"""What the prompt hook tells the agent, and when (once per 10% band)."""

from __future__ import annotations

from typing import Any

from workgraph.agents.handoff.assess import Assessment

CAPSULE_CMD = "workgraph agents handoff capsule --summary-file <file>"


def should_emit(a: Assessment, state: dict[str, Any]) -> bool:
    """``warn`` once per 10% band (or every 10 prompts); ``handoff`` every prompt
    until the chat ends."""
    if a.level == "ok":
        return False
    if a.level == "handoff":
        return True
    band = a.pct // 10
    if (
        state.get("warn_band") == band
        and int(state.get("warn_turns", 0)) + 10 > a.turns
    ):
        return False
    state.update(warn_band=band, warn_turns=a.turns)
    return True


def text(a: Assessment, state: dict[str, Any]) -> str:
    head = (
        f'<context_handoff level="{a.level}" tokens="{a.tokens // 1000}k/'
        f'{a.window // 1000}k" reasons="{"; ".join(a.reasons)}">'
    )
    if a.level == "warn":
        return (
            f"{head}\nThis chat is getting long. Keep answers focused; if a new task "
            "starts, hand off first (skill `context-handoff`).\n</context_handoff>"
        )
    if state.get("capsule"):
        return (
            f"{head}\nA capsule is ready: {state['capsule']}. Finish this reply, then "
            "tell the developer to start a new chat (Claude Code: /clear); it loads "
            "the capsule automatically.\n</context_handoff>"
        )
    return (
        f"{head}\nQuality may drop in this chat. Before other work in this reply "
        "(skill `context-handoff`):\n"
        "1. Update the work item: `workgraph agents work log <id> --done … --next … "
        "--gap …` (start one if none).\n"
        "2. Write a 10-15 line summary (goal, decisions, state, next step, open "
        f"questions) to a temp file and run\n   `{CAPSULE_CMD}`.\n"
        "3. Tell the developer to start a new chat (Claude Code: /clear); the "
        "capsule loads automatically.\n</context_handoff>"
    )
