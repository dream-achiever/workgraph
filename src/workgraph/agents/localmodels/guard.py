# SPDX-License-Identifier: Apache-2.0
"""One guarded call path for every local-model call (local-model guardrails LG1).

:func:`backend.make_runtime` hands every runtime to :func:`install`, so each
``chat`` and ``embed`` in workgraph (study, evolve, brief, career, site review,
bench, delegate) passes through here. Two guards live in this one place:

- **Input budget (LG3).** The prompt size is estimated before the call. When
  even a generous estimate is larger than ``num_ctx``, the runtime would cut it
  silently and could drop the instructions, so the call is refused with
  :class:`PromptTooLong` naming the sizes. A prompt that only crowds out the
  answer (``num_ctx - max_tokens``) runs as before and the usage row says so.
- **Usage row (LG7).** One line per call in ``~/.agents/models/usage.jsonl``:
  feature, call, model, outcome (ok, timeout, refused, error), seconds, answer
  tokens, estimated prompt tokens and whether the prompt was over budget.
  Never prompt or answer text. ``workgraph agents models usage`` reads it.

The guard wraps ``chat`` and ``embed`` on the runtime instance, so the object
keeps its type and signature: code that checks ``isinstance(rt, Ollama)`` or
``HoursGate`` and fakes that take fewer keywords work unchanged.
``WORKGRAPH_MODELS_GUARD=0`` turns the guard off.
"""

from __future__ import annotations

import json
import math
import os
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels.runtime import ModelRuntimeError

CHARS_PER_TOKEN = 3.5  # usual estimate: a little high for English, so cautious
SURE_CHARS_PER_TOKEN = 4.5  # refuse only when even this optimistic count overflows
MARGIN_TOKENS = 64  # chat template and the date line
OFF_ENV = "WORKGRAPH_MODELS_GUARD"


class PromptTooLong(ModelRuntimeError):
    """The prompt is larger than the model's context: the runtime would cut it."""


def usage_path(paths: HubPaths) -> Any:
    return paths.agents_dir / "models" / "usage.jsonl"


def estimate_tokens(chars: int, per_token: float = CHARS_PER_TOKEN) -> int:
    return math.ceil(chars / per_token) + MARGIN_TOKENS if chars else 0


def _prompt_chars(system: str, user: str, messages: list[dict[str, str]] | None) -> int:
    if messages:
        return sum(len(str(m.get("content") or "")) for m in messages)
    return len(system or "") + len(user or "")


def check_budget(chars: int, num_ctx: int, max_tokens: int) -> tuple[int, bool]:
    """Estimated prompt tokens and whether they crowd out the answer.

    Raises :class:`PromptTooLong` when the prompt alone cannot fit ``num_ctx``.
    """
    est = estimate_tokens(chars)
    if num_ctx > 0 and estimate_tokens(chars, SURE_CHARS_PER_TOKEN) > num_ctx:
        raise PromptTooLong(
            f"prompt is about {est} tokens ({chars} characters) but the model "
            f"context is {num_ctx}; the runtime would cut it silently. Shorten "
            "or split the input, or raise num_ctx."
        )
    return est, bool(num_ctx > 0 and est > num_ctx - max(0, max_tokens))


def feature_of(module: str) -> str:
    """The feature a module belongs to, for the usage rows.

    ``workgraph.agents.study.cli`` -> ``study``;
    ``workgraph.agents.localmodels.delegate`` -> ``delegate``.
    """
    parts = module.split(".")
    if parts[:2] == ["workgraph", "agents"] and len(parts) > 2:
        if parts[2] == "localmodels" and len(parts) > 3:
            return parts[3]
        return parts[2]
    return parts[-1] if module and module != "__main__" else "unknown"


def _outcome(exc: BaseException) -> str:
    if isinstance(exc, PromptTooLong):
        return "refused"
    name = type(exc).__name__
    if name in ("OutsideModelHours", "CloudModelRefused"):
        return "refused"
    text = f"{exc} {exc.__cause__ or ''}".lower()
    if isinstance(exc, TimeoutError) or isinstance(exc.__cause__, TimeoutError):
        return "timeout"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    return "error"


