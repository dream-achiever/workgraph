# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads``: run, fresh and prepare.

Split out of :mod:`workgraph.agents.career.cli_leads` with no change in
behaviour; ``cli_leads`` still exposes every name. Shared helpers are read
through ``base`` (that module) at call time, so a test that replaces one
there still reaches this code.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from typing import Any

from workgraph.agents.career.leads import (
    applylink,
    board,
    digest,
    fetch,
    fresh_hold,
    runner,
    serve,
)
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import fresh as freshmod
from workgraph.agents.career.leads.normalize import minutes_since
from workgraph.agents.context import HubPaths


def _run(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    from workgraph.agents.career import cli as career_cli

    model = None
    if cfg.use_model and not args.no_model and not base.models_open(paths):
        base._log("model hours closed: rules only (no local model is asked)")
    elif cfg.use_model and not args.no_model:
        m = career_cli.try_models(paths, career_cfg)
        model = (m[0], m[1]) if m else None
    # boards found while looking up direct forms join today's sources
    cfg.companies = list(dict.fromkeys([*cfg.companies, *applylink.discovered(paths)]))
    res = runner.run(
        paths,
        cfg,
        model=model,
        alive=None if args.no_links else fetch.alive,
        log=base._log,
        boards=base.bookmarked_boards(paths, cfg),
    )
    day = dt.date.fromisoformat(res.day)
    md, leads = base.write_outputs(paths, cfg, day)
    if leads and not args.no_links:
        get = fetch.cached(lcfg.leads_dir(paths) / "cache", 7 * 86400)
        found = applylink.resolve_many(
            paths, leads, get, searcher=base.searcher(paths, cfg)
        )
        direct = sum(1 for x in found.values() if x.direct)
        base._log(f"direct application forms: {direct} of {len(leads)}")
    if cfg.tailor and leads:
        made = base.tailor_leads(paths, cfg, leads)
        out = base.tailored_dir(paths, cfg)
        base._log(f"tailored résumés: {len(made)} of {len(leads)} in {out}")
    if cfg.queue_size:  # drafts too when the model hours are open
        base.queue_step(paths, cfg, models=not args.no_model)
    errors = [k for k, v in res.status.items() if v.startswith("error")]
    ai = sum(1 for x in leads if digest.is_ai(x))
    summary = (
        f"{res.day}: {res.fetched} fetched, {res.unique} unique, {len(res.kept)} kept, "
        f"{len(leads)} new ({ai} AI); "
        f"model {res.model or 'none'} read {res.model_read}; "
        f"{res.dead} dead link(s); {len(errors)} source error(s)"
    )
    if args.quiet:
        print(summary)
    else:
        print(md.read_text(encoding="utf-8"))
        print(summary)
        print(f"board: {serve.url(cfg)} (`career leads open`)")
    if args.notify and cfg.notify:
        note = digest.notification(leads)
        if note:
            from workgraph.agents.hub import notifier

            try:
                if not notifier.post(paths, [note]) and notifier.in_quiet(paths):
                    base._log("quiet hours: the notification is posted when they end")
            except (RuntimeError, OSError) as exc:
                base._log(f"notification failed: {exc}")
    ok = len(errors) < max(1, len(res.status))
    return 0 if ok else 1  # fail only when every source failed


def _prepare(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if not cfg.queue_size:
        print("the apply queue is off: `career leads config --queue-size 10`")
        return 0
    if args.scheduled:
        from workgraph.agents.hub import model_hours as hours

        hours.mark_background()
    res = base.prepare_queue(paths, cfg, models=not args.no_model)
    b = board.build(paths, cfg)
    print(res.line())
    print(b.queue_line)
    if not args.quiet:
        for i, it in enumerate(b.queue, 1):
            only = " (job-board link only)" if it.entry.get("board_only") else ""
            print(
                f"  {i:>2}. {it.status:8} {it.card.lead.title[:50]} — "
                f"{it.card.lead.company[:24]}{only}"
            )
    for p in res.problems:
        print(f"  not prepared: {p}")
    return 1 if res.problems and not res.prepared else 0


def _fresh(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if not cfg.fresh_minutes:
        print("just posted is off: `career leads config --fresh-minutes 10`")
        return 0
    cfg.companies = list(dict.fromkeys([*cfg.companies, *applylink.discovered(paths)]))
    now = dt.datetime.now(dt.UTC)
    res = freshmod.run(
        paths, cfg, boards=base.bookmarked_boards(paths, cfg), now=now, log=base._log
    )
    if res.new:
        get = fetch.cached(lcfg.leads_dir(paths) / "cache", 7 * 86400)
        applylink.resolve_many(paths, res.new, get)  # free steps; no web search
        if cfg.queue_size:  # a just-posted lead tops the queue: cheap pieces now
            base.queue_step(paths, cfg, models=False)
    errors = [k for k, v in res.status.items() if v.startswith("error")]
    print(
        f"{res.day}: {res.fetched} fetched from {len(res.status)} source(s), "
        f"{len(res.new)} just posted, {len(res.hot)} in the last "
        f"{cfg.fresh_minutes + cfg.fresh_every_minutes} min; "
        f"{len(errors)} source error(s)"
    )
    if not args.quiet:
        for x in res.new:
            age = freshmod.ago(minutes_since(x, now) or 0)
            print(f"  {age:>10}  {x.title} — {x.company}  {x.url}")
    if args.notify and cfg.notify:
        # held during a study block: one grouped banner when it ends
        note = fresh_hold.banner(paths, cfg, res.hot, now)
        if note:
            from workgraph.agents.hub import notifier

            try:
                notifier.post(paths, [note], click=serve.url(cfg))
            except (RuntimeError, OSError) as exc:
                base._log(f"notification failed: {exc}")
    # last on stderr (the end of the step's output): the job report keeps it
    print(f"report: {res.report()}", file=sys.stderr, flush=True)
    return 0 if len(errors) < max(1, len(res.status)) else 1


# at the end: either module may be imported first (no partial-import error)
from workgraph.agents.career import cli_leads as base  # noqa: E402
