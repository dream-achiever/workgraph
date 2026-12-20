# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads``: applying: resolve, fill, resume, tailor.

Split out of :mod:`workgraph.agents.career.cli_leads` with no change in
behaviour; ``cli_leads`` still exposes every name. Shared helpers are read
through ``base`` (that module) at call time, so a test that replaces one
there still reaches this code.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads import (
    applylink,
    board,
    fetch,
    resumes,
    runner,
    serve,
    tailor,
)
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.context import HubPaths


def _resolve(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    leads = [runner.find_lead(paths, args.id)] if args.id else base.board_leads(paths)
    get = fetch.cached(lcfg.leads_dir(paths) / "cache", 7 * 86400)
    found = applylink.resolve_many(
        paths, leads, get, refresh=args.refresh, searcher=base.searcher(paths, cfg)
    )
    direct = 0
    for x in leads:
        link = found.get(x.id)
        if link is None:
            continue
        direct += link.direct
        mark = link.label() if link.direct else "board only"
        print(f"{x.id}  {mark:16} {x.title[:50]} — {x.company[:24]}")
        print(f"          {link.url}  ({link.how})")
    print(f"direct forms: {direct} of {len(leads)}")
    return 0


def _fill(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    data = serve.fill_data(paths, x.id)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    a = data["apply"]
    print(f"{x.title} — {x.company}")
    print(f"apply: {a['url']}  ({a['label']}; {a['how']})")
    resume = data.get("resume") or {}
    print(f"résumé: {resume.get('name', '-')}  {resume.get('path', '')}")
    print(f"fields: {data['source']}")
    for f in data["fields"]:
        star = " *" if f["required"] else ""
        answer = f["answer"] or ("[draft on the board]" if f["kind"] == "draft" else "")
        print(f"  {f['label'][:70]}{star}")
        print(f"      → {answer}" + (f"   ({f['note']})" if f["note"] else ""))
    if data["profile_missing"]:
        print(
            "profile missing: "
            + ", ".join(data["profile_missing"])
            + "  (workgraph agents career profile set KEY VALUE)"
        )
    return 0


def _resume(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    cmd = getattr(args, "resume_command", None) or "list"
    if cmd == "add":
        f = Path(args.file).expanduser().resolve()
        resumes.read_text(f)  # fails early on a missing file or reader
        fits = [w.strip().lower() for w in args.fits.split(",") if w.strip()]
        new = resumes.Resume(args.name.strip(), str(f), fits)
        rest = [r for r in cfg.resumes if r.name.lower() != new.name.lower()]
        cfg.resumes = [new, *rest] if args.default or not rest else [*rest, new]
        lcfg.save(paths, cfg)
        print(f"saved résumé {new.name}: {f}")
        cmd = "list"
    if cmd == "remove":
        before = len(cfg.resumes)
        cfg.resumes = [r for r in cfg.resumes if r.name != args.name]
        if len(cfg.resumes) == before:
            raise ValueError(f"no résumé named {args.name!r}")
        lcfg.save(paths, cfg)
        print(f"removed résumé {args.name}")
        return 0
    words = board.vocab(cfg)
    terms = board.resume_terms(paths, cfg, words)
    if cmd == "suggest":
        x = runner.find_lead(paths, args.id)
        s = resumes.suggest(x, cfg.resumes, terms, words)
        if s is None:
            print("no résumés yet: `career leads resume add NAME FILE`")
            return 0
        print(f"{x.title} — {x.company}")
        print(f"  apply with: {s.name}  (score {s.score})  {s.path}")
        print(f"  role words: {', '.join(s.fits) or '-'}")
        print(f"  matches:    {', '.join(s.matched) or '-'}")
        print(f"  post asks, résumé lacks: {', '.join(s.missing) or '-'}")
        for name, score in s.others:
            print(f"  other: {name} (score {score})")
        return 0
    if not cfg.resumes:
        print("no résumés yet: `career leads resume add NAME FILE [--fits a,b]`")
    for i, r in enumerate(cfg.resumes):
        found = [resumes.label(t) for t in terms.get(r.name, [])]
        flag = " (default)" if i == 0 else ""
        ok = "" if r.file().is_file() else "  MISSING FILE"
        print(f"{r.name}{flag}: {r.path}{ok}")
        print(f"  fits: {', '.join(r.fits) or '-'}")
        print(f"  skills found ({len(found)}): {', '.join(found) or '-'}")
    return 0


def tailored_dir(paths: HubPaths, cfg: lcfg.LeadsConfig | None = None) -> Path:
    """The folder of tailored résumés (``config.tailored_dir``)."""
    return lcfg.tailored_dir(paths, cfg)


def tailor_leads(
    paths: HubPaths,
    cfg: lcfg.LeadsConfig,
    leads: list[Lead],
    resume: str = "",
) -> dict[str, Path]:
    """Tailored one-page PDFs, one per company and role family, from the
    résumé suggested for the first post (or the one named)."""
    words = board.vocab(cfg)
    terms = board.resume_terms(paths, cfg, words)
    named = next((r for r in cfg.resumes if r.name == resume), None)
    if resume and named is None:
        raise ValueError(f"no résumé named {resume!r}")

    def pick(lead: Lead) -> resumes.Suggestion | None:
        if named is not None:
            return resumes.Suggestion(named.name, named.path, [], [], [], 0, [])
        return resumes.suggest(lead, cfg.resumes, terms, words)

    if cfg.goal.on:  # no résumé for a post outside the goal
        leads = [x for x in leads if not x.goal_why.startswith("off-goal")]
    return tailor.make_many(
        leads, pick, words, base.tailored_dir(paths, cfg), base._log
    )


def _tailor(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if not cfg.resumes:
        print("no résumés yet: `career leads resume add NAME FILE`")
        return 1
    if args.id:
        leads = [runner.find_lead(paths, args.id)]
        day = lcfg.today(cfg)
    else:
        found = (
            dt.date.fromisoformat(args.day) if args.day else runner.latest_day(paths)
        )
        if found is None:
            print("no leads yet: `career leads run`")
            return 1
        day = found
        leads = base._new_leads(runner.load_day(paths, day))
    made = base.tailor_leads(paths, cfg, leads, args.resume)
    for lead in leads:
        f = made.get(lead.id)
        print(f"{'ok  ' if f else 'skip'} {lead.title} — {lead.company}: {f or '-'}")
    print(f"{len(made)} of {len(leads)} written to {base.tailored_dir(paths, cfg)}")
    return 0 if made or not leads else 1


# at the end: either module may be imported first (no partial-import error)
from workgraph.agents.career import cli_leads as base  # noqa: E402
