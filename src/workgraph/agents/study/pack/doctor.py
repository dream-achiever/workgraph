# SPDX-License-Identifier: Apache-2.0
"""``study doctor`` and ``study init``: what a new Mac needs, checked and fixed.

``checks`` returns one row per requirement (ok / warn / fail, what was found,
the exact command that fixes it). ``recommend`` sizes the local models to the
Mac's memory: a 20B writer plus four reviewers is right for 24 GB and up and
makes a 16 GB Mac swap. Nothing here downloads or changes anything; ``study init``
asks before it runs a fix.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from workgraph import report as _report

GB = 1024**3

# Model sets that fit a Mac's unified memory with room for the desktop.
# Three chat models of at least two families, so the judge is neither the
# writer nor a reviewer; one embedder for the notes and concept de-duplication.
TIERS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (0, ("qwen3.5:4b", "granite3.3:2b", "gemma3:4b", "qwen3-embedding:0.6b")),
    (16, ("qwen3.5:9b", "granite3.3:8b", "qwen3.5:4b", "qwen3-embedding:0.6b")),
    (
        24,
        (
            "gpt-oss:20b",
            "gemma4:12b",
            "qwen3.5:9b",
            "granite3.3:8b",
            "qwen3-embedding:0.6b",
        ),
    ),
)


@dataclass(frozen=True)
class Check:
    name: str
    state: str  # ok | warn | fail
    found: str
    fix: str = ""


def ram_gb(run: Callable[..., Any] = subprocess.run) -> int:
    try:
        out = run(
            ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5
        )
        return int(int(out.stdout.strip()) / GB)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def recommend(ram: int) -> tuple[str, ...]:
    """The largest tier whose memory floor ``ram`` (GB) reaches."""
    best = TIERS[0][1]
    for floor, names in TIERS:
        if ram >= floor:
            best = names
    return best


def checks(
    rt: Any,
    *,
    ram: int,
    browser: Any,
    scheduled: bool,
    notifier_app: bool,
    constrained_power: bool,
    battery_ok: bool = False,
    eval_left: int,
    per_answer_s: float | None,
    questions: int,
    budget_minutes: int,
    refs_online: bool = True,
    refs_cached: int = 0,
    judge: str = "",
    judge_proven: bool = False,
) -> list[Check]:
    from workgraph.agents.study.pack import models

    out: list[Check] = []
    try:
        version = rt.version()
        installed = rt.installed()
        out.append(Check("model runtime", "ok", f"{rt.label} {version}"))
    except Exception as exc:  # something else on the port: report it, never crash
        _report.exception("study", "checks", exc, expected=_report.MODEL_ERRORS)
        out.append(
            Check(
                "model runtime",
                "fail",
                f"not reachable: {str(exc)[:80]}",
                "install and start Ollama (https://ollama.com), then "
                "`workgraph agents models status`",
            )
        )
        installed = []
    installed = [m for m in installed if isinstance(m, dict)]
    names = {str(m.get("name") or m.get("model") or "") for m in installed}
    chat = models.chat_models(installed)
    families = {models.family(n) for n in chat}
    want = recommend(ram)
    missing = [n for n in want if n not in names]
    pull = " && ".join(f"workgraph agents models install {n}" for n in missing)
    if len(chat) >= 3 and len(families) >= 2:
        out.append(
            Check("chat models", "ok", f"{len(chat)} ({len(families)} families)")
        )
    else:
        out.append(
            Check(
                "chat models",
                "fail" if not chat else "warn",
                f"{len(chat)} installed, {len(families)} famil(ies): "
                "answers need 3 models of 2+ families for an independent judge",
                pull,
            )
        )
    has_embed = any("embed" in n.lower() for n in names)
    out.append(
        Check(
            "embedding model",
            "ok" if has_embed else "warn",
            "installed" if has_embed else "none: concepts may repeat, notes unused",
            "workgraph agents models install qwen3-embedding:0.6b",
        )
    )
    biggest = max((int(m.get("size") or 0) for m in installed), default=0) / GB
    fits = not ram or biggest <= ram * 0.6
    out.append(
        Check(
            "memory",
            "ok" if fits else "warn",
            f"{ram} GB RAM; largest model {biggest:.1f} GB; recommended for this "
            f"Mac: {', '.join(want)}",
            (
                ""
                if fits
                else "a smaller writer: workgraph agents study config --writer "
                + want[0]
            ),
        )
    )
    out.append(
        Check(
            "browser for cards",
            "ok" if browser else "fail",
            str(browser) if browser else "no Chromium-based browser found",
            "install Google Chrome, Brave, Edge or Chromium",
        )
    )
    out.append(
        Check(
            "notifications app",
            "ok" if notifier_app else "warn",
            "built" if notifier_app else "not built yet (built on the first card)",
            "workgraph agents study lockscreen --now",
        )
    )
    out.append(
        Check(
            "scheduled job",
            "ok" if scheduled else "warn",
            "installed" if scheduled else "not installed: no daily pack",
            "workgraph agents study schedule install",
        )
    )
    out.append(
        Check(
            "power",
            "warn" if constrained_power and not battery_ok else "ok",
            (
                (
                    "on battery: models run anyway (study config --on-battery on); "
                    "Low Power Mode still pauses them"
                )
                if constrained_power and battery_ok
                else (
                    "on battery or Low Power Mode: models wait for mains power "
                    "(run on battery: workgraph agents study config --on-battery on)"
                    if constrained_power
                    else "mains power"
                )
            ),
        )
    )
    out.append(
        Check(
            "model eval",
            "ok" if eval_left == 0 else "warn",
            (
                "every model measured"
                if eval_left == 0
                else (
                    "unknown: no local chat model answered"
                    if eval_left < 0
                    else f"{eval_left} measurement(s) left; the judge falls back to "
                    "family and size until done"
                )
            ),
            "workgraph agents study eval run",
        )
    )
    out.append(
        Check(
            "references",
            "ok" if refs_online else "warn",
            (
                f"on; {refs_cached} concept(s) cached"
                if refs_online
                else "off: answers are model-checked only, never source-backed"
            ),
            "" if refs_online else "workgraph agents study config --refs on",
        )
    )
    if judge:
        out.append(
            Check(
                "judge",
                "ok" if judge_proven else "warn",
                (
                    f"{judge} proven by the eval"
                    if judge_proven
                    else f"{judge} not proven yet: labels say so and no answer is "
                    "called source-backed"
                ),
                "" if judge_proven else "workgraph agents study eval run",
            )
        )
    if per_answer_s:
        minutes = per_answer_s * (questions + 1) / 60
        state = "ok" if not budget_minutes or minutes <= budget_minutes else "warn"
        out.append(
            Check(
                "pack time",
                state,
                f"about {minutes:.0f} min ({per_answer_s / 60:.1f} min per answer x "
                f"{questions + 1} incl. primer); budget {budget_minutes or '-'} min",
                (
                    ""
                    if state == "ok"
                    else "fewer questions: workgraph agents study config --questions 4"
                ),
            )
        )
    return out


def lines(rows: list[Check]) -> list[str]:
    mark = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}
    out = []
    for r in rows:
        out.append(f"{mark[r.state]}  {r.name:<18} {r.found}")
        if r.fix and r.state != "ok":
            out.append(f"      fix: {r.fix}")
    return out
