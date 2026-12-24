# SPDX-License-Identifier: Apache-2.0
"""What you read, watched, searched and applied to, from browser history (ADR-0077 §33).

``study history on --profile <email or folder>`` turns this on; it is off by
default. Each daily run (and ``study history sync``) copies the ``History``
database of the chosen Chromium profiles (Chrome, Brave, Edge, Arc,
Chromium), reads only the visits since the last run, and keeps the few kinds
of visit study can use:

- ``read``: an article on a learning site (your sites, the catalog, sites
  read on demand). Home and section pages are dropped.
- ``leetcode``: a problem page; problems opened but never solved are
  finished first by ``career coding`` (mastery ``recommend``).
- ``video``: a video whose title is about an interview or study topic.
- ``job``: a job posting (applicant-tracking sites, LinkedIn jobs); its
  company becomes a study target (``targets.py``).
- searches with at least two study-topic words (``SEARCH_MIN``).

Everything else (mail, banking, sign-in pages, your employer's tools, plain
searches) is never written down; sign-in, redirect, tracking and account
pages (``noise``) never count as reading even on a learning site's host, and
a ``/job/<id>`` page on a job board the ATS parser does not know is kept as a
job (``board_job``). A visit counts only when you opened it
(a link, typed, a bookmark, the address bar), not a reload, a sub-frame or a
restored tab, and a page is kept once with the days you opened it, so a tab
reopened every morning is one page. Tabs opened together from a bookmark
folder ("Open all", ``BULK_MIN`` or more in a few seconds) were opened, not
read: they never count as reading. Problem pages the profile knows without a
visit of its own (synced from your phone or another Mac, or older than the
browser's visits) are kept too. Browsers keep about 90 days of history;
this keeps what it chose for good, in ``~/.agents/study/history/`` (owner
read-only). Nothing is sent anywhere; recall cards are written by local
models (``history_recall.py``).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import shutil
import sqlite3
import tempfile
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser.history_classify import (
    _ATS_SUBDOMAIN as _ATS_SUBDOMAIN,
)
from workgraph.agents.study.browser.history_classify import (
    _CHAT_DEFAULT as _CHAT_DEFAULT,
)
from workgraph.agents.study.browser.history_classify import _JOB_ID_KEYS as _JOB_ID_KEYS
from workgraph.agents.study.browser.history_classify import _JOB_PATH as _JOB_PATH
from workgraph.agents.study.browser.history_classify import _LC as _LC
from workgraph.agents.study.browser.history_classify import APP_LABELS as APP_LABELS
from workgraph.agents.study.browser.history_classify import APPLIED as APPLIED
from workgraph.agents.study.browser.history_classify import CHAT as CHAT
from workgraph.agents.study.browser.history_classify import (
    CHAT_TITLE_CHARS as CHAT_TITLE_CHARS,
)
from workgraph.agents.study.browser.history_classify import (
    CHAT_TITLE_WORDS as CHAT_TITLE_WORDS,
)
from workgraph.agents.study.browser.history_classify import (
    GENERAL_HOSTS as GENERAL_HOSTS,
)
from workgraph.agents.study.browser.history_classify import JUDGES as JUDGES
from workgraph.agents.study.browser.history_classify import NOISE_PATH as NOISE_PATH
from workgraph.agents.study.browser.history_classify import NOISE_QUERY as NOISE_QUERY
from workgraph.agents.study.browser.history_classify import PREP_HOSTS as PREP_HOSTS
from workgraph.agents.study.browser.history_classify import PREP_WORDS as PREP_WORDS
from workgraph.agents.study.browser.history_classify import QUESTION as QUESTION
from workgraph.agents.study.browser.history_classify import VIDEO_HOSTS as VIDEO_HOSTS
from workgraph.agents.study.browser.history_classify import VIDEO_MIN as VIDEO_MIN
from workgraph.agents.study.browser.history_classify import _host as _host
from workgraph.agents.study.browser.history_classify import _job_company as _job_company
from workgraph.agents.study.browser.history_classify import _job_id as _job_id
from workgraph.agents.study.browser.history_classify import _on as _on
from workgraph.agents.study.browser.history_classify import board_job as board_job
from workgraph.agents.study.browser.history_classify import classify as classify
from workgraph.agents.study.browser.history_classify import classify_why as classify_why
from workgraph.agents.study.browser.history_classify import (
    judge_problem as judge_problem,
)
from workgraph.agents.study.browser.history_classify import noise as noise
from workgraph.agents.study.browser.history_classify import prep_words as prep_words
from workgraph.agents.study.config import read_obj, study_dir
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
EPOCH = dt.datetime(1601, 1, 1, tzinfo=dt.UTC)  # Chromium time zero
# transition & 0xFF: link, typed, bookmark, generated (address bar), keyword
OPENED = (0, 1, 2, 5, 9)
SEARCH_MIN = 1  # study-topic words a search needs to be kept, besides a question
BULK_SKIP = ("read", "video")  # opened in a bulk burst: not reading or watching


def folder(paths: HubPaths) -> Path:
    return study_dir(paths) / "history"


def config(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(folder(paths) / "config.json")
    data.setdefault("enabled", False)
    data.setdefault("profiles", [])
    data.setdefault("deny", [])
    data.setdefault("cursors", {})
    return data


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    write_text_atomic(
        path, json.dumps(data, indent=1, ensure_ascii=False) + "\n", mode=0o600
    )


def save_config(paths: HubPaths, data: dict[str, Any]) -> None:
    _write(folder(paths) / "config.json", data)


def load(paths: HubPaths) -> dict[str, Any]:
    """``{"pages": {url: row}, "searches": {term: row}}``."""
    data = read_obj(folder(paths) / "pages.json")
    if not isinstance(data.get("pages"), dict):
        data["pages"] = {}
    if not isinstance(data.get("searches"), dict):
        data["searches"] = {}
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    _write(folder(paths) / "pages.json", data)


# ------------------------------------------------------------------ profiles
def files(home: Path, profiles: list[str]) -> list[tuple[str, str, Path]]:
    """``(browser, profile folder, History file)`` for the named profiles
    (folder like ``Default`` or the signed-in email); every profile when
    ``profiles`` is empty."""
    from workgraph.agents.study.core import signin

    want = {p.lower() for p in profiles}
    out = []
    for browser, rel in signin.BROWSERS.items():
        root = home / rel
        if not root.is_dir():
            continue
        for name, who in signin._profiles(root).items():
            if want and not want & {name.lower(), who.lower()}:
                continue
            f = root / name / "History"
            if f.is_file():
                out.append((browser, name, f))
    return out


def profiles(home: Path) -> list[tuple[str, str, str]]:
    """``(browser, folder, signed-in email or name)`` of every profile with history."""
    from workgraph.agents.study.core import signin

    out = []
    for browser, rel in signin.BROWSERS.items():
        root = home / rel
        if root.is_dir():
            for name, who in signin._profiles(root).items():
                if (root / name / "History").is_file():
                    out.append((browser, name, who))
    return out


@dataclass(frozen=True)
class Visit:
    url: str
    title: str
    at: dt.datetime
    raw: int  # Chromium microseconds, the cursor
    bulk: bool = False  # one of many bookmarks opened at once ("Open all")


AUTO_BOOKMARK = 2
# "Open all" on a bookmark folder opens every tab in the same second or two;
# those tabs were opened, not read, so they never count as reading
BULK_MIN = 5
BULK_GAP_US = 3_000_000
_PROBLEM_URLS = "https://leetcode.com/problems/%"


def bulk_opened(rows: list[tuple[int, int]]) -> set[int]:
    """Indexes of ``(visit_time, transition)`` rows that belong to a burst of
    at least ``BULK_MIN`` bookmark opens, each within ``BULK_GAP_US`` of the
    previous one."""
    marks = [(t, i) for i, (t, tr) in enumerate(rows) if tr & 0xFF == AUTO_BOOKMARK]
    marks.sort()
    out: set[int] = set()
    run: list[int] = []
    last = None
    for t, i in marks:
        if last is not None and t - last > BULK_GAP_US:
            if len(run) >= BULK_MIN:
                out.update(run)
            run = []
        run.append(i)
        last = t
    if len(run) >= BULK_MIN:
        out.update(run)
    return out


def read_db(
    path: Path, since: int = 0
) -> tuple[list[Visit], list[tuple[str, int]], list[Visit]]:
    """``visits`` plus pages the profile knows with no visit of its own:
    synced from your other devices (Chrome Sync keeps the page, not the
    visit) or older than the browser's 90 days of visits. They carry their
    last visit time, so the ``since`` cursor applies to them too (problem
    pages are read every time: a device can sync an old one later)."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "History"
        shutil.copy2(path, copy)
        for extra in ("-wal", "-journal"):
            side = path.with_name(path.name + extra)
            if side.is_file():
                shutil.copy2(side, Path(tmp) / f"History{extra}")
        con = _state.connect(copy, readonly=True, timeout_s=5)
        try:
            rows = con.execute(
                "SELECT u.url, u.title, v.visit_time, v.transition FROM visits v "
                "JOIN urls u ON u.id = v.url WHERE v.visit_time > ? "
                "ORDER BY v.visit_time",
                (since,),
            ).fetchall()
            terms: list[tuple[str, int]] = []
            with contextlib.suppress(sqlite3.DatabaseError):
                terms = con.execute(
                    "SELECT k.term, u.last_visit_time FROM keyword_search_terms k "
                    "JOIN urls u ON u.id = k.url_id WHERE u.last_visit_time > ?",
                    (since,),
                ).fetchall()
            synced = con.execute(
                "SELECT u.url, u.title, u.last_visit_time FROM urls u "
                "WHERE u.last_visit_time > 0 AND (u.last_visit_time > ? OR "
                "u.url LIKE ?) AND NOT EXISTS "
                "(SELECT 1 FROM visits v WHERE v.url = u.id)",
                (since, _PROBLEM_URLS),
            ).fetchall()
        finally:
            con.close()
    bulk = bulk_opened([(int(vt), int(tr)) for _, _, vt, tr in rows])
    out = [
        Visit(
            unwrap(str(u)),
            str(t or ""),
            EPOCH + dt.timedelta(microseconds=int(vt)),
            int(vt),
            i in bulk,
        )
        for i, (u, t, vt, tr) in enumerate(rows)
        if int(tr) & 0xFF in OPENED and str(u).startswith(("http://", "https://"))
    ]
    problems = [
        Visit(
            unwrap(str(u)), str(t or ""), EPOCH + dt.timedelta(microseconds=int(vt)), 0
        )
        for u, t, vt in synced
        if str(u).startswith(("http://", "https://"))
    ]
    return out, [(str(t), int(ts)) for t, ts in terms if t], problems


