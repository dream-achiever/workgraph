# SPDX-License-Identifier: Apache-2.0
"""Index a website signed in as you, without ever handling a password
(ADR-0077 §39).

- **Are you signed in?** ``signed_in`` looks only at the *names* of the
  site's cookies in your Chromium browsers (a session, auth or token cookie);
  no value is decrypted for this. ``storage_signed_in`` also sees a site
  that keeps you signed in in the browser's storage (a Firebase Auth user in
  its IndexedDB) and sets its server cookie only while Chrome is open
  (bytebytego.com): ``todo`` counts either.
- **Which sites to sign in to?** ``todo`` ranks indexed sites where signing
  in unlocks more: pages that showed a sign-in or premium wall, course sites,
  and the sites you bookmarked most, not yet signed in.
- **Sign in**: ``open_site`` opens the site in your browser
  (``site_browser``); you sign in there yourself (for example "Sign in with
  Google" with your own account). The next index run sends that browser
  session to that site only (``sites.signed_fetch``).
- **Right account?** ``account_check`` reads the signed-in home page and
  compares it, on this Mac, with ``site_account`` from your study config:
  ``match``, ``other`` (a different email shows) or ``unknown``. The account
  is never sent to any site and never written into the index.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.core import cookies
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
Runner = Callable[[list[str]], int]
_SESSION = re.compile(  # a cookie that exists only while you are signed in
    r"sess|auth|token|login|logged|jwt|^sid$|_sid$|^uid$|user_?id|_identity",
    re.I,
)
# a firewall's bot-check token (aws-waf-token) is set signed out too
_NOT_SESSION = re.compile(r"csrf|xsrf|^_ga|^_gid|consent|cookie_?banner|waf", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_NOT_PERSONAL = re.compile(
    r"^(?:support|help|info|contact|hello|team|privacy|legal|admin|noreply|"
    r"no-reply|feedback|careers|jobs|press|sales|abuse|security)@",
    re.I,
)
# looks like an address but names a file or a key, never a person: retina
# images (`logo@2x.jpeg`, ably.com, tech.groww.in) and an error tracker's
# key (`<32 hex>@o438864.ingest.sentry.io`, learnsql.com); each made a
# signed-out page read "signed in with another account" (2026-12-25)
_NOT_ADDRESS = re.compile(
    r"@\d+(?:\.\d+)?x\.|\.(?:png|jpe?g|gif|svg|webp|avif|ico|bmp|css|js|woff2?)$"
    r"|^[0-9a-f]{16,}@",
    re.I,
)


def scope(home: Path) -> str:
    """The one browser profile website indexing may read (a ``cookies.stores``
    profile name): the one you chose with ``study site profile NAME``; "" (every
    profile) when you chose none. A profile that is gone gives no session at
    all, never somebody else's: work and personal profiles stay out of it."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import autosignin as auto

    paths = HubPaths(home)
    cfg = cfgmod.load(paths)
    if not cfg.site_profile:
        return ""
    if folder := auto.study_profile(paths, cfg.site_profile):
        return f"{cookies.STUDY}:{folder}"
    browser = auto.APP_DIR.get(cfg.site_browser, "Chrome")
    folder = auto.profile_for(home, cfg.site_browser, cfg.site_profile)
    return f"{browser}:{folder or cfg.site_profile}"


def cookie_names(home: Path, host: str, profile: str = "") -> list[str]:
    """Names of the site's live cookies in ``profile``, else in the profile
    indexing may read (``scope``; every Chromium profile when none is set). A
    cookie set for ``www.<host>`` only counts too: teamblind.com keeps its
    session there, so the bare host never saw your sign-in (2026-12-16)."""
    now_us = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US
    names: set[str] = set()
    bare = host.removeprefix("www.")
    for _, db in cookies.stores(home, profile or scope(home)):
        for h in dict.fromkeys((host, bare, f"www.{bare}")):
            try:
                _, found = cookies.rows(db, h, now_us)
            except (sqlite3.Error, OSError):  # a) a locked or missing cookie store
                continue
            except Exception:  # c) anything else: skip this store, recorded
                report.exception("study-sites", "read browser cookie names")
                continue
            names.update(name for name, *_ in found)
    return sorted(names)


