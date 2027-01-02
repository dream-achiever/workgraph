# SPDX-License-Identifier: Apache-2.0
"""Sign-in advice: should you sign in to a website, for your goal?

You sign in to many websites and then wonder whether one more (a vendor's
product site, an OCR tool, a course platform) is worth a login. This module
answers it for any host, from evidence workgraph already holds, and the daily
``study-sites`` run answers it for every site in the sign-in queue and every
site your browsers are signed in to, so you never have to ask:

1. your own choice (``choices.json``) and the review's removal log;
2. the index: a site workgraph reads says how many pages wait behind its
   login (``sign-in``) or that its public pages are enough (``public``);
3. the review rules (``siteindex_review.classify``: off-topic, marketing,
   tools, paid, ...) on its bookmark titles and home page title;
4. a company with a known engineering blog: read the blog, no login;
5. a product and sales site: its home page asks for demos, trials, pricing
   and quotes (``SALES_MIN`` such phrases) and its title has no software or
   AI word (``siteindex_review_rules.TECH``) - a login there opens trials and
   support, nothing to study (ABBYY's OCR site, 2026-12-19);
6. the goal judge (``goal_fit``: goal words, then meaning with the local
   embedding model in model hours) on the home page: ``add`` (fits, not
   indexed yet) or ``off-goal``; ``check`` while no model may run.

Verdicts: ``sign-in``, ``signed-in``, ``public``, ``add``, ``off-goal``,
``check``. Saved in ``siteindex/signin-advice.json`` (re-judged after
``FRESH_DAYS``) with a readable ``signin-advice.md``. With
``site_review_remove`` on, the daily run skips queue sites the rules or the
sales check find off-goal (logged in ``review-removed.json`` like the
review's own removals); the meaning check alone never removes a site.
Nothing is ever signed in or out: cookies are read by name only.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
Fetch = Callable[[str], bytes]

SIGN_IN, SIGNED, PUBLIC, ADD, OFF, CHECK = (
    "sign-in",
    "signed-in",
    "public",
    "add",
    "off-goal",
    "check",
)
VERDICTS = (SIGN_IN, SIGNED, PUBLIC, ADD, OFF, CHECK)
FILE = "signin-advice.json"
REPORT = "signin-advice.md"
FRESH_DAYS = 30  # a verdict older than this is judged again (goals change)
CHECK_DAYS = 1  # a ``check`` verdict is tried again the next day
PER_RUN = 25  # new hosts judged per daily run (each may fetch a home page)
RUN_SECONDS = 45.0  # the daily step's share of a run
SALES_MIN = 3
SALES = re.compile(
    r"\b(?:request|book|get|schedule|watch) (?:a |your )?(?:free )?demo\b"
    r"|\bcontact sales\b|\btalk to (?:sales|an expert|us)\b"
    r"|\b(?:free|start (?:a |your )?(?:free )?) ?trial\b|\bget a quote\b"
    r"|\bbuy now\b|\bpricing\b|\bplans? (?:and|&) pricing\b",
    re.I,
)
ADVICE_KEY = "signin_advice"  # the reason saved in review-removed.json
# goal words the review's TECH list leaves out ("Observability for the
# agentic era" is Grafana's title: its blog is on goal); read here only, so
# the review keeps its rules
GOAL_WORDS = re.compile(
    r"\b(agentic|observability|inference|vector|embeddings?|gpu|distributed"
    r"|streaming|serverless|open[- ]?source)\b",
    re.I,
)
# where the evidence came from; rules and sales are strong enough to act on
STRONG = frozenset({"choice", "removed", "rules", "sales"})
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_TWO_LEVEL = {"co", "com", "ac", "org", "gov", "net", "edu", "ne", "or"}


# ---------------------------------------------------------------- host names
def host_of(text: str) -> str:
    """``abbyy.com`` from ``ABBYY.com``, ``https://www.abbyy.com/en/`` or
    ``www.abbyy.com``."""
    t = text.strip().lower()
    if "://" not in t:
        t = "https://" + t
    return (urllib.parse.urlsplit(t).hostname or "").removeprefix("www.")


def site_of(host: str) -> str:
    """The registrable part of a cookie host: ``.accounts.google.com`` ->
    ``google.com``, ``www.bbc.co.uk`` -> ``bbc.co.uk``."""
    parts = host.lstrip(".").lower().removeprefix("www.").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _TWO_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def signed_hosts(home: Path, profile: str = "") -> set[str]:
    """Sites (registrable host) a Chromium browser profile holds a live
    session cookie for: the sites you are signed in to. Names only, read-only
    (``cookies.rows`` rules); a store that cannot be read is skipped."""
    from workgraph.agents.study.core import cookies
    from workgraph.agents.study.siteindex import signin

    now_us = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US
    out: set[str] = set()
    for _, db in cookies.stores(home, profile or signin.scope(home)):
        got: set[str] = set()
        try:
            con = _state.connect(db, immutable=True, timeout_s=5)
        except sqlite3.Error:
            continue
        try:
            for host_key, name, expires in con.execute(
                "SELECT host_key, name, expires_utc FROM cookies"
            ):
                if expires and expires < now_us:
                    continue
                n = str(name)
                if signin._SESSION.search(n) and not signin._NOT_SESSION.search(n):
                    s = site_of(str(host_key))
                    if "." in s:
                        got.add(s)
        except sqlite3.Error:
            pass
        finally:
            con.close()
        # an ad network sets a "uid" cookie on every page you read elsewhere;
        # a site you signed in to is one you opened yourself
        out |= got & visited(db)
    return out


def visited(cookie_db: Path) -> set[str]:
    """Sites opened as pages in the profile that owns ``cookie_db`` (its
    ``History``, read-only); empty when there is none."""
    folder = cookie_db.parent
    if folder.name == "Network":
        folder = folder.parent
    hist = folder / "History"
    if not hist.is_file():
        return set()
    out: set[str] = set()
    try:
        con = _state.connect(hist, immutable=True, timeout_s=5)
    except sqlite3.Error:
        return out
    try:
        for (url,) in con.execute("SELECT url FROM urls"):
            h = urllib.parse.urlsplit(str(url)).hostname
            if h:
                out.add(site_of(h))
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return out


# ------------------------------------------------------------------ evidence
def sales_count(raw: str) -> int:
    return len(SALES.findall(raw))


def is_vendor(title: str, raw: str) -> bool:
    """A product and sales home page: demos, trials, pricing, quotes, and a
    title with no software, AI or CS word. Course and interview platforms
    sell too, but say what they teach in the title (Educative, NeetCode)."""
    from workgraph.agents.study.siteindex import review_rules as rules

    return (
        sales_count(raw) >= SALES_MIN
        and not rules.TECH.search(title)
        and not GOAL_WORDS.search(title)
    )


def home_page(host: str, fetch: Fetch) -> tuple[str, str, str]:
    """``(title, text, raw html)`` of the site's home page; empty on failure."""
    from workgraph.agents.study.learnsites import sites

    try:
        raw = fetch(f"https://{host}/").decode("utf-8", "replace")
    except Exception as exc:  # unreachable, refused, bot check: no evidence
        _report.exception("study-sites", "home_page", exc, expected=_report.READ_ERRORS)
        close = getattr(exc, "close", None)  # an HTTPError holds its response
        if callable(close):  # open (2026-12-19: unclosed 403s in every run)
            with contextlib.suppress(Exception):
                close()
        return "", "", ""
    title, text = sites.page_text(raw)
    if not title:
        m = _TITLE.search(raw)
        title = " ".join(m.group(1).split()) if m else ""
    return title, text, raw