def visits(path: Path, since: int = 0) -> tuple[list[Visit], list[tuple[str, int]]]:
    """Opened visits after ``since`` and ``(search term, last time)``, read from
    a copy (the browser keeps the file locked)."""
    out, terms, _ = read_db(path, since)
    return out, terms


# ------------------------------------------------------------------ classify
_AMP = re.compile(r"^https?://(?:www\.)?google\.[a-z.]+/amp/s/(.+)$")


def unwrap(url: str) -> str:
    """A Google AMP link (``google.co.in/amp/s/site/page/amp/``) -> the page."""
    m = _AMP.match(url)
    if not m:
        return url
    inner = re.sub(r"/amp/?$", "/", m[1])
    return "https://" + inner


def learning_hosts(paths: HubPaths) -> set[str]:
    from workgraph.agents.study.learnsites import sites, sites_catalog

    hosts = {sites.host_of(s["url"]) for s in sites.load(paths)}
    hosts |= {sites.host_of(r["url"]) for r in sites_catalog.load()}
    hosts |= set(sites.lookup_hosts(paths))
    return {h.removeprefix("www.") for h in hosts if h}


def _clean_url(url: str) -> str:
    """Drop fragments and tracking parameters so one page is one row."""
    p = urllib.parse.urlsplit(url)
    q = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query)
        if not k.startswith(("utm_", "ref", "fbclid", "gclid"))
    ]
    if _host(url) in VIDEO_HOSTS:
        q = [(k, v) for k, v in q if k == "v"]
    return urllib.parse.urlunsplit(
        (p.scheme, p.netloc, p.path, urllib.parse.urlencode(q), "")
    )