def has_session(names: list[str]) -> bool:
    """One of these cookie names exists only while you are signed in."""
    return any(_SESSION.search(n) and not _NOT_SESSION.search(n) for n in names)


def signed_in(home: Path, host: str, profile: str = "") -> bool:
    return has_session(cookie_names(home, host, profile))


_FIREBASE_USER = "firebase:authUser:".encode("utf-16-be")  # IndexedDB key text


def idb_dirs(home: Path, host: str) -> list[Path]:
    """The site's IndexedDB folders in every Chromium profile and in
    workgraph's study profile (``<study>/siteindex/browser``); only the one
    of ``scope`` when you chose a profile."""
    from workgraph.agents.study.core import signin as browsers

    study = store.root(HubPaths(home)) / "browser"
    only, _, folder_ = scope(home).partition(":")
    if only:
        root = study if only == cookies.STUDY else home / browsers.BROWSERS[only]
        profiles = [root / folder_]
    else:
        profiles = [
            root / folder
            for rel in browsers.BROWSERS.values()
            if (root := home / rel).is_dir()
            for folder in browsers._profiles(root)
        ]
        profiles.append(study / "Default")
    bare = host.removeprefix("www.")
    return [
        d
        for prof in profiles
        for h in dict.fromkeys((host, bare, f"www.{bare}"))
        if (d := prof / "IndexedDB" / f"https_{h}_0.indexeddb.leveldb").is_dir()
    ]


def storage_signed_in(home: Path, host: str) -> bool:
    """Signed in where the site keeps the session in the browser, not in a
    lasting cookie: a Firebase Auth user in its IndexedDB. Signing out deletes
    that record, so the newest write per key decides. Names only, no value
    is read."""
    from workgraph.agents.study.core import leveldb

    for d in idb_dirs(home, host):
        newest: dict[bytes, tuple[int, bool]] = {}
        for key, value, seq in leveldb.ops(d):
            if _FIREBASE_USER in key and seq >= newest.get(key, (-1, False))[0]:
                newest[key] = (seq, bool(value))
        if any(put for _, put in newest.values()):
            return True
    return False


def _site_email(email: str, host: str) -> bool:
    """An address of the site itself (its owner's contact), not an account."""
    site = host.lower().removeprefix("www.")
    domain = email.rsplit("@", 1)[-1].lower()
    return bool(site) and (
        domain == site or domain.endswith("." + site) or site.endswith("." + domain)
    )


def account_check(raw: str, account: str, host: str = "") -> str:
    """``match`` / ``other`` / ``unknown``: does the signed-in page show your
    account? Compared here only. With ``host``, the site's own addresses
    (devopsledger.com shows its owner's email on every page, signed in or
    not) never count as another account."""
    if not account or not raw:
        return "unknown"
    low = raw.lower()
    acc = account.lower().strip()
    if acc in low:
        return "match"
    shown = {e.lower() for e in _EMAIL.findall(raw[:2_000_000])}
    shown = {
        e
        for e in shown
        if not _NOT_PERSONAL.match(e)
        and not _NOT_ADDRESS.search(e)
        and not _site_email(e, host)
    }
    if shown and acc not in shown:
        return "other"
    return "unknown"


def check(
    paths: HubPaths,
    site: dict[str, Any],
    account: str,
    get: Fetch,
    log: Log = lambda m: None,
    public: Fetch | None = None,
) -> str:
    """Account check of one signed-in site, remembered in its index.
    ``public`` (the same page without your session): an address shown there too
    is the page's own text (``john@company.com`` in a product demo), not
    another account. devpath.com, fenzo.ai and ionos.com were signed in again
    through Google every day for it (2027-01-02)."""
    try:
        raw = get(site["url"]).decode("utf-8", errors="replace")
    except Exception as exc:
        report.exception("study-sites", "check", exc, expected=report.READ_ERRORS)
        log(f"site {site['host']}: account check failed ({type(exc).__name__})")
        return "unknown"
    got = account_check(raw, account, site["host"])
    if got == "other" and public is not None:
        try:
            plain = public(site["url"]).decode("utf-8", errors="replace").lower()
        except Exception as exc:
            report.exception("study-sites", "check", exc, expected=report.READ_ERRORS)
            return "unknown"  # nothing to compare with: judged next time
        own = _EMAIL.sub(lambda m: "" if m[0].lower() in plain else m[0], raw)
        got = account_check(own, account, site["host"])
    with store.connect(paths, site["host"]) as con:
        store.set_meta(con, "account", got)
    return got


