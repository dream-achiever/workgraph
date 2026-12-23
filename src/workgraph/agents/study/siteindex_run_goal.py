# SPDX-License-Identifier: Apache-2.0
"""What a goal-crawl run does around its sites (ADR-0077 §39.4).

``siteindex_run.run`` calls these only when there are goals:

- ``prepare``: build the coverage grid once, order the sites by how well
  they fill its gaps (``siteindex_planner``), give each goal its priority
  boost, and set up semantic scoring when it is on (an embedding model in
  the model hours, else the stored vectors only);
- ``after_site``: embed the site's new pages and score them again;
- ``finish``: save the semantic calibration, once a day mark articles kept
  on two sites (``siteindex_xdup``), once a week suggest new sources,
  measure the scorer against your marks and write the weekly report.

Without goals none of this runs and the crawl is the classic one.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
EMBED_PER_SITE = 120
CAL_PAGES = 2000  # pages the daily calibration looks at, spread over the sites


@dataclass
class Ctx:
    gaps: dict[str, float] = field(default_factory=dict)
    boost: dict[str, float] = field(default_factory=dict)
    thin: list[dict[str, Any]] = field(default_factory=list)  # siteindex_thin
    sem: Any = None
    embed: Any = None


def prepare(
    paths: HubPaths,
    cfg: Any,
    goals: list[Any],
    sites: list[dict[str, Any]],
    log: Log,
    embedder: Callable[..., Any] | None = None,
) -> tuple[list[dict[str, Any]], Ctx]:
    from workgraph.agents.study import siteindex_grid as gridmod
    from workgraph.agents.study import siteindex_planner as planner
    from workgraph.agents.study import siteindex_semantic as semantic
    from workgraph.agents.study import siteindex_thin as thinmod

    ctx = Ctx()
    if not goals:
        return sites, ctx
    grid = gridmod.build(paths, goals)
    ctx.gaps = gridmod.gaps(grid)
    ctx.boost = planner.boosts(ctx.gaps)
    from workgraph.agents.study import siteindex_coverage as covmod

    gaps = covmod.uncovered(paths, goals)  # what `site coverage` lists as gaps
    ctx.thin = thinmod.from_grid(grid, goals, gaps)
    sites = planner.order(paths, sites, ctx.gaps, thinmod.empty(grid, goals, gaps))
    top = sorted(ctx.gaps.items(), key=lambda x: -x[1])[:3]
    if top:
        log("site plan: biggest gaps " + ", ".join(f"{g} {v:.2f}" for g, v in top))
    fill = [s for s in sites[:5] if s.get("fills")]
    if fill:
        log(
            "site plan: empty topics first: "
            + "; ".join(f"{s['host']} ({', '.join(s['fills'])})" for s in fill)
        )
    if getattr(cfg, "site_goal_semantic", False):
        models = getattr(cfg, "models", {}) or {}
        embed, model, why = (embedder or semantic.embedder)(
            paths, str(models.get("embedder") or "")
        )
        if embed is not None:
            ctx.sem, ctx.embed = semantic.Semantic.load(paths, model), embed
            try:
                n = ctx.sem.ensure_topics(goals, embed)
                if n:
                    log(f"semantic: {n} goal topics embedded ({model})")
            except Exception as exc:
                _report.exception(
                    "study-sites", "prepare", exc, expected=_report.MODEL_ERRORS
                )
                log(f"semantic: topics not embedded ({type(exc).__name__})")
                ctx.embed = None
        else:
            ctx.sem = semantic.Semantic.last(paths)
            log(f"semantic: no new vectors this run ({why})")
    return sites, ctx


def after_site(paths: HubPaths, host: str, goals: list[Any], ctx: Ctx, log: Log) -> int:
    """Embed and score again the site's pages without a vector."""
    from workgraph.agents.study import siteindex_semantic as semantic

    if ctx.embed is None or ctx.sem is None:
        return 0
    try:
        with store.connect(paths, host) as con:
            urls = semantic.embed_pages(con, ctx.sem, ctx.embed, EMBED_PER_SITE)
            up = semantic.rescore_pages(con, goals, ctx.sem, urls)
    except Exception as exc:
        _report.exception(
            "study-sites", "after_site", exc, expected=_report.MODEL_ERRORS
        )
        log(f"site {host}: semantic scoring stopped ({type(exc).__name__})")
        ctx.embed = None
        return 0
    if urls:
        log(f"site {host}: {len(urls)} pages scored by meaning, {up} now relevant")
    return len(urls)


def _stamp(paths: HubPaths) -> dict[str, str]:
    try:
        data = json.loads((store.root(paths) / "upkeep.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _set_stamp(paths: HubPaths, key: str, day: str) -> None:
    data = _stamp(paths)
    data[key] = day
    p = store.root(paths) / "upkeep.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def finish(
    paths: HubPaths, goals: list[Any], ctx: Ctx, today: dt.date, log: Log
) -> dict[str, Any]:
    from workgraph.agents.study import siteindex_gold as gold
    from workgraph.agents.study import siteindex_semantic as semantic
    from workgraph.agents.study import siteindex_sources as sources
    from workgraph.agents.study import siteindex_weekly as weekly
    from workgraph.agents.study import siteindex_xdup as xdup

    out: dict[str, Any] = {}
    if not goals:
        return out
    day = today.isoformat()
    stamps = _stamp(paths)
    if ctx.embed is not None and ctx.sem is not None:
        # once a day per model and topic set, on a spread sample: every run
        # compared up to 40,000 pages with every topic (300 s with the Mac
        # busy) and ran the job into its time limit (2026-12-22)
        done = f"{day} {len(ctx.sem.topics)}"
        if stamps.get(f"calibrate {ctx.sem.model}") != done:
            hosts = store.hosts(paths)
            each = max(1, -(-CAL_PAGES // max(1, len(hosts))))
            vecs: list[list[float]] = []
            for h in hosts:
                with store.connect(paths, h, create=False) as con:
                    vecs += semantic.some_vecs(con, ctx.sem.model, each)
            ctx.sem.calibrate(goals, vecs)
            _set_stamp(paths, f"calibrate {ctx.sem.model}", done)
        ctx.sem.save(paths)
    if stamps.get("xdup") != day:
        out["xdup"] = xdup.mark(paths)
        _set_stamp(paths, "xdup", day)
        if out["xdup"]["marked"]:
            log(f"same article on two sites: {out['xdup']['marked']} copies marked")
    if weekly.due(paths, today):
        found = sources.discover(paths, goals, today)
        result = gold.evaluate(paths, goals, ctx.sem)
        prev = gold.history(paths)
        bad = gold.regressed(result, prev[-1] if prev else None)
        if result["labels"]:
            gold.record(paths, result, today)
        p = weekly.write(paths, weekly.build(paths, goals, today, result))
        out["weekly"] = str(p)
        log(
            f"weekly goal report: {p} ({len(found)} new sources suggested)"
            + (f"; scorer worse: {'; '.join(bad)}" if bad else "")
        )
    return out