def merge(
    data: dict[str, Any],
    found: Iterator[tuple[Visit, dict[str, Any]]],
    deny: set[str],
) -> int:
    """Add visits to ``data``; returns the number of new pages."""
    pages = data["pages"]
    new = 0
    for v, row in found:
        host = _host(v.url)
        if host in deny or any(host.endswith("." + d) for d in deny):
            continue
        row = dict(row)
        url = _clean_url(v.url)
        key = str(row.pop("canon", "") or url)  # one problem / one job = one row
        day = v.at.date().isoformat()
        old = pages.get(key)
        if old is None:
            new += 1
            pages[key] = {
                **row,
                "url": url if key.startswith("job:") else key,
                "host": host,
                "title": v.title[:200],
                "first": day,
                "last": day,
                "days": [day],
            }
            continue
        old["last"] = max(old.get("last", day), day)
        if day not in old.setdefault("days", []):
            old["days"] = sorted({*old["days"], day})[-60:]
        if v.title and not old.get("title"):
            old["title"] = v.title[:200]
        for field in ("role", "company"):  # an apply page may lack them
            if row.get(field) and not old.get(field):
                old[field] = str(row[field])[:200]
        if row.get("applied"):
            old["applied"] = True
    return new


def add_visits(
    data: dict[str, Any],
    vs: list[Visit],
    learning: set[str],
    table: dict[str, set[str]],
    deny: set[str],
) -> int:
    """Classify ``vs`` and merge what is kept; an AI chat title becomes a
    question in ``searches`` (source ``chat``), not a page. Returns new pages."""
    asks: list[Visit] = []

    def kept() -> Iterator[tuple[Visit, dict[str, Any]]]:
        for v in vs:
            row = classify(v.url, v.title, learning, table)
            if row is None or (v.bulk and row["kind"] in BULK_SKIP):
                continue
            if row["kind"] == "ask":
                asks.append(v)
                continue
            yield v, row

    new = merge(data, kept(), deny)
    for v in asks:
        t = re.sub(r"\s+", " ", v.title.strip().lower())[:160]
        day = v.at.date().isoformat()
        row = data["searches"].setdefault(
            t, {"first": day, "last": day, "n": 0, "source": "chat"}
        )
        row["last"] = max(row["last"], day)
        row["first"] = min(row.get("first", day), day)
        row["days"] = sorted({*row.get("days", []), day})[-60:]
        row["n"] = len(row["days"])  # days asked: a re-read never double counts
    return new