def _index_facts(paths: HubPaths, host: str) -> dict[str, Any] | None:
    """Walls, course pages, sign-in state of an indexed site; None when not
    indexed."""
    if store.folder(paths, host).name not in set(store.hosts(paths)):
        return None
    with store.connect(paths, host, create=False) as con:
        walls = con.execute(
            "SELECT COUNT(*) FROM pages WHERE status IN ('signin','premium')"
        ).fetchone()[0]
        ok = con.execute("SELECT COUNT(*) FROM pages WHERE status='ok'").fetchone()[0]
        seen = store.get_meta(con, "signin") or {}
        account = store.get_meta(con, "account")
    return {
        "walls": int(walls),
        "ok": int(ok),
        "state": seen.get("state", ""),
        "account": account or "",
    }


def _row(host: str, verdict: str, why: str, via: str, **extra: Any) -> dict[str, Any]:
    return {"host": host, "verdict": verdict, "why": why, "via": via} | extra


class Advisor:
    """Answers for many hosts in one run: the site list, choices, bookmark
    titles and the goal judge are loaded once."""

    def __init__(
        self,
        paths: HubPaths,
        *,
        sites: list[dict[str, Any]] | None = None,
        fetch: Fetch | None = None,
        judge: Any = "lazy",
        home: Path | None = None,
        is_signed: Callable[[str], bool] | None = None,
        titles: dict[str, list[str]] | None = None,
    ) -> None:
        from workgraph.agents.study.siteindex import review, signin

        self.paths = paths
        if sites is None:
            from workgraph.agents.study.siteindex import crawl

            sites = crawl.candidates(paths)
        self.sites = {s["host"]: s for s in sites}
        if fetch is None:
            from workgraph.agents.study.siteindex.http import page

            fetch = page
        self.fetch = fetch
        self._judge = judge
        self.home = home or Path.home()
        self.is_signed = is_signed or (
            lambda h: (
                signin.signed_in(self.home, h) or signin.storage_signed_in(self.home, h)
            )
        )
        self.choices = signin.choices(paths)
        self.removed = review.removed(paths)
        self.kept = review.kept(paths)
        if titles is None:
            from workgraph.agents.study.browser import bookmarks

            titles = review.titles_by_host(bookmarks.items(paths))
        self.titles = titles
        self.waiting: set[str] = set()

    def judge(self) -> Any:
        """The goal judge (``goal_fit.judge(always=True)``), None without
        goals; built on first use."""
        if self._judge == "lazy":
            from workgraph.agents.study.siteindex import goal_fit

            self._judge = goal_fit.judge(self.paths, always=True)
        return self._judge

    def advise(self, host: str, fetch_home: bool = True) -> dict[str, Any]:
        host = host_of(host)
        if not host:
            return _row(host, CHECK, "not a website address", "input")
        choice = self.choices.get(host)
        if choice == "skip":
            key = (self.removed.get(host) or {}).get("why")
            why = _heading(key) if key else "you chose to skip it"
            return _row(host, OFF, f"never indexed ({why})", "choice")
        if host in self.removed:
            return _row(
                host,
                OFF,
                f"removed by the review ({_heading(self.removed[host].get('why'))})",
                "removed",
            )
        site = self.sites.get(host)
        if site is not None:
            return self._indexed(host, site, choice, fetch_home)
        return self._new(host, fetch_home)

    # a site workgraph lists for indexing: the index decides
    def _indexed(
        self, host: str, site: dict[str, Any], choice: str | None, fetch_home: bool
    ) -> dict[str, Any]:
        from workgraph.agents.study.siteindex import review

        if site.get("blog_for"):
            return _row(
                host,
                PUBLIC,
                f"its engineering blog is read without sign-in ({site['blog_for']})",
                "blog",
            )
        facts = _index_facts(self.paths, host) or {}
        walls = int(facts.get("walls") or 0)
        key = (
            ""
            if host in self.kept
            else review.classify(site, self.titles.get(host, []))
        )
        if key and key not in review.REVIEW_ONLY:
            return _row(
                host, OFF, f"the review rules flag it: {_heading(key)}", "rules"
            )
        # a wall on a product site guards its app, not lessons: buffer.com's 4
        # walls were integration pages, and the walls once skipped this check,
        # so a social-media SaaS read "fits your goal" and got an automatic
        # sign-in (2026-12-26). No site with walls that teaches was flagged
        # (12 of 12 kept: algomaster, bytebytego, deeplearning.ai ...). The
        # same for "signed in with another account": barnesandnoble.com, a
        # bookstore two blogs linked a book on, was next (1 of 2 flagged)
        other = facts.get("account") == "other"
        if (
            host not in self.kept
            and fetch_home
            and (walls or other or not facts.get("ok"))
        ):
            title, _, raw = home_page(host, self.fetch)
            if raw and is_vendor(title, raw):
                return _row(host, OFF, _vendor_why(raw), "sales", title=title)
        signed = self.is_signed(host)
        if signed and facts.get("account") != "other":
            return _row(
                host,
                SIGNED,
                "you are signed in; the index reads it with your session",
                "index",
                walls=walls,
            )
        if facts.get("account") == "other":
            return _row(
                host,
                SIGN_IN,
                "signed in with another account: sign in with yours",
                "index",
                walls=walls,
            )
        if (
            walls
            or choice == "signin"
            or facts.get("state") == "needs"
            or (host in self.waiting)
        ):
            n = f"{walls} pages wait behind its login" if walls else "it waits for you"
            return _row(host, SIGN_IN, f"fits your goal and {n}", "index", walls=walls)
        return _row(
            host,
            PUBLIC,
            "fits your goal; its public pages are enough (no page met a login wall)",
            "index",
        )

    # a site workgraph does not list: rules, company blog, sales, goal judge
    def _new(self, host: str, fetch_home: bool) -> dict[str, Any]:
        from workgraph.agents.study.siteindex import companies, review

        blog = companies.blog_for(host)
        if blog:
            return _row(
                host,
                PUBLIC,
                f"a company site: read its engineering blog without sign-in ({blog})",
                "blog",
                url=blog,
            )
        titles = list(self.titles.get(host, []))
        title, text, raw = home_page(host, self.fetch) if fetch_home else ("", "", "")
        if title:
            titles.append(title)
        key = review.classify({"host": host}, titles)
        if key and key not in review.REVIEW_ONLY:
            return _row(
                host,
                OFF,
                f"the review rules flag it: {_heading(key)}",
                "rules",
                title=title,
            )
        if raw and is_vendor(title, raw):
            return _row(host, OFF, _vendor_why(raw), "sales", title=title)
        if not raw:
            return _row(
                host,
                CHECK,
                "its home page could not be read; tried again tomorrow",
                "fetch",
            )
        j = self.judge()
        if j is None:
            return _row(
                host,
                CHECK,
                "no study goals set (workgraph agents study goal)",
                "goal",
                title=title,
            )
        f = j.fit(f"https://{host}/", title, text, "page", meaning_only=True)
        if f["verdict"] == "keep":
            return _row(
                host,
                ADD,
                f"fits your goal ({f.get('goal') or 'goal topic'}); not indexed yet",
                "goal",
                title=title,
                url=f"https://{host}/",
            )
        if f["verdict"] == "off-goal":
            return _row(
                host,
                OFF,
                "its home page is far from every goal topic",
                "goal",
                title=title,
            )
        why = getattr(j, "why_not", "") or "no embedding model may run now"
        return _row(
            host,
            CHECK,
            f"the goal check needs the local model ({why}); tried again tomorrow",
            "goal",
            title=title,
        )


