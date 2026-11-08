# SPDX-License-Identifier: Apache-2.0
"""Prompt triggers as data (ADR-0053).

``~/.agents/hooks.json`` may hold a ``triggers`` section::

    {"triggers": {
       "issue-triage": {
         "pattern": "\\\\b(OPS|INC)-[0-9]+\\\\b",
         "message": "Issue key(s) {matches}: load the triage skill first.",
         "ignore_paths": true,
         "ignore_agent_output": true,
         "case_sensitive": true
       }}}

When any trigger exists, ``agents sync`` installs one managed
``prompt_submit`` hook in every client that has hooks:
``python -m workgraph.agents.trigger --client <name>``. It reads the client's
hook JSON on stdin, looks only at the prompt, and prints the message of every
trigger that matches. No network, no LLM; any error prints nothing and exits
0, so a broken trigger never blocks a prompt.

Before matching, it removes what is not the developer's own words — the
cause of real false positives in the field:

- ``ignore_agent_output``: agent hand-backs and notices clients inject as a
  prompt (``<agent-message>``, ``<task-notification>``, ``<system-reminder>``,
  pasted-content blocks, "[Subagent hand-back]" / system notifications);
- ``ignore_paths``: path-like tokens, URLs and bare file names, so an issue key
  inside ``rca/OPS-12.md`` does not fire.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

MAX_MESSAGE = 2000
_AGENT_BLOCKS = (
    "agent-message",
    "task-notification",
    "system-reminder",
    "pasted_content",
)
_FILE_SUFFIXES = r"md|json|ya?ml|txt|log|java|kt|py|ts|tsx|js|go|rb|rs|sql|xml|toml"


def triggers_path(home: Path) -> Path:
    return home / ".agents" / "hooks.json"


def load_triggers(home: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(triggers_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("triggers") if isinstance(data, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for name, spec in (raw or {}).items():
        if not isinstance(spec, dict) or not isinstance(spec.get("pattern"), str):
            continue
        if not isinstance(spec.get("message"), str):
            continue
        try:
            re.compile(spec["pattern"])
        except re.error:
            continue
        out[str(name)] = spec
    return out


def clean_prompt(prompt: str, *, ignore_paths: bool, ignore_agent_output: bool) -> str:
    text = prompt
    if ignore_agent_output:
        for tag in _AGENT_BLOCKS:
            text = re.sub(rf"<{tag}\b[^>]*>.*?</{tag}>", " ", text, flags=re.S)
        if "[Subagent hand-back]" in text or text.lstrip().startswith(
            "[SYSTEM NOTIFICATION"
        ):
            return ""
    if ignore_paths:
        text = re.sub(r"\S*[/\\]\S*", " ", text)
        text = re.sub(rf"\S+\.({_FILE_SUFFIXES})\b", " ", text, flags=re.I)
    return text


def match_triggers(prompt: str, triggers: dict[str, dict[str, Any]]) -> list[str]:
    """The message of every trigger that matches, ``{matches}`` filled in."""
    out = []
    for spec in triggers.values():
        text = clean_prompt(
            prompt,
            ignore_paths=bool(spec.get("ignore_paths", True)),
            ignore_agent_output=bool(spec.get("ignore_agent_output", True)),
        )
        flags = 0 if spec.get("case_sensitive", True) else re.I
        found = sorted({m.group(0) for m in re.finditer(spec["pattern"], text, flags)})
        if found:
            out.append(
                spec["message"].replace("{matches}", ", ".join(found))[:MAX_MESSAGE]
            )
    return out


def main(argv: list[str] | None = None) -> int:
    del argv  # --client is accepted for symmetry with the guard; unused
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        prompt = payload.get("prompt") or payload.get("user_prompt") or ""
        if isinstance(prompt, str) and prompt:
            for message in match_triggers(prompt, load_triggers(Path.home())):
                print(message)
    except Exception:
        return 0
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