def merge_searches(
    data: dict[str, Any], terms: list[tuple[str, int]], table: dict[str, set[str]]
) -> int:
    kept = 0
    for term, ts in terms:
        t = re.sub(r"\s+", " ", term.strip().lower())[:160]
        if not t or "site:" in t or not QUESTION.search(t):
            continue
        if prep_words(t, table) < SEARCH_MIN:
            continue
        day = (EPOCH + dt.timedelta(microseconds=ts)).date().isoformat()
        row = data["searches"].setdefault(t, {"first": day, "last": day, "n": 0})
        row["last"] = max(row["last"], day)
        row["n"] = int(row.get("n", 0)) + 1
        kept += 1
    return kept


def sync(
    paths: HubPaths, home: Path | None = None, log: Log = lambda m: None
) -> dict[str, int]:
    """Read new visits of the chosen profiles; counts by kind (new pages)."""
    from workgraph.agents.study.learnsites import sites_catalog

    cfg = config(paths)
    if not cfg["enabled"]:
        return {}
    home = home or Path.home()
    table = sites_catalog.fields()
    learning = learning_hosts(paths)
    deny = {str(d).lower().removeprefix("www.") for d in cfg["deny"]}
    data = load(paths)
    before = {u: r["kind"] for u, r in data["pages"].items()}
    found = files(home, cfg["profiles"])
    if not found:
        log(
            "history: no browser profile matches " + (", ".join(cfg["profiles"]) or "-")
        )
        return {}
    for browser, name, path in found:
        key = f"{browser}/{name}"
        since = int(cfg["cursors"].get(key) or 0)
        try:
            vs, terms, synced = read_db(path, since)
        except (OSError, sqlite3.DatabaseError) as exc:
            log(f"history: {key}: unreadable ({exc}); next run tries again")
            continue

        add_visits(data, [*vs, *synced], learning, table, deny)
        merge_searches(data, terms, table)
        if vs:
            cfg["cursors"][key] = max(v.raw for v in vs)
    out: dict[str, int] = {}
    for u, r in data["pages"].items():
        if u not in before:
            out[r["kind"]] = out.get(r["kind"], 0) + 1
    data["synced"] = clock.local().isoformat(timespec="seconds")
    save(paths, data)
    cfg["last_sync"] = data["synced"]
    save_config(paths, cfg)
    log(f"history: {json.dumps(out) if out else 'nothing new'}")
    return out


def oldest_visit(path: Path) -> dt.date | None:
    """The first day the profile still has visits for (about 90 days back)."""
    try:
        vs, _, _ = read_db(path, 0)
    except (OSError, sqlite3.DatabaseError):
        return None
    return min((v.at.date() for v in vs), default=None)