def write_row(paths: HubPaths, row: dict[str, Any]) -> None:
    path = usage_path(paths)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass  # a usage row never fails a model call


def _row(feature: str, call: str, model: str, **extra: Any) -> dict[str, Any]:
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "src": "guard",
        "feature": feature,
        "call": call,
        "model": model,
        **extra,
    }


def install(rt: Any, paths: HubPaths, feature: str = "unknown") -> Any:
    """Guard ``rt.chat`` and ``rt.embed`` in place; returns ``rt``. Idempotent."""
    if os.environ.get(OFF_ENV, "").strip() in ("0", "off", "false", "no"):
        return rt
    if getattr(rt, "_wg_guard", None):
        rt._wg_guard["feature"] = feature
        return rt
    state = {"feature": feature or "unknown"}
    chat: Callable[..., dict[str, Any]] = rt.chat
    embed: Callable[..., list[list[float]]] = rt.embed

    def guarded_chat(model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        num_ctx = int(kw.get("num_ctx") or 0)
        max_tokens = int(kw.get("max_tokens") or 0)
        chars = _prompt_chars(system, user, kw.get("messages"))
        base = {"num_ctx": num_ctx, "prompt_tokens": estimate_tokens(chars)}
        start = time.monotonic()
        try:
            _, over = check_budget(chars, num_ctx, max_tokens)
            answer = chat(model, system, user, **kw)
        except Exception as exc:
            write_row(
                paths,
                _row(
                    state["feature"],
                    "chat",
                    model,
                    **base,
                    outcome=_outcome(exc),
                    error=type(exc).__name__,
                    seconds=round(time.monotonic() - start, 1),
                ),
            )
            raise
        write_row(
            paths,
            _row(
                state["feature"],
                "chat",
                model,
                **base,
                outcome="ok",
                over_budget=over,
                seconds=answer.get("seconds", round(time.monotonic() - start, 1)),
                tokens=int(answer.get("tokens") or 0),
            ),
        )
        return answer

    def guarded_embed(
        model: str, texts: list[str], timeout: float
    ) -> list[list[float]]:
        base = {
            "inputs": len(texts),
            "prompt_tokens": estimate_tokens(sum(len(t) for t in texts)),
        }
        start = time.monotonic()
        try:
            out = embed(model, texts, timeout)
        except Exception as exc:
            write_row(
                paths,
                _row(
                    state["feature"],
                    "embed",
                    model,
                    **base,
                    outcome=_outcome(exc),
                    error=type(exc).__name__,
                    seconds=round(time.monotonic() - start, 1),
                ),
            )
            raise
        write_row(
            paths,
            _row(
                state["feature"],
                "embed",
                model,
                **base,
                outcome="ok",
                seconds=round(time.monotonic() - start, 1),
            ),
        )
        return out

    rt.chat = guarded_chat
    rt.embed = guarded_embed
    rt._wg_guard = state
    return rt


# ---- reading the rows --------------------------------------------------------


def read_rows(paths: HubPaths, since: str = "") -> list[dict[str, Any]]:
    """Guard rows at or after ``since`` (ISO date or time prefix)."""
    path = usage_path(paths)
    rows: list[dict[str, Any]] = []
    try:
        lines: Iterable[str] = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("src") != "guard":
            continue  # delegate's own rows predate the guard
        if since and str(row.get("at", "")) < since:
            continue
        rows.append(row)
    return rows


def summary(rows: list[dict[str, Any]], by: str = "feature") -> list[dict[str, Any]]:
    """Calls, outcomes, time and over-budget count per ``by`` key."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[str(r.get(by) or "unknown")].append(r)
    out = []
    for key, rs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        outcomes = Counter(str(r.get("outcome") or "?") for r in rs)
        out.append(
            {
                by: key,
                "calls": len(rs),
                **{
                    k: outcomes.get(k, 0) for k in ("ok", "timeout", "refused", "error")
                },
                "over_budget": sum(1 for r in rs if r.get("over_budget")),
                "seconds": round(sum(float(r.get("seconds") or 0) for r in rs), 1),
                "tokens": sum(int(r.get("tokens") or 0) for r in rs),
            }
        )
    return out
