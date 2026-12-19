# SPDX-License-Identifier: Apache-2.0
"""Name an unknown feature failure with a local model (ADR-0098).

A failure no remedies row matches is shown to a local model with the list
of known cause names; the model picks one (a JSON enum, nothing else) and
says why in one line. The answer is saved per fingerprint in
``~/.agents/health/triage.json``, so a failure is asked about once.

The model only names a cause. What happens next is decided by the rules in
``autofix.py``: an allow-listed repair, a run again later, or "needs you"
with the file:line. Local models only (ADR-0092), inside the model hours
(ADR-0087/0089); outside them nothing is asked and nothing waits.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

MAX_PER_RUN = 5
MAX_MODEL_BYTES = 12_000_000_000  # a model that loads beside the others
# kinds beyond the remedies table, with what the fixer does about them
EXTRA = {
    "transient-error": "A passing outage (network, a busy service). The "
    "fixer runs the command again later.",
    "config-error": "A setting, file or login is wrong or missing. Fix the "
    "setting the message names; the feature is not broken.",
    "code-bug": "A bug in workgraph. Needs a code change at the file:line "
    "shown; `workgraph agents health brief ID` writes the prompt for an agent.",
}
SYSTEM = (
    "You sort software failures. Pick the one cause name that fits the "
    "failure best. Answer only with JSON."
)

Ask = Callable[[str, str, list[str]], dict[str, Any]]  # (system, user, names)


def triage_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "triage.json"


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(triage_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(paths: HubPaths, data: dict[str, dict[str, Any]]) -> None:
    path = triage_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    keep = dict(sorted(data.items(), key=lambda kv: str(kv[1].get("at")))[-500:])
    write_text_atomic(path, json.dumps(keep, indent=1, sort_keys=True))


def choices(paths: HubPaths) -> dict[str, str]:
    """Cause name -> advice: every remedies row, then :data:`EXTRA`."""
    from workgraph.agents.schedule import remedies

    rows = remedies.load_rows(paths)
    out = {str(r.get("name")): str(r.get("remedy")) for r, _ in rows}
    return out | EXTRA


def prompt(e: dict[str, Any], names: dict[str, str]) -> str:
    listed = "\n".join(f"- {n}: {t[:140]}" for n, t in names.items())
    return (
        f"Feature: {e.get('path')}\n"
        f"Error type: {e.get('kind')}\n"
        f"Message: {str(e.get('msg', ''))[:300]}\n"
        f"Code line: {e.get('where') or e.get('origin') or 'unknown'}\n\n"
        f"Cause names:\n{listed}\n\n"
        'Reply as {"name": "<one cause name>", "why": "<one short sentence>"}.'
    )


def default_ask(paths: HubPaths) -> Ask | None:
    """A local chat model behind the model-hours gate, or None."""
    try:
        from workgraph.agents.hub import model_hours as hours
        from workgraph.agents.localmodels.backend import make_runtime
        from workgraph.agents.localmodels.runtime import is_cloud_tag

        if not hours.allowed(paths):
            return None
        rt = make_runtime(paths)
        models = [
            m for m in rt.installed()
            if "embed" not in str(m.get("name", "")).lower()
            and not is_cloud_tag(str(m.get("name", "")))
            and int(m.get("size") or 0) <= MAX_MODEL_BYTES
        ]  # fmt: skip
    except Exception:  # c) no runtime or refused: triage waits, recorded
        from workgraph import report

        report.exception(
            "health",
            "list local models for triage",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return None
    if not models:
        return None
    model = str(max(models, key=lambda m: int(m.get("size") or 0))["name"])

    def ask(system: str, user: str, names: list[str]) -> dict[str, Any]:
        fmt = {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": names},
                           "why": {"type": "string"}},
            "required": ["name", "why"],
        }  # fmt: skip
        r = rt.chat(model, system, user, max_tokens=200, num_ctx=4096,
                    timeout=120, fmt=fmt)  # fmt: skip
        got = json.loads(str(r.get("text") or "{}"))
        return (got if isinstance(got, dict) else {}) | {"model": model}

    return ask


def run(
    paths: HubPaths,
    unknown: list[dict[str, Any]],
    now: dt.datetime,
    ask: Ask | None = None,
) -> dict[str, dict[str, Any]]:
    """Ask about failures not asked before; returns the new answers."""
    data = load(paths)
    todo = [e for e in unknown if e.get("fp") and str(e["fp"]) not in data]
    if not todo:
        return {}
    ask = ask or default_ask(paths)
    if ask is None:
        return {}
    names = choices(paths)
    new: dict[str, dict[str, Any]] = {}
    for e in todo[:MAX_PER_RUN]:
        try:
            got = ask(SYSTEM, prompt(e, names), list(names))
        except Exception:  # c) a failing model is skipped, asked next run
            from workgraph import report

            report.exception(
                "health",
                "triage a failure with a local model",
                handled=report.Handled.ISOLATE,
            )
            continue
        name = str(got.get("name") or "")
        if name not in names:
            continue  # off the list: never trusted
        why = " ".join(str(got.get("why") or "").split())[:200]
        new[str(e["fp"])] = {
            "name": name,
            "advice": names[name] + (f" (local model: {why})" if why else ""),
            "why": why,
            "model": str(got.get("model") or ""),
            "path": str(e.get("path")),
            "at": now.isoformat(timespec="seconds"),
        }
    if new:
        _save(paths, data | new)
        from workgraph.agents.health import audit

        for fp, t in new.items():
            audit.record(paths, "triage", fp=fp, path=t["path"], name=t["name"],
                         model=t["model"], why=t["why"])  # fmt: skip
    return new