def _heading(key: Any) -> str:
    from workgraph.agents.study.siteindex import review

    if key == ADVICE_KEY:
        return "sign-in advice: not for your goal"
    return dict(review.headings()).get(str(key), str(key))


def _vendor_why(raw: str) -> str:
    return (
        f"a company's product and sales site ({sales_count(raw)} demo, trial, pricing "
        "or quote links): a login opens trials and support, nothing to study"
    )


def command(row: dict[str, Any]) -> str:
    """The one command that acts on a verdict ("" when nothing to do)."""
    host, v = row["host"], row["verdict"]
    pre = "workgraph agents study"
    if v == SIGN_IN:
        return f"{pre} site signin --auto {host}"
    if v == ADD:
        return f"{pre} sites add {row.get('url') or f'https://{host}/'}"
    if v == OFF and row.get("via") not in ("choice", "removed"):
        return f"{pre} site signin --skip {host}"
    return ""


def answer(row: dict[str, Any]) -> str:
    """Plain words: sign in or not, and why."""
    lead = {
        SIGN_IN: "Yes, sign in",
        SIGNED: "Already signed in",
        PUBLIC: "No sign-in needed",
        ADD: "Worth it: index it",
        OFF: "No, don't sign in",
        CHECK: "Not decided yet",
    }[row["verdict"]]
    return f"{lead}: {row['why']}"