def recheck_other(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    account: str,
    home: Path,
    fetch_for: Callable[[dict[str, Any]], Fetch],
    is_signed: Callable[[Path, str], bool] | None = None,
    log: Log = lambda m: None,
    public: Fetch | None = None,
) -> dict[str, str]:
    """Check again each signed-in site whose saved account check says
    ``other``: you may have signed in again with your own account since, and
    the saved answer would list it as "signed in with another account"
    forever. Returns host -> the answer saved now (still ``other`` when the
    page could not be fetched: nothing is saved then)."""
    is_signed = is_signed or (lambda h, host: signed_in(h, host))
    known = set(store.hosts(paths))
    out: dict[str, str] = {}
    if not account:
        return out
    for s in sites:
        host = s["host"]
        if store.folder(paths, host).name not in known:
            continue
        with store.connect(paths, host) as con:
            if store.get_meta(con, "account") != "other":
                continue
        if is_signed(home, host):
            check(paths, s, account, fetch_for(s), log, public)
            with store.connect(paths, host) as con:
                out[host] = str(store.get_meta(con, "account") or "")
    return out


def todo(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    home: Path,
    limit: int = 30,
    is_signed: Callable[[Path, str], bool] | None = None,
    *,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> list[dict[str, Any]]:
    """Sites where signing in unlocks the most, best first. Sites you chose
    to skip or to read from public pages only are left out. With
    ``deadline`` (a ``clock`` time) the scan stops there and ranks the sites
    it reached: each site reads every browser's cookie store, and a scheduled
    run scanning 2658 sites ran past the 900 s limit (2026-12-25)."""
    is_signed = is_signed or (
        lambda h, host: signed_in(h, host) or storage_signed_in(h, host)
    )
    known = set(store.hosts(paths))
    picked = choices(paths)
    out = []
    for s in sites:
        if deadline is not None and clock() >= deadline:
            break
        host = s["host"]
        if picked.get(host) in ("skip", "public"):
            continue
        walls = courses = 0
        account = None
        seen: dict[str, Any] = {}
        signed: bool | None = None
        if store.folder(paths, host).name in known:
            with store.connect(paths, host) as con:
                walls = con.execute(
                    "SELECT COUNT(*) FROM pages WHERE status IN ('signin','premium')"
                ).fetchone()[0]
                courses = con.execute(
                    "SELECT COUNT(*) FROM pages WHERE status='ok' AND kind IN "
                    "('course','lesson','problem-list','problem')"
                ).fetchone()[0]
                account = store.get_meta(con, "account")
                seen = store.get_meta(con, "signin") or {}
            # the site offers no sign-in at all and showed fewer walls than
            # the gate's bar: auto sign-in hunted a missing login button there
            # every run (huyenchip.com, ocw.mit.edu, 2026-12-15), and a talk
            # page sending you to another company's login (eugeneyan.com,
            # 2026-12-16) is no page signing in here unlocks
            if seen.get("login") is False and walls < WALL_MIN:
                if account != "other":
                    continue
                signed = is_signed(home, host)
                if not signed:
                    continue
        if signed is None:
            signed = is_signed(home, host)
        # "another account" holds only while a session is there: the saved
        # check outlives it, and ably.com, tech.groww.in and blog.hotstar.com
        # (no wall, session gone) were auto-signed and opened every run
        # (2026-12-25)
        other = account == "other" and signed
        if account == "other" and not other:
            account = ""
        value = 3 * walls + min(courses, 30) + int(s.get("bookmarks") or 0)
        if signed and not other:
            continue
        out.append(
            {
                "host": host,
                "url": s["url"],
                "signed": signed,
                "walls": walls,
                "courses": courses,
                "bookmarks": s.get("bookmarks", 0),
                "account": account or "",
                "login": seen.get("login"),  # False: the site offers no sign-in
                "value": value,
                "why": (
                    "signed in with another account"
                    if other
                    else (
                        f"{walls} pages behind sign-in"
                        if walls
                        else "course or problem site" if courses else "many bookmarks"
                    )
                ),
            }
        )
    out.sort(key=lambda r: (-r["value"], r["host"]))
    return out[:limit]


def _run(argv: list[str]) -> int:
    try:
        return subprocess.run(argv, check=False, timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def open_site(
    url: str, browser: str, run: Runner | None = None, profile: str = ""
) -> bool:
    """Open ``url`` in your browser for you to sign in (macOS ``open``); with
    ``profile``, a new window of that profile (the one signed in to Google)."""
    if not url.startswith("https://"):
        return False
    if browser and profile:
        argv = [
            "/usr/bin/open",
            "-na",
            browser,
            "--args",
            f"--profile-directory={profile}",
            url,
        ]
    elif browser:
        argv = ["/usr/bin/open", "-a", browser, url]
    else:
        argv = ["/usr/bin/open", url]
    return (run or _run)(argv) == 0


# ------------------------------------------------- signed in first (gate)
_LOGIN_LINK = re.compile(
    r"<a\b[^>]*href=[\"'][^\"']*(?:/login|/log-in|/signin|/sign-in|/sign_in|"
    r"/auth(?:/|\?|[\"'])|/accounts/login|/users/sign_in)[^\"']*[\"'][^>]*>|"
    r">\s*(?:log ?in|sign ?in)\s*<",
    re.I,
)
_LOGGED_IN = re.compile(
    r"(?:/logout|/log-out|/signout|/sign-out|/sign_out)|"
    r">\s*(?:log ?out|sign ?out|my (?:account|profile|courses|dashboard))\s*<",
    re.I,
)
STATES = ("signed", "needs", "public", "skip")
CHOICES = ("public", "skip", "signin")
# Public first: a site that only *offers* sign-in is indexed from its public
# pages; it waits for (re-)sign-in only when that crawl met pages behind it.
PROBE_PAGES = 10  # public pages tried before judging
WALL_MIN = 3  # at least this many pages behind sign-in ...
WALL_SHARE = 0.2  # ... and this share of the pages tried


def public_verdict(con: Any) -> dict[str, Any]:
    """Does indexing without sign-in give the full site? From the pages the
    public crawl already tried: ``enough`` True (public is as good), False
    (sign-in unlocks real content) or None (not enough pages tried yet)."""
    row = con.execute(
        "SELECT SUM(status='ok'), SUM(status IN ('signin','premium')) FROM pages"
    ).fetchone()
    ok, walls = int(row[0] or 0), int(row[1] or 0)
    tried = ok + walls
    if walls >= WALL_MIN and walls >= WALL_SHARE * max(tried, 1):
        enough: bool | None = False
    elif tried >= PROBE_PAGES:
        enough = True
    else:
        enough = None  # probe: index public pages first, then judge
    return {"ok": ok, "walls": walls, "enough": enough}


def offers_login(raw: str) -> bool:
    """The page links to a sign-in (a site you can have an account on)."""
    return bool(_LOGIN_LINK.search(raw[:2_000_000]))


def logged_in(raw: str, account: str = "") -> bool | None:
    """Does this page, fetched with your session, show you signed in?
    True / False (it offers sign-in and shows no sign-out) / None (cannot tell)."""
    if account_check(raw, account) == "match":
        return True
    if _LOGGED_IN.search(raw[:2_000_000]):
        return True
    if offers_login(raw):
        return False
    return None


OPENED_DAYS = 14  # a site opened for your sign-in opens after new ones this long


def opened_path(paths: HubPaths) -> Path:
    return store.root(paths) / "signin_opened.json"


def opened(paths: HubPaths) -> dict[str, str]:
    """host -> the day (ISO) ``study site signin --open`` last opened it."""
    from workgraph.agents.study.config import read_obj

    return {str(k): str(v) for k, v in read_obj(opened_path(paths)).items()}


def mark_opened(paths: HubPaths, hosts: list[str], today: str) -> None:
    from workgraph.agents.study.config import write_json

    if hosts:
        write_json(opened_path(paths), {**opened(paths), **dict.fromkeys(hosts, today)})


def opened_recently(
    paths: HubPaths, today: str, days: int = OPENED_DAYS
) -> dict[str, str]:
    """Hosts opened for sign-in in the last ``days`` days (host -> day): you
    ``--open`` opens them after the sites not opened lately (still on the
    list means still not signed in)."""
    import datetime as dt

    now = dt.date.fromisoformat(today)
    out = {}
    for host, day in opened(paths).items():
        with contextlib.suppress(ValueError):
            if 0 <= (now - dt.date.fromisoformat(day)).days < days:
                out[host] = day
    return out


def worth_opening(row: dict[str, Any], waiting: set[str] | list[str]) -> bool:
    """Open this ``todo`` row for sign-in? Only with a reason seen in the
    index: it waits for you, pages showed a sign-in wall, or another account
    is signed in. A course site with no wall needs no sign-in (its cookies just
    hold no session), so opening it again and again unlocked nothing."""
    return (
        row["host"] in waiting
        or int(row.get("walls") or 0) > 0
        # another account on a site with no sign-in of its own and no wall:
        # nothing to sign in to (engineering.klarna.com, blog.hotstar.com:
        # auto sign-in said no-google every run, 2026-12-25)
        or (row.get("account") == "other" and row.get("login") is not False)
    )


def choices_path(paths: HubPaths) -> Path:
    return store.root(paths) / "choices.json"


def choices(paths: HubPaths) -> dict[str, str]:
    import json

    try:
        data = json.loads(choices_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def hosts_in(path: Path) -> list[str]:
    """Hosts listed in a file: the first word of each line; blank lines,
    ``#`` comments and ``## headings`` are ignored."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        word = line.split("#", 1)[0].strip().split(" ", 1)[0]
        if word and "." in word:
            out.append(word.lower().removeprefix("www."))
    return list(dict.fromkeys(out))


def choose_many(paths: HubPaths, hosts: list[str], choice: str) -> dict[str, int]:
    """``choose`` for many hosts with one write. ``skip`` also drops the
    pages already indexed from them; returns host -> pages dropped."""
    import json

    if choice and choice not in CHOICES:
        raise ValueError(f"choice is one of {', '.join(CHOICES)}")
    data = choices(paths)
    for h in hosts:
        if choice:
            data[h] = choice
        else:
            data.pop(h, None)
    p = choices_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))
    return _drop_if_skipped(paths, hosts, choice)


def _drop_if_skipped(paths: HubPaths, hosts: list[str], choice: str) -> dict[str, int]:
    if choice != "skip":
        return {}
    from workgraph.agents.study.siteindex import discard as siteindex_discard

    return siteindex_discard.discard(paths, hosts)


def choose(paths: HubPaths, host: str, choice: str) -> dict[str, int]:
    """``public``: index without signing in; ``skip``: never index (and drop
    the pages already indexed); ``signin``: always wait for your sign-in;
    ``""``: undo (public first). Returns host -> pages dropped."""
    import json

    if choice and choice not in CHOICES:
        raise ValueError(f"choice is one of {', '.join(CHOICES)}")
    data = choices(paths)
    if choice:
        data[host] = choice
    else:
        data.pop(host, None)
    p = choices_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))
    return _drop_if_skipped(paths, [host], choice)


def gate(
    paths: HubPaths,
    site: dict[str, Any],
    signed_cookie: bool,
    public_get: Fetch,
    signed_get: Fetch,
    account: str = "",
    today: str = "",
    recheck_days: int = 30,
) -> str:
    """The site's sign-in state before indexing: ``signed`` (index with your
    session), ``public`` (no sign-in needed: no sign-in on the site, its public
    pages give the full site, or you chose public), ``needs`` (sign-in unlocks
    pages the public crawl could not read, or you chose ``signin``: wait),
    ``skip``. Public first: a site never waits only because it has a login."""
    import datetime as dt

    host = site["host"]
    picked = choices(paths).get(host, "")
    if picked == "skip":
        return "skip"
    with store.connect(paths, host) as con:
        old = store.get_meta(con, "signin") or {}
        verdict = public_verdict(con)
    old = old | {"public": verdict}

    def unsigned() -> str:  # no (valid) session: is public enough?
        if picked == "public":
            return "public"
        if picked == "signin":
            return "needs"
        return "needs" if verdict["enough"] is False else "public"

    if signed_cookie:
        try:
            raw = signed_get(site["url"]).decode("utf-8", errors="replace")
            ok = logged_in(raw, account)
        except Exception:
            report.exception("study-sites", "gate", expected=report.READ_ERRORS)
            ok = None
        if ok is None:  # the home page cannot tell: ask a page behind the wall
            ok = _wall_answer(paths, host, signed_get)
        if ok is False and _recent(old.get("auto", ""), today, recheck_days):
            ok = True  # auto sign-in saw you signed in; this home page is cached
        # session expired: re-sign-in only when public pages are not enough
        state = unsigned() if ok is False else "signed"
        if ok is False:  # the sign-in queue names it (siteindex_signin_queue)
            old = old | {"expired": old.get("expired") or today}
        else:
            old = {k: v for k, v in old.items() if k != "expired"}
    elif picked in ("public", "signin"):
        state = unsigned()
    else:
        fresh = False
        if old.get("checked") and today and "login" in old:
            with contextlib.suppress(ValueError):
                age = dt.date.fromisoformat(today) - dt.date.fromisoformat(
                    old["checked"]
                )
                fresh = age.days < recheck_days
        has_login = bool(old.get("login")) if fresh else None
        if has_login is None:
            try:
                raw = public_get(site["url"]).decode("utf-8", errors="replace")
                has_login = offers_login(raw)
            except Exception:
                report.exception("study-sites", "gate", expected=report.READ_ERRORS)
                has_login = False
        state = unsigned() if has_login else "public"
        old = old | {"login": has_login, "checked": today}
    with store.connect(paths, host) as con:
        store.set_meta(
            con,
            "signin",
            old
            | {
                "state": state,
                "signed": state == "signed",
                "day": today,
            },
        )
    return state


def _wall_answer(paths: HubPaths, host: str, signed_get: Fetch) -> bool | None:
    """False when a page the public crawl met behind a sign-in wall still
    answers 401/403 with your session: a session-named cookie that exists
    signed out (bytebytego ``__Host-bbg_session``, 2026-12-19) marked the site
    signed and dropped it from the sign-in queue. None otherwise (unchanged)."""
    import urllib.error

    with store.connect(paths, host) as con:
        row = con.execute(
            "SELECT url FROM pages WHERE status='signin' AND url LIKE 'https://%' "
            "ORDER BY fetched DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    try:
        signed_get(str(row[0]))
    except urllib.error.HTTPError as exc:
        exc.close()
        return False if exc.code in (401, 403) else None
    except report.FETCH_ERRORS:  # a) offline or refused: no answer
        return None
    except Exception:  # c) anything else: no answer, recorded
        report.exception("study-sites", "probe a signed-in page")
        return None
    return None


def _recent(day: str, today: str, days: int) -> bool:
    import datetime as dt

    try:
        age = dt.date.fromisoformat(today) - dt.date.fromisoformat(day)
    except ValueError:
        return False
    return 0 <= age.days < days


def waiting(paths: HubPaths) -> list[str]:
    """Hosts that wait for your sign-in."""
    out = []
    for h in store.hosts(paths):
        with store.connect(paths, h, create=False) as con:
            if (store.get_meta(con, "signin") or {}).get("state") == "needs":
                out.append(h)
    return out
