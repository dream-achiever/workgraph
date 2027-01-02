# SPDX-License-Identifier: Apache-2.0
"""The study site sign-in commands: sign in, open from a link, auto sign-in,
accounts and browser profiles

Split out of :mod:`workgraph.agents.study.cli_site` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``cli_site.X`` reaches
this code too."""

from __future__ import annotations

import argparse
import contextlib
from pathlib import Path
from typing import Any, cast

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod

_CLOSES = (
    "the study browser closes by itself once you are signed in (or when you "
    "close its tabs); close it now: `workgraph agents study site signin --done`"
)


def _signin(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.learnsites import sites
    from workgraph.agents.study.siteindex import crawl
    from workgraph.agents.study.siteindex import run as siteindex_run
    from workgraph.agents.study.siteindex import signin as si

    if getattr(args, "close_when_done", False):
        from workgraph.agents.study.siteindex import signin_close as sclose

        print(f"study browser watcher: {sclose.serve(paths)}")
        return 0
    if getattr(args, "done", False):
        from workgraph.agents.study.siteindex import signin_close as sclose

        print(
            "closed workgraph's study browser"
            if sclose.quit_now(paths=paths)
            else "workgraph's study browser is not open"
        )
        return 0
    if getattr(args, "in_job", None):
        cfg.site_signin_job = args.in_job == "on"
        cfgmod.save(paths, cfg)
        print(f"sign in from the scheduled index run: {args.in_job}")
        return 0
    if getattr(args, "google", None):
        cfg.site_google_auto = args.google == "auto"
        cfgmod.save(paths, cfg)
        print(f"Google's sign-in pages are clicked by: {args.google}")
        return 0
    if getattr(args, "window", None):
        from workgraph.agents.study.siteindex import signin_job as sjob

        cfg.site_signin_window = args.window
        cfgmod.save(paths, cfg)
        print(f"start the study browser for sign-in: {args.window}")
        if not cfg.site_signin_job:
            print("note: the scheduled run signs in only with `--in-job on`")

        why = sjob.start_window(paths, cfg, clock.local())
        print("now: " + ("allowed" if not why else f"not now ({why})"))
        return 0
    if getattr(args, "queue", False):
        from workgraph.agents.study.siteindex import signin_queue as squeue

        print("\n".join(squeue.lines(squeue.queue(paths))))
        return 0
    if args.skip_from:
        from workgraph.agents.study.siteindex import list as siteindex_list

        try:
            hosts = si.hosts_in(Path(args.skip_from).expanduser())
        except OSError as exc:
            print(f"cannot read {args.skip_from}: {exc}")
            return 1
        from workgraph.agents.study.siteindex import (
            discard as siteindex_discard,
        )
        from workgraph.agents.study.siteindex import (
            review as siteindex_review,
        )

        siteindex_review.remember_kept(
            paths, siteindex_review.kept_in(Path(args.skip_from).expanduser())
        )
        keep = siteindex_review.kept(paths)  # sites you kept are never removed
        held = [h for h in hosts if h in keep]
        hosts = [h for h in hosts if h not in keep]
        gone = si.choose_many(paths, hosts, "skip")
        siteindex_list.refresh(paths)
        print(f"{len(hosts)} websites will never be indexed (undo one: --undo HOST)")
        if held:
            print(f"left alone, you kept them: {', '.join(held)}")
        if line := siteindex_discard.summary(gone):
            print(line)
        return 0
    for host, choice in (
        (args.public, "public"),
        (args.skip, "skip"),
        (args.signin, "signin"),
        (args.undo, ""),
    ):
        if host:
            from workgraph.agents.study.siteindex import list as siteindex_list

            gone = si.choose(paths, host.lower().removeprefix("www."), choice)
            if host is args.undo:  # brought back: never removed automatically again
                from workgraph.agents.study.siteindex import review as siteindex_review

                siteindex_review.remember_kept(paths, [host])
            print(f"{host}: " + (choice or "choice removed"))
            from workgraph.agents.study.siteindex import discard as siteindex_discard

            if line := siteindex_discard.summary(gone):
                print(line)
            siteindex_list.refresh(paths)
            return 0
    if args.no_auto or args.allow_auto:
        want = (args.no_auto or args.allow_auto).strip().lower().removeprefix("www.")
        rest = [p for p in cfg.site_noauto if p != want]
        cfg.site_noauto = sorted([*rest, want]) if args.no_auto else rest
        cfgmod.save(paths, cfg)
        print(f"no auto sign-in: {', '.join(cfg.site_noauto) or '(none)'}")
        return 0
    if args.login_page:
        host, url = args.login_page
        if not url.startswith("https://"):
            raise ValueError("the sign-in page must be an https:// URL")
        cfg.site_login[host.lower().removeprefix("www.")] = url
        cfgmod.save(paths, cfg)
        print(f"{host}: sign in at {url}")
        return 0
    if args.setup:
        from workgraph.agents.study.siteindex import autosignin as auto

        ok = auto.setup(paths, cfg.site_browser, cfg.site_profile)
        if ok:
            from workgraph.agents.study.siteindex import signin_close as sclose

            sclose.start(paths)
            print(_CLOSES)
        print(
            "opened Google sign-in in workgraph's study browser profile; sign in as "
            f"{cfg.site_account or 'your site account'}, then run "
            "`workgraph agents study site signin --auto`"
            if ok
            else f"could not open {cfg.site_browser}"
        )
        return 0 if ok else 2
    if args.auto:
        return cast(int, _base()._auto_signin(args, paths, cfg))
    if args.check:
        out = siteindex_run.run(
            paths,
            account=cfg.site_account,
            max_sites=args.limit,
            pages=0,
            minutes=10,
            log=lambda m: None,
        )
        signed = [h for h in out["sites"]]
        print(
            f"checked {len(signed) + len(out['waiting']) + len(out['skipped'])} sites: "
            f"{len(signed)} ready (signed in or no sign-in), "
            f"{len(out['waiting'])} wait for your sign-in"
        )
    waiting = si.waiting(paths)
    candidates = crawl.candidates(paths)
    for host, got in si.recheck_other(
        paths,
        candidates,
        cfg.site_account,
        Path.home(),
        lambda s: sites.signed_fetch({"url": s["url"]}, lambda m: None),
        public=siteindex_run._fetch,
    ).items():
        if got != "other":
            print(f"{host}: your sign-in is seen now (account check: {got})")
    rows = si.todo(paths, candidates, Path.home(), args.limit)
    rows.sort(key=lambda r: (r["host"] not in waiting, -r["value"]))
    if not rows and not waiting:
        print("you are signed in to every site where it matters")
        return 0

    today = clock.today().isoformat()
    recent = si.opened_recently(paths, today)

    def seen(r: dict[str, Any]) -> str:
        return f"  (opened {recent[r['host']]})" if r["host"] in recent else ""

    must = [r for r in rows if r["host"] in waiting]
    maybe = [
        r for r in rows if r["host"] not in waiting and si.worth_opening(r, waiting)
    ]
    nowall = [r for r in rows if r not in must and r not in maybe]
    if must or maybe or waiting:
        print(
            "Sign in to these in your browser (your own account; workgraph never "
            "sees a password). Public first: a site waits for sign-in only when "
            "its public pages miss content behind sign-in."
        )
    else:  # only sites with no wall are left: nothing for you to do (2026-12-16)
        print("you are signed in to every site where it matters")
    if must:
        print(f"Wait for your sign-in ({len(waiting)}; not indexed until you sign in):")
        for r in must:
            print(f"  {r['host']:32} <{r['url']}>{seen(r)}")
    if maybe:
        print("Indexed from public pages; signing in may unlock more:")
        for r in maybe:
            print(f"  {r['host']:32} {r['why']}  <{r['url']}>{seen(r)}")
    if nowall:
        print(
            f"No page behind a sign-in seen ({len(nowall)}; --open leaves them, "
            "sign in yourself if you like): " + ", ".join(r["host"] for r in nowall)
        )
    rows = must + maybe
    from workgraph.agents.study.siteindex import autosignin as auto

    if args.open and not getattr(args, "reopen", False):
        # sites not opened lately go first; one opened lately is still on the
        # list only because you are still not signed in, so it opens after them
        fresh = [r for r in rows if r["host"] not in recent]
        again = [r for r in rows if r["host"] in recent]
        rows = fresh + again
        left = max(0, args.open - len(fresh))
        if again and left:
            print(
                f"still not signed in, opened again ({min(left, len(again))}): "
                + ", ".join(r["host"] for r in again[:left])
            )
        elif again:
            print(
                f"opened in the last {si.OPENED_DAYS} days, after these "
                f"({len(again)}): {', '.join(r['host'] for r in again)} "
                "(first: --reopen)"
            )
    in_study = False
    done: list[str] = []
    for r in rows[: max(0, args.open)]:
        where = auto.open_for_signin(
            paths,
            r["url"],
            home=Path.home(),
            browser=cfg.site_browser,
            site_profile=cfg.site_profile,
            account=cfg.site_account,
        )
        in_study = in_study or where == "study"
        if where:
            done.append(r["host"])
        print(
            f"opened {r['url']} ({where} profile)"
            if where
            else f"could not open {r['url']}"
        )
    si.mark_opened(paths, done, today)
    if in_study:
        from workgraph.agents.study.siteindex import signin_close as sclose

        sclose.start(paths)
        print(_CLOSES)
    print(
        "no account on a site? `study site signin --public <host>`; "
        "not wanted: `--skip <host>`"
    )
    if not cfg.site_account:
        print("tip: `study site account <email>` checks each site shows your account")
    return 0


def open_from_link(paths: HubPaths, cfg: cfgmod.StudyConfig, n: int) -> int:
    """The sign-in reminder was clicked: exactly `study site signin --open N`,
    summed up in one line (the notifier app shows it as a banner)."""
    import io
    import urllib.parse

    p = argparse.ArgumentParser()
    _base().add_parsers(p.add_subparsers(dest="command"))
    args = p.parse_args(["site", "signin", "--open", str(max(0, n))])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = _base()._signin(args, paths, cfg)
    text = buf.getvalue()
    hosts = [
        urllib.parse.urlsplit(line.split()[1]).hostname or line.split()[1]
        for line in text.splitlines()
        if line.startswith("opened ") and len(line.split()) > 1
    ]
    if hosts:
        print(f"{len(hosts)} opened: {', '.join(hosts)}. Sign in there.")
    elif "signed in to every site" in text:
        print("you are signed in to every site where it matters")
    else:
        print("nothing opened: run `workgraph agents study site signin --open 3`")
    return cast(int, code)


def _auto_signin(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.siteindex import autosignin as auto
    from workgraph.agents.study.siteindex import crawl
    from workgraph.agents.study.siteindex import signin as si
    from workgraph.agents.study.siteindex import signin_job as sjob
    from workgraph.agents.study.siteindex import signin_queue as squeue

    want = args.auto.lower().removeprefix("www.")
    every = crawl.candidates(paths)
    if want != "*":
        sites = [s for s in every if want in s["host"]][: args.limit]
    else:
        # the same sites the scheduled sign-in step picks, best first: the
        # queue, then listed sites with a wall (before: the queue only, so
        # this said "no site waits" while the job named 5, 2026-12-25)
        queued = [r["host"] for r in squeue.queue(paths)]
        hosts = sjob.on_goal(paths, sjob.with_todo(paths, every, queued), print)
        picked = si.choices(paths)
        by_host = {s["host"]: s for s in every}
        sites = [
            by_host[h]
            for h in hosts
            if h in by_host and picked.get(h) not in ("skip", "public")
        ][: args.limit]
    manual = [s["host"] for s in sites if auto.no_auto(s["host"], cfg.site_noauto)]
    sites = [s for s in sites if s["host"] not in manual]
    for h in manual:
        print(f"  {h:30} no auto sign-in (your choice): sign in yourself")
    if not sites:
        print("no site waits for auto sign-in")
        return 0

    def home_page(url: str) -> str:
        from workgraph.agents.study.feeds import fetch

        try:
            return fetch(url).decode("utf-8", errors="replace")
        except report.FETCH_ERRORS:  # a) a home page that does not answer
            return ""
        except Exception:  # c) anything else: record it
            report.exception("study-sites", "read a home page for sign-in")
            return ""

    how: dict[str, Any] = {
        "browser": cfg.site_browser,
        "wait_s": args.wait,
        "site_profile": cfg.site_profile,
        "noauto": cfg.site_noauto,
        "login": cfg.site_login,
        "log": print,
        "fetch_home": home_page,
    }
    if not cfg.site_google_auto:
        return _look_then_open(paths, cfg, sites, how)
    out = auto.run_all(
        paths, sites, cfg.site_account, allow_new=args.allow_new, google=True, **how
    )
    from workgraph.agents.study.siteindex import signin_close as sclose

    # run_all may have opened a visible study Chrome: close it once you are done
    # (it would otherwise catch every Dock click on Chrome); no-op when none runs
    if sclose.start(paths):
        print(_CLOSES)
    if out.get("blocked"):
        print(f"auto sign-in cannot start: {out['blocked']}")
        return 2
    got = out["sites"]
    if not got:
        return 0
    sjob.remember(paths, got, clock.today())  # the job's back-off sees it
    ok = [h for h, r in got.items() if r == "signed"]
    print(f"signed in to {len(ok)} of {len(got)} sites (study browser profile)")
    hints = {
        "needs-you": "Google asks for a password or code: sign in once yourself",
        "new-account": "no account yet: rerun with --allow-new, or --public HOST",
        "paid": "asks to subscribe, start a trial or pay: workgraph never does; "
        "indexed from public pages (--public HOST)",
        "no-google": "no Continue with Google button: sign in yourself",
        "timeout": "did not finish in time: rerun with a longer --wait",
        "no-tab": "could not open the site",
        "closed": "the study browser closed during sign-in: rerun the same command",
    }
    for h, r in got.items():
        if r != "signed":
            print(f"  {h:30} {r:12} {hints.get(r, '')}")
    paid = [h for h, r in got.items() if r == "paid"]
    if paid:  # never asked again: public pages only (`--undo HOST` reverts)
        si.choose_many(paths, paid, "public")
    if ok:
        print("next index run reads these signed in: `study site index`")
    return 0


def _look_then_open(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    sites: list[dict[str, Any]],
    how: dict[str, Any],
) -> int:
    """``--auto`` as it is by default: a hidden browser that cannot reach
    Google looks which sessions still work; the other sites open in an
    ordinary window where you click. No program touches Google's sign-in."""
    from workgraph.agents.study.siteindex import signin_close as sclose
    from workgraph.agents.study.siteindex import signin_job as sjob

    if not cfg.site_account:
        print(
            "auto sign-in cannot start: no site account: `study site account <email>`"
        )
        return 2
    out = sjob.check_sessions(paths, sites, cfg.site_account, **how)
    if out.get("blocked"):
        print(f"sessions not checked ({out['blocked']})")
    got = dict(out.get("sites") or {})
    ok = [h for h, r in got.items() if r == "signed"]
    rest = [s for s in sites if s["host"] not in ok]
    where = sjob.open_waiting(paths, cfg, rest, how["fetch_home"])
    # "needs-you" = its page is open for you now; the job's back-off reads it
    got |= {h: "needs-you" for h, w in where.items() if w}
    sjob.remember(paths, got, clock.today())
    print(f"signed in to {len(ok)} of {len(sites)} sites")
    notes = {
        "study": "its page is open in workgraph's sign-in window: sign in there",
        "everyday": "its page is open in your own Chrome: sign in there",
        "open": "waits in the sign-in window that is open already "
        "(closed its tab? `study site signin --open 1`)",
        "": "could not open its page: `study site signin --open 1`",
    }
    for h, w in where.items():
        print(f"  {h:30} {notes.get(w, w)}")
    if {"study", "open"} & set(where.values()):
        sclose.start(paths)
        print("an ordinary Chrome window: nothing automated runs in it. " + _CLOSES)
    if ok:
        print("next index run reads these signed in: `study site index`")
    return 0


def _account(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    if args.clear:
        cfg.site_account = ""
    elif args.email:
        if "@" not in args.email:
            raise ValueError("give an email address")
        cfg.site_account = args.email.strip()
    else:
        print(f"site account: {cfg.site_account or '(not set)'}")
        return 0
    cfgmod.save(paths, cfg)
    print(
        "site account "
        + (
            "cleared"
            if args.clear
            else "saved in your study config (compared on this Mac only, never sent)"
        )
    )
    return 0


def _profile(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import autosignin as auto

    if args.clear or args.name:
        cfg.site_profile = "" if args.clear else args.name.strip()
        cfgmod.save(paths, cfg)
    study = auto.study_profile(paths, cfg.site_profile)
    if study:
        print(f"site profile: {cfg.site_profile}")
        print(
            f"  uses workgraph's study {cfg.site_browser} ({study}): sign-in, "
            "re-sign-in, auto sign-in and signed-in indexing"
        )
        return 0
    known = auto.profiles(Path.home(), cfg.site_browser)
    folder = auto.profile_for(
        Path.home(), cfg.site_browser, cfg.site_profile, cfg.site_account
    )
    print(f"site profile: {cfg.site_profile or '(not set: the site account profile)'}")
    if folder:
        name, email = known.get(folder, ("", ""))
        print(
            f"  uses {cfg.site_browser} {folder} "
            f"({name or '?'}, {email or 'no Google'})"
        )
        return 0
    print(f"  {cfg.site_browser} has no such profile yet; known:")
    for f, (name, email) in sorted(known.items()):
        print(f"    {f:12} {name:28} {email}")
    print(
        "  (a new profile shows up once Chrome saves it: open it once, or quit Chrome)"
    )
    return 0 if args.name or args.clear else 1


def _base() -> Any:
    from workgraph.agents.study.commands import cli_site as base

    return base