# ------------------------------------------------------------------- storage
def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / FILE


def load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(path_of(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"hosts": {}}
    if not isinstance(data, dict) or not isinstance(data.get("hosts"), dict):
        return {"hosts": {}}
    return data


def off_goal(paths: HubPaths) -> set[str]:
    """Hosts the advice found off your goal on firm evidence (your choice, a
    removal, the review rules, a sales site: ``STRONG``). The sign-in job
    and ``signin --auto`` spend no sign-in on them; meaning alone (``goal``)
    never decides, as for removal."""
    return {
        str(h)
        for h, r in load(paths)["hosts"].items()
        if isinstance(r, dict) and r.get("verdict") == OFF and r.get("via") in STRONG
    }


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    p = path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))
    write_text_atomic(p.parent / REPORT, report(data))


def due(row: dict[str, Any] | None, today: dt.date) -> bool:
    if not row:
        return True
    try:
        age = (today - dt.date.fromisoformat(str(row.get("day")))).days
    except ValueError:
        return True
    return age >= (CHECK_DAYS if row.get("verdict") == CHECK else FRESH_DAYS)


def report(data: dict[str, Any]) -> str:
    """``signin-advice.md``: what to do, grouped by verdict."""
    rows = list(data.get("hosts", {}).values())
    lines = [
        "# Sign-in advice",
        "",
        f"Updated {data.get('day', '')}. Should you sign in to a website, for your"
        " goal? Ask about any site: `workgraph agents study site advise HOST`.",
    ]
    heads = [
        (SIGN_IN, "Sign in (pages wait behind the login)"),
        (ADD, "You are signed in and it fits your goal, but it is not indexed yet"),
        (OFF, "Don't sign in (not for your goal)"),
        (CHECK, "Not decided yet"),
    ]
    for v, head in heads:
        got = sorted(
            (r for r in rows if r.get("verdict") == v and shown(r)),
            key=lambda r: r["host"],
        )
        if not got:
            continue
        lines += ["", f"## {head} ({len(got)})", ""]
        for r in got:
            cmd = command(r)
            done = " (removed automatically)" if r.get("removed") else ""
            lines.append(
                f"- {r['host']}: {r['why']}{done}"
                + (f" - `{cmd}`" if cmd and not r.get("removed") else "")
            )
    ok = sum(1 for r in rows if r.get("verdict") in (SIGNED, PUBLIC))
    other = sum(
        1 for r in rows if not shown(r) and r.get("verdict") not in (SIGNED, PUBLIC)
    )
    lines += [
        "",
        f"{ok} sites need nothing from you (signed in already, or their "
        "public pages are enough).",
    ]
    if other:
        lines.append(
            f"{other} sites you are signed in to are not for study (mail, banking, "
            "shopping, tools): nothing to do, keep using them as you like."
        )
    return "\n".join([*lines, ""])