def rebuild(
    paths: HubPaths, home: Path | None = None, log: Log = lambda m: None
) -> dict[str, int]:
    """Read the browser's whole history again with today's rules.

    Every visit is read again from the start, so rows today's rules add
    (synced problems) appear. A reading or video row the browser still has
    visits for is dropped only when every one of its visits was a bulk open;
    a row whose page lost its title in the browser stays as it was, and so
    does everything older than the browser's visits."""
    from workgraph.agents.study.learnsites import sites_catalog

    cfg = config(paths)
    if not cfg["enabled"]:
        return {}
    found = files(home or Path.home(), cfg["profiles"])
    opened: set[str] = set()
    seen: set[str] = set()
    oldest: list[dt.date] = []
    for _, _, f in found:
        try:
            vs, _, _ = read_db(f, 0)
        except (OSError, sqlite3.DatabaseError):
            continue
        oldest += [min(v.at.date() for v in vs)] if vs else []
        for v in vs:
            url = _clean_url(v.url)
            seen.add(url)
            if not v.bulk:
                opened.add(url)
    if not oldest:
        log("history: no readable profile; nothing rebuilt")
        return {}
    cut = min(oldest).isoformat()
    learning = learning_hosts(paths)
    data = load(paths)
    dropped = [
        u
        for u, r in data["pages"].items()
        if r.get("kind") in BULK_SKIP
        and str(r.get("first", "")) >= cut
        and u in seen
        and u not in opened
    ]
    noisy = [
        u
        for u, r in data["pages"].items()
        if r.get("kind") in BULK_SKIP and _not_reading(str(r.get("url") or u), learning)
    ]
    # board jobs are derived again from the visits with today's rules
    boards = [
        u
        for u, r in data["pages"].items()
        if u.startswith("job:board:") and str(r.get("first", "")) >= cut
    ]
    for u in [*dropped, *noisy, *boards]:
        data["pages"].pop(u, None)
    table = sites_catalog.fields()
    pasted = [  # kept by an older rule: a pasted message (private) or not a topic
        t
        for t, r in data["searches"].items()
        if r.get("source") == "chat"
        and classify_why("https://chatgpt.com/c/x", t, set(), table)[0] is None
    ]
    for t in pasted:
        data["searches"].pop(t, None)
    save(paths, data)
    cfg["cursors"] = {}
    save_config(paths, cfg)
    log(
        f"history: re-reading since {cut}; dropped {len(dropped)} bulk-only and "
        f"{len(noisy)} sign-in, portal or job page(s) kept as reading"
        + (f"; {len(pasted)} chat title(s) today's rules drop" if pasted else "")
    )
    return sync(paths, home, log)


def _not_reading(url: str, learning: set[str]) -> bool:
    """A reading row today's rules would not keep as reading: a sign-in or
    tracking page, a job posting, or a page of an app sub-host."""
    if noise(url) or board_job(url, "") is not None:
        return True
    host = _host(url)
    return host not in learning and host.split(".")[0] in APP_LABELS


def due(paths: HubPaths, today: dt.date | None = None) -> bool:
    """Once a day is enough."""
    today = today or clock.today()
    cfg = config(paths)
    return (
        bool(cfg["enabled"]) and str(cfg.get("last_sync", ""))[:10] < today.isoformat()
    )


def of_kind(data: dict[str, Any], kind: str) -> list[tuple[str, dict[str, Any]]]:
    rows = [(u, r) for u, r in data["pages"].items() if r.get("kind") == kind]
    rows.sort(key=lambda x: (x[1].get("last", ""), x[0]), reverse=True)
    return rows


def opened_problems(paths: HubPaths) -> dict[str, str]:
    """LeetCode slug -> the last day you opened it (for career coding)."""
    return {
        str(r["key"]): str(r.get("last", ""))
        for _, r in of_kind(load(paths), "leetcode")
        if r.get("key")
    }


