# SPDX-License-Identifier: Apache-2.0
"""One X step of the daily presence run: kit, header, live check, score.

Self-repair: the kit and header are rewritten when deleted or out of date,
the bio is shortened to fit, a reader outage keeps the last good reading.
Self-improvement: the X score is kept as a trend (``improve.score_trend``)
and a fresh progress post is drafted every week there was work.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

from workgraph import clock
from workgraph.agents.career.presence import counters, improve, repair, settings
from workgraph.agents.career.presence.model import Profile
from workgraph.agents.career.presence.xprofile import header, kit, live
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic


@dataclass
class XResult:
    handle: str
    kit: kit.Kit
    drift: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    repairs: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    score: int | None = None
    failing: dict[str, str] = field(default_factory=dict)
    reading: str = ""
    kit_path: Path | None = None


def handle_of(conf: dict[str, object]) -> str:
    raw = str(conf.get("x_handle") or "").strip()
    raw = raw.rstrip("/").rsplit("/", 1)[-1]  # a profile URL works too
    return raw.lstrip("@")


def _write(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, text)
    return True


def run(
    paths: HubPaths,
    prof: Profile,
    login: str,
    now: dt.datetime | None = None,
    get: live.Get | None = None,
    render: header.Run | None = None,
) -> XResult | None:
    conf = settings.load(paths)
    handle = handle_of(conf)
    if not handle:
        return None
    now = now or clock.local()
    health = repair.load(paths)
    counters.fill_settings(conf, dict(health.get("counters") or {}))
    k = kit.build(prof, login, conf, now.date())
    out = XResult(handle, k, repairs=list(k.notes))
    folder = settings.presence_dir(paths)
    svg_path, png_path = folder / "x-header.svg", folder / "x-header.png"
    if _write(svg_path, header.svg(prof, conf["metrics"])) or not png_path.is_file():
        tool = header.to_png(svg_path, png_path, render or header._run)
        if not tool:
            out.problems.append(
                "no Chrome or Quick Look to make x-header.png; upload "
                f"{svg_path} after converting it to PNG"
            )
    reading = live.read(handle, str(conf["x_reader"]), health, now, get)
    repair.save(paths, health)
    if reading.problem:
        out.problems.append(reading.problem)
    if reading.live is not None:
        out.drift = live.drift(k, reading.live)
        out.score, out.failing = live.score(k, reading.live, now.date())
        out.suggestions += improve.score_trend(
            paths, out.score, out.failing, now.date().isoformat(), "x_score_history"
        )
        when = str(reading.live.get("read_at", ""))[:16].replace("T", " ")
        out.reading = (
            f"read {when}" if reading.fresh else f"{reading.note}; last read {when}"
        )
    else:
        out.reading = reading.note or "not read yet"
    out.kit_path = folder / "x-kit.md"
    _write(out.kit_path, kit.markdown(k, handle, out.drift, out.reading))
    for line in out.repairs:
        repair.log(paths, {"op": "x", "detail": line})
    return out
