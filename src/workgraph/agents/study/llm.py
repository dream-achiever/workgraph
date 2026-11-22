# SPDX-License-Identifier: Apache-2.0
"""The model-call basics every study module shares.

``Chat`` is ``(model, system, user, max_tokens) -> text`` so tests pass a fake.
A chat that also has ``.json(model, system, user, max_tokens, schema)`` gets
the JSON calls with a schema the runtime enforces (structured output).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

Chat = Callable[[str, str, str, int], str]
Log = Callable[[str], None]

_FENCE = re.compile(r"```diagram\s*(\{.*?\})\s*```", re.S)


def parse_json(text: str) -> dict[str, Any]:
    """The first JSON object in ``text`` (models sometimes add fences or prose)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the model reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError("model reply is not a JSON object")
    return obj


def split_answer(text: str) -> tuple[str, dict[str, Any] | None]:
    """Markdown answer without its diagram block, and the diagram spec if valid."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    spec = None
    match = _FENCE.search(text)
    if match:
        try:
            spec = parse_json(match.group(1))
        except ValueError:
            spec = None
        text = (text[: match.start()] + text[match.end() :]).strip()
    return text, spec


def _json_call(
    chat: Chat,
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One JSON object from ``model``; one retry with the parse error and twice
    the tokens (a cut-off reply is the usual cause). With ``schema`` and a chat
    that supports it, the runtime constrains the reply to that schema."""
    structured = getattr(chat, "json", None) if schema is not None else None

    def call(text: str, tokens: int) -> str:
        if structured is not None:
            return str(structured(model, system, text, tokens, schema))
        return chat(model, system, text, tokens)

    try:
        return parse_json(call(user, max_tokens))
    except ValueError as exc:
        fix = call(
            user + f"\nYour last reply was not valid JSON ({exc}). Reply with the "
            "complete JSON object only, every string closed.",
            max_tokens * 2,
        )
        return parse_json(fix)
