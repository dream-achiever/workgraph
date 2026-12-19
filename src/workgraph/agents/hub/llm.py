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

# what a failed model call raises: a bad reply (ValueError), the runtime
# (ModelRuntimeError is a RuntimeError: timeout, model missing) or the socket
MODEL_ERRORS: tuple[type[Exception], ...] = (ValueError, RuntimeError, OSError)


def strs(value: Any) -> list[str]:
    """A model field that should be a list of strings: a lone string is one
    item (never split into characters), anything else non-list is empty."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(v) for v in value if v is not None and str(v).strip()]
    return []


def strip_think(text: str) -> str:
    """``text`` without reasoning: closed ``<think>`` blocks, a block cut off
    before ``</think>`` (everything after it is thinking), and a leading
    block whose opening tag the model left out."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "<think>" in text:
        text = text[: text.index("<think>")]
    if "</think>" in text:
        text = text[text.rindex("</think>") + len("</think>") :]
    return text


def parse_json(text: str) -> dict[str, Any]:
    """The first JSON object in ``text`` (models sometimes add fences or prose)."""
    text = strip_think(text)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the model reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError("model reply is not a JSON object")
    return obj


def split_answer(text: str) -> tuple[str, dict[str, Any] | None]:
    """Markdown answer without its diagram block, and the diagram spec if valid."""
    text = strip_think(text).strip()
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