# ------------------------------------------------------------------- explain
def explain(paths: HubPaths, home: Path | None = None, top: int = 25) -> dict[str, Any]:
    """Every visit the browser still has, classified with today's rules:
    per host, how many pages were kept (by kind) and dropped (by reason).
    Read-only: nothing is written."""
    from collections import Counter

    from workgraph.agents.study.learnsites import sites_catalog

    cfg = config(paths)
    table = sites_catalog.fields()
    learning = learning_hosts(paths)
    pages: dict[str, tuple[str, str]] = {}  # url -> (host, outcome)
    for _, _, f in files(home or Path.home(), cfg["profiles"]):
        try:
            vs, _, synced = read_db(f, 0)
        except (OSError, sqlite3.DatabaseError):
            continue
        for v in [*vs, *synced]:
            url = _clean_url(v.url)
            if url in pages:
                continue
            row, why = classify_why(v.url, v.title, learning, table)
            if row is not None and v.bulk and row["kind"] in BULK_SKIP:
                row, why = None, "opened in a bulk 'Open all' burst"
            pages[url] = (_host(url), f"kept:{row['kind']}" if row else f"drop:{why}")
    per: dict[str, Counter[str]] = {}
    for host, outcome in pages.values():
        per.setdefault(host, Counter())[outcome] += 1
    totals: Counter[str] = Counter(o for _, o in pages.values())
    hosts = sorted(per.items(), key=lambda kv: -sum(kv[1].values()))[:top]
    return {
        "pages": len(pages),
        "kept": sum(n for o, n in totals.items() if o.startswith("kept:")),
        "totals": dict(totals.most_common()),
        "hosts": [{"host": h, **dict(c.most_common())} for h, c in hosts],
    }


# -------------------------------------------------------------------- takeout
# Google Takeout "Chrome" export: page_transition names -> Chromium core codes
_TAKEOUT_TRANSITION = {"LINK": 0, "TYPED": 1, "AUTO_BOOKMARK": 2,
                       "GENERATED": 5, "KEYWORD": 9}  # fmt: skip


def takeout_visits(raw: bytes | str) -> list[Visit]:
    """Opened visits from a Takeout ``History.json`` (``Browser History``).

    Chrome keeps only about 90 days of visits on the Mac; Takeout has every
    visit Chrome Sync kept for the account, years back."""
    doc = json.loads(raw)
    rows = doc.get("Browser History") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        raise ValueError("not a Takeout Chrome history file (no 'Browser History')")
    found = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        url, us = str(r.get("url") or ""), r.get("time_usec")
        code = _TAKEOUT_TRANSITION.get(str(r.get("page_transition") or "LINK").upper())
        if code is None or not url.startswith(("http://", "https://")):
            continue
        if not isinstance(us, (int, float)) or us <= 0:
            continue
        at = dt.datetime.fromtimestamp(us / 1e6, tz=dt.UTC)
        raw_t = int((at - EPOCH).total_seconds() * 1e6)
        found.append((raw_t, code, url, str(r.get("title") or "")))
    found.sort()
    bulk = bulk_opened([(t, c) for t, c, _, _ in found])
    return [
        Visit(u, title, EPOCH + dt.timedelta(microseconds=t), t, i in bulk)
        for i, (t, _, u, title) in enumerate(found)
    ]


def read_takeout(path: Path) -> list[Visit]:
    """Visits from a Takeout ``.zip`` (any ``Chrome/History.json`` inside) or
    the extracted JSON file."""
    import zipfile

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            want = ("Chrome/History.json", "BrowserHistory.json")
            names = [n for n in z.namelist() if n.endswith(want)]
            if not names:
                raise ValueError(f"{path.name}: no Chrome/History.json in the archive")
            out: list[Visit] = []
            for n in names:
                out += takeout_visits(z.read(n))
            return out
    return takeout_visits(path.read_bytes())


def import_takeout(
    paths: HubPaths, path: Path, log: Log = lambda m: None
) -> dict[str, int]:
    """Merge a Takeout export with today's rules; counts of new pages by kind.
    Never moves the browser cursors (the live sync stays as it was)."""
    from workgraph.agents.study.learnsites import sites_catalog

    cfg = config(paths)
    if not cfg["enabled"]:
        raise ValueError("history is off; turn it on: study history on --profile EMAIL")
    vs = read_takeout(path)
    deny = {str(d).lower().removeprefix("www.") for d in cfg["deny"]}
    data = load(paths)
    before = set(data["pages"])
    asks_before = len(data["searches"])
    add_visits(data, vs, learning_hosts(paths), sites_catalog.fields(), deny)
    out: dict[str, int] = {}
    for u, r in data["pages"].items():
        if u not in before:
            out[r["kind"]] = out.get(r["kind"], 0) + 1
    if len(data["searches"]) > asks_before:
        out["questions"] = len(data["searches"]) - asks_before
    save(paths, data)
    first = min((v.at.date() for v in vs), default=None)
    log(f"takeout: {len(vs)} visits from {first or '-'}; new {json.dumps(out)}")
    return out
