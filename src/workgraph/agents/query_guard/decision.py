# SPDX-License-Identifier: Apache-2.0
"""What a store rule returns for one ``tools/call`` (ADR-0072)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Evaluate = Callable[[Any], "tuple[str, str]"]


@dataclass(frozen=True)
class Preflight:
    """A planner-only call sent to the server first.

    ``evaluate(result)`` returns ``("", "")`` to allow, else ``(rule, reason)``.
    """

    tool: str
    arguments: dict[str, Any]
    evaluate: Evaluate


@dataclass(frozen=True)
class Decision:
    """Refuse (``refusal`` set), forward with ``arguments`` rewritten, and/or
    run ``preflight`` first. ``note`` says what was rewritten."""

    refusal: str = ""
    rule: str = ""
    arguments: dict[str, Any] | None = None
    preflight: Preflight | None = None
    note: str = ""

    @staticmethod
    def allow() -> Decision:
        return Decision()

    @staticmethod
    def refuse(rule: str, reason: str) -> Decision:
        return Decision(refusal=reason, rule=rule)


def result_payload(result: Any) -> tuple[Any, str]:
    """``(structuredContent, joined text)`` of a tools/call result."""
    if not isinstance(result, dict):
        return None, ""
    texts = [
        c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict)
    ]
    return result.get("structuredContent"), "\n".join(
        t for t in texts if isinstance(t, str)
    )


def first_json(text: str, want: Callable[[Any], bool] | None = None) -> Any:
    """The first JSON object or array inside ``text`` (matching ``want``)."""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch not in "{[":
            continue
        try:
            obj, _ = decoder.raw_decode(text, i)
        except ValueError:
            continue
        if want is None or want(obj):
            return obj
    return None


def as_int(value: Any) -> int | None:
    """``value`` when it is a real integer (not a bool), else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None