def shown(row: dict[str, Any]) -> bool:
    """Listed in the report? A site you are signed in to for your own life
    (bank, mail) is no "don't sign in" advice: only one that fits your goal
    (``add``) is listed; queue sites and sites you asked about always are."""
    if row.get("signed") and not row.get("queue"):
        return row.get("verdict") in (ADD, SIGN_IN)
    return True


# ----------------------------------------------------------------- daily run
def daily(
    paths: HubPaths,
    cfg: Any = None,
    today: dt.date | None = None,
    log: Log = lambda m: None,
    *,
    advisor: Advisor | None = None,
    signed: Iterable[str] | None = None,
    deadline: float | None = None,
    per_run: int = PER_RUN,
) -> dict[str, Any]:
    """Advice for every sign-in queue site and every site you are signed in
    to that is due (new, ``check`` from an earlier day, or older than
    ``FRESH_DAYS``); at most ``per_run`` home pages fetched, none past
    ``deadline`` (``time.monotonic()``). With ``site_review_remove`` on,
    queue sites found off-goal by strong evidence are skipped."""
    from workgraph.agents.study.siteindex import signin
    from workgraph.agents.study.siteindex import signin_queue as squeue

    today = today or clock.today()
    adv = advisor or Advisor(paths)
    adv.waiting = set(signin.waiting(paths))
    # the queue the daily reminder sends you to (squeue.COMMAND)
    queue = list(dict.fromkeys(r["host"] for r in squeue.queue(paths)))
    if signed is None:
        signed = signed_hosts(adv.home)
    mine = sorted(set(signed) - set(adv.sites) - set(queue))
    data = load(paths)
    live = set(queue) | set(mine)
    # a site that left the queue and your sign-ins, unless you asked about it
    # or the sign-in step judged it (``signin_job.on_goal``: ``todo``)
    rows: dict[str, Any] = {
        h: r
        for h, r in data["hosts"].items()
        if h in live or r.get("asked") or r.get("todo")
    }
    judged = fetched = 0
    stopped = ""
    for host, in_queue in [(h, True) for h in queue] + [(h, False) for h in mine]:
        if not due(rows.get(host), today):
            continue
        if fetched >= per_run:
            stopped = "per-run limit"
            break
        if deadline is not None and time.monotonic() >= deadline:
            stopped = "time"
            break
        row = adv.advise(host)
        fetched += 1  # an upper bound: indexed sites with walls fetch nothing
        row |= {"day": today.isoformat(), "queue": in_queue, "signed": not in_queue}
        if (rows.get(host) or {}).get("asked"):
            row["asked"] = True
        rows[host] = row
        judged += 1
    removed = _act(paths, cfg, rows, log)
    data |= {"day": today.isoformat(), "hosts": rows}
    save(paths, data)
    counts: dict[str, int] = {}
    for r in rows.values():
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    if judged or removed:
        log(
            f"sign-in advice: judged {judged} sites"
            + (
                f", removed {len(removed)} off-goal from the sign-in queue"
                if removed
                else ""
            )
            + f"; {_counts_line(counts)}"
        )
    return {"judged": judged, "removed": removed, "counts": counts, "stopped": stopped}


def _counts_line(counts: dict[str, int]) -> str:
    return ", ".join(f"{counts[v]} {v}" for v in VERDICTS if counts.get(v))


def _act(paths: HubPaths, cfg: Any, rows: dict[str, Any], log: Log) -> list[str]:
    """Skip queue sites found off-goal by rules or the sales check, when
    ``site_review_remove`` is on (the review's auto-remove switch)."""
    if cfg is None or not getattr(cfg, "site_review_remove", False):
        return []
    from workgraph.agents.study.siteindex import review

    hosts = [
        h
        for h, r in rows.items()
        if r.get("verdict") == OFF
        and r.get("queue")
        and r.get("via") in STRONG
        and r.get("via") not in ("choice", "removed")
        and not r.get("removed")
    ]
    if not hosts:
        return []
    found: dict[str, list[tuple[int, dict[str, Any], list[str]]]] = {
        ADVICE_KEY: [(0, {"host": h}, []) for h in hosts]
    }
    done = review.auto_remove(paths, found)
    for h in done:
        rows[h]["removed"] = True
        log(f"sign-in advice: {h} left the sign-in queue: {rows[h]['why']}")
    return done
