# SPDX-License-Identifier: Apache-2.0
"""``career kata|estimate|talktrack|offer``: interview preparation tools.

Kept apart from ``cli.py`` and ``cli_practice.py`` so no file grows past what
one reader holds (ADR-0081). Each handler is ``(args, paths, cfg) -> int``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import estimate, kata, lld_solid, mock, offer, talktrack
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks


def add_parsers(sub: Any) -> None:
    k = sub.add_parser("kata", help="Timed low-level design kata against tests")
    ks = k.add_subparsers(dest="kata_command")
    ks.add_parser("list", help="Built-in katas and your past checks")
    st = ks.add_parser("start", help="Copy a kata into a folder and start the clock")
    st.add_argument("name")
    st.add_argument("--dir", help="folder (default ~/.agents/career/katas/NAME-DATE)")
    st.add_argument("--minutes", type=int, help="time limit (default: the kata's)")
    ck = ks.add_parser("check", help="Run the tests, time it, grade the code")
    ck.add_argument("dir")
    ck.add_argument("--no-judge", action="store_true", help="tests only, no grading")

    e = sub.add_parser(
        "estimate",
        help="Back-of-envelope QPS, bandwidth, storage, servers; `check TEXT`",
    )
    e.add_argument("words", nargs="*", help='"check" and an answer to check')
    e.add_argument("--dau", type=estimate.parse_count, help="daily active users")
    e.add_argument("--reads-per-user", type=float, help="reads per user per day")
    e.add_argument("--writes-per-user", type=float, help="writes per user per day")
    e.add_argument("--payload-kb", type=float, help="bytes per read/write, in KB")
    e.add_argument("--retention-days", type=int, default=365)
    e.add_argument("--replication", type=int, default=3)
    e.add_argument("--peak", type=float, default=3.0, help="peak / average")
    e.add_argument("--node-qps", type=estimate.parse_count, default=5000.0)
    e.add_argument("--json", action="store_true")

    t = sub.add_parser("talktrack", help="Portfolio talk track from a local repo")
    t.add_argument("repo")
    t.add_argument("--out", help="file (default ~/.agents/career/talktracks/REPO.md)")
    t.add_argument("--no-model", action="store_true", help="skeleton with facts only")

    o = sub.add_parser("offer", help="Offers side by side and a negotiation script")
    os_ = o.add_subparsers(dest="offer_command")
    a = os_.add_parser("add", help="Add or replace a company's offer")
    a.add_argument("company")
    a.add_argument("--base", type=estimate.parse_count, required=True)
    a.add_argument("--bonus-pct", type=float, default=0.0)
    a.add_argument("--equity-total", type=estimate.parse_count, default=0.0)
    a.add_argument("--vest-years", type=int, default=4)
    a.add_argument("--joining", type=estimate.parse_count, default=0.0)
    a.add_argument("--currency", default="INR")
    ol = os_.add_parser("list", help="Stored offers")
    ol.add_argument("--json", action="store_true")
    os_.add_parser("compare", help="Year-1 cash, annualised total, what to say")
    rh = os_.add_parser("rehearse", help="Practise the recruiter call, line by line")
    rh.add_argument(
        "company",
        nargs="?",
        default=argparse.SUPPRESS,
        help="the offer to rehearse (default: best)",
    )
    rh.add_argument("--company", default=None, help="same as COMPANY")

    r = sub.add_parser(
        "research", help="One page per company: why them, likely questions, stories"
    )
    r.add_argument("company")
    r.add_argument("--url", default="", help="their engineering blog or product page")
    r.add_argument("--no-model", action="store_true", help="no talking points")


# -------------------------------------------------------------------- kata


def _kata(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    cmd = getattr(args, "kata_command", None) or "list"
    if cmd == "start":
        return _kata_start(args, paths)
    if cmd == "check":
        return _kata_check(args, paths, cfg)
    for k in kata.all_katas():
        print(f"{k.name:14} {k.minutes:3} min  {k.title}: {k.summary}")
    rows = kata.history(paths)[-5:]
    if rows:
        print("\nRecent checks:")
    for r in rows:
        overall = f"{r['overall']:.1f}" if r.get("overall") is not None else "-"
        print(
            f"  {r['at'][:16]}  {r['kata']:14} tests {r['passed']}/{r['total']}  "
            f"{r['minutes']:.0f}/{r['limit']} min  grade {overall}"
        )
    return 0


def _kata_start(args: argparse.Namespace, paths: HubPaths) -> int:
    k = kata.load(args.name)
    now = clock.local()
    dest = (
        Path(args.dir).expanduser()
        if args.dir
        else kata.default_dir(paths, k.name, now.date())
    )
    meta = kata.start(k, dest, args.minutes, now)
    print((dest / "PROBLEM.md").read_text(encoding="utf-8"))
    print(f"Folder:   {dest}")
    print(f"Limit:    {meta['minutes']} min, deadline {meta['deadline'][11:16]}")
    print(f"When done: workgraph agents career kata check {dest}")
    return 0


def _kata_check(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    folder = Path(args.dir).expanduser()
    meta = kata.read_meta(folder)
    if kata.pytest_missing():
        raise RuntimeError("pytest is not installed for this Python; cannot run tests")
    now = clock.local()
    minutes = kata.elapsed_minutes(meta, now)
    tests = kata.run_tests(folder)
    if tests.get("error"):
        print(f"tests: {tests['error']}")
    print(
        f"Tests: {tests.get('passed', 0)}/{tests.get('total', 0)} passed"
        + (f", {tests['errors']} error(s)" if tests.get("errors") else "")
    )
    limit = int(meta.get("minutes") or 0)
    print(
        f"Time:  {minutes:.0f} of {limit} min"
        + ("" if minutes <= limit else f" ({minutes - limit:.0f} over)")
    )
    if not tests.get("ok") and tests.get("output"):
        print("\n" + "\n".join(str(tests["output"]).splitlines()[-15:]))
    rep = kata.static_review(folder)
    print("\nDesign metrics (ADR-0093 §7):")
    print("\n".join(lld_solid.table(rep)))
    graded = None if args.no_judge else _kata_grade(paths, cfg, folder, meta, now, rep)
    row = kata.result_row(meta, tests, minutes, now, graded, rep)
    kata.record(paths, row)
    print(f"saved kata check {row['id']} to katas.jsonl")
    index_source = feature_hooks.load("study.index_source")

    # after the check, never at start: the pages would solve the kata for you
    topics = [str(meta.get("title") or meta["kata"]), *lld_solid.read_topics(rep, 1)]
    for text in index_source.topic_lines(paths, topics):
        print(text)
    return 0


def _kata_grade(
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    folder: Path,
    meta: dict[str, Any],
    now: dt.datetime,
    rep: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Grade the code like an ``lld`` mock; the mock row, or None. The static
    review's findings (``rep``) are given to the judges as facts."""
    from workgraph.agents.career.cli import try_models
    from workgraph.agents.career.cli_practice import _print_result

    code = kata.candidate_code(folder)
    if not code.strip():
        print("no code to grade")
        return None
    m = try_models(paths, cfg)
    if not m:
        print("Not graded (no local model). Tests and time are saved.")
        return None
    problem_file = folder / "PROBLEM.md"
    problem = problem_file.read_text(encoding="utf-8") if problem_file.is_file() else ""
    s = kata.session(meta, problem, code, cfg.level, mock.KIND_ROLE["lld"])
    rubric = mock.load_rubric(paths, "lld")
    names = mock.judges_for(m[2], m[1], cfg.models)
    print(f"\nGrading the code with {' and '.join(names)} ...")
    facts = lld_solid.facts(rep) if rep else ""
    lines, verdicts, errors = mock.grade(rubric, s, [(m[0], n) for n in names], facts)
    for err in errors:
        print(f"  judge failed: {err}")
    if not verdicts:
        return None
    row = mock.save(paths, s, lines, verdicts, "", now)
    _print_result(row)
    return row


# ---------------------------------------------------------------- estimate


def _estimate(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    missing = [
        f"--{n.replace('_', '-')}"
        for n in ("dau", "reads_per_user", "writes_per_user", "payload_kb")
        if getattr(args, n) is None
    ]
    if missing:
        raise ValueError(f"estimate needs {', '.join(missing)}")
    figures = estimate.compute(
        estimate.Inputs(
            args.dau,
            args.reads_per_user,
            args.writes_per_user,
            args.payload_kb,
            args.retention_days,
            args.replication,
            args.peak,
            args.node_qps,
        )
    )
    words = list(args.words)
    if words and words[0] == "check":
        code = _estimate_check(" ".join(words[1:]), figures, args.json)
        if not args.json:
            _estimate_pages(paths)
        return code
    if words:
        raise ValueError(f"unknown estimate word {words[0]!r}; did you mean `check`?")
    if args.json:
        print(json.dumps([f.__dict__ for f in figures], indent=2))
        return 0
    print("\n".join(estimate.report(figures)))
    _estimate_pages(paths)
    return 0


def _estimate_pages(paths: HubPaths) -> None:
    """How to estimate, from your website index's goal pages; nothing
    without an index."""
    index_source = feature_hooks.load("study.index_source")

    found = index_source.for_topics(paths, list(estimate.READ_TOPICS), 2)
    for text in index_source.block(found):
        print(text)


def _estimate_check(text: str, figures: list[estimate.Figure], as_json: bool) -> int:
    if not text.strip():
        raise ValueError('estimate check needs the answer text: check "..."')
    got = estimate.check(text, figures)
    if as_json:
        print(json.dumps(got, indent=2))
        return 0
    if not got:
        print("no figures found (write them like 10k QPS, 5 TB, 200 MB/s, 40 servers)")
    for c in got:
        if c["ok"] is None:
            print(f"  ?    {c['text']}: nothing computed to compare with")
        elif c["ok"]:
            print(f"  ok   {c['text']} (computed {c['expected']})")
        else:
            print(
                f"  OFF  {c['text']}: computed {c['expected']} "
                f"({c['ratio']:g}x apart, {c['nearest']})"
            )
    return 1 if any(c["ok"] is False for c in got) else 0


# --------------------------------------------------------------- talktrack


def _talktrack(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    from workgraph.agents.career.cli import try_models
    from workgraph.agents.hub.llm import MODEL_ERRORS

    facts = talktrack.gather(Path(args.repo).expanduser())
    out = (
        Path(args.out).expanduser() if args.out else talktrack.default_out(paths, facts)
    )
    m = None if args.no_model else try_models(paths, cfg)
    dropped: list[str] = []
    text = ""
    if m:
        print(f"Writing with {m[1]} ...")
        try:
            text, dropped = talktrack.write_track(facts, (m[0], m[1]))
        except MODEL_ERRORS as exc:
            print(f"model failed ({str(exc)[:120]}); writing the skeleton instead")
    if not text:
        text = talktrack.skeleton(facts)
    talktrack.save(out, talktrack.with_dropped(text, dropped), clock.local())
    print(f"talk track: {out}")
    if dropped:
        print(f"dropped {len(dropped)} sentence(s) not grounded in the repo:")
        for d in dropped:
            print(f"  - {d[:160]}")
    return 0


# ------------------------------------------------------------------- offer


def _offer(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    cmd = getattr(args, "offer_command", None) or "compare"
    offers = offer.load(paths)
    if cmd == "add":
        new = offer.make(
            args.company,
            args.base,
            args.bonus_pct,
            args.equity_total,
            args.vest_years,
            args.joining,
            args.currency,
            clock.local(),
        )
        offers = offer.upsert(offers, new)
        offer.save(paths, offers)
        print(
            f"saved {new.company}: year-1 cash "
            f"{offer.money(new.year1_cash, new.currency)}, annualised "
            f"{offer.money(new.annualised, new.currency)}"
        )
        return 0
    if cmd == "list":
        if args.json:
            print(json.dumps(offer.as_rows(offers), indent=2, ensure_ascii=False))
        elif not offers:
            print("no offers yet")
        else:
            print("\n".join(offer.table(offers)))
        return 0
    if cmd == "rehearse":
        return _rehearse(args, offers)
    print("\n".join(offer.compare(offers)))
    return 0


def _rehearse(args: argparse.Namespace, offers: list[offer.Offer]) -> int:
    from workgraph.agents.career import negotiate
    from workgraph.agents.career.cli import ask_lines

    pick = [
        o for o in offers if args.company and o.company.lower() == args.company.lower()
    ]
    target = pick[0] if pick else (offer.ranked(offers)[0] if offers else None)
    who = target.company if target else "the company"
    print(f"Recruiter call with {who}. Answer as you would say it; empty line ends.")
    results = []
    for line in negotiate.LINES:
        print(f"\nRecruiter: {line.says}")
        ans = ask_lines("You:")
        if not ans.strip():
            print("stopped")
            break
        r = negotiate.check(line, ans)
        results.append(r)
        print("  ok" if r["ok"] else "  costs you:")
        for x in [*r["issues"], *(f"missing: {m}" for m in r["missing"])]:
            print(f"    - {x}")
    if not results:
        return 0
    print(f"\nScore {negotiate.score(results)}/10 over {len(results)} line(s).")
    if target:
        print("\n".join(offer.script(target, offers)))
    return 0


def _research(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    from workgraph.agents.career import research, stories
    from workgraph.agents.career.cli import try_models

    jd = feature_hooks.load("study.jd")
    sites = feature_hooks.load("study.sites")
    targets = feature_hooks.load("study.targets")

    row = jd.load(paths, args.company)
    role = next(
        (t.role for t in targets.all_targets(paths)
         if t.company.lower() == args.company.lower()), "",
    )  # fmt: skip
    page = ""
    if args.url:
        from workgraph.agents.hub.feeds import fetch

        _, page = sites.page_text(fetch(args.url).decode("utf-8", errors="replace"))
    kept: list[str] = []
    dropped: list[str] = []
    posting = str(row.get("text") or row.get("head") or "")
    source = f"{posting}\n{page}"
    m = None if args.no_model else try_models(paths, cfg)
    if m and source.strip():
        from workgraph.agents.hub.llm import MODEL_ERRORS

        try:
            pts = research.why_points(m[0], m[1], args.company, role, posting, page)
            kept, dropped = research.gate(pts, source)
        except MODEL_ERRORS as exc:
            print(f"model failed ({str(exc)[:100]}); writing without talking points")
    confirmed = stories.of_status(stories.load(paths), "confirmed")
    fit = research.story_fit(row.get("skills") or {}, confirmed)
    index_source = feature_hooks.load("study.index_source")

    found = index_source.company(paths, args.company)
    text = research.render(
        args.company, role, row, args.url, kept, dropped, fit, index=found
    )
    f = research.write(paths, args.company, text)
    print(text)
    print(f"wrote {f}")
    return 0


HANDLERS = {
    "kata": _kata,
    "estimate": _estimate,
    "talktrack": _talktrack,
    "offer": _offer,
    "research": _research,
}
