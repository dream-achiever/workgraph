# SPDX-License-Identifier: Apache-2.0
"""Is each bookmarked website still there (ADR-0077 §39)?

Bookmarks age: domains lapse, get parked, or the site moves to a new name.
``check`` visits every candidate's home page (https, www, then http; failures
get a second, slower round) and records one state per host in
``siteindex/alive.json``: ``ok``, ``moved`` (new host saved), ``dead`` or
``parked``. ``siteindex_crawl.candidates`` then leaves dead and parked sites
out and indexes moved ones under their new host. A reachable site that
refuses robots (403/429) or shows a login is alive, never removed.

Also left out (2026-12-12): ``insecure`` (the certificate fails: expired,
wrong host or an incomplete chain, so no page can be read safely),
``notfound`` (the home page answers 404/410 and none of your bookmarked
pages there answers either) and ``malicious`` (on a public malware or
phishing list, ``siteindex_blocklist``).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub.feeds import _OPENER, public_url
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

Log = Callable[[str], None]
STATES = (
    "ok", "moved", "dead", "parked", "repurposed", "insecure", "notfound",
    "malicious", "kept",
)  # fmt: skip
# left out: unreachable, a domain sale or spam page, a new owner whose site
# has nothing of what you bookmarked, a broken certificate, a site whose
# pages are all 404, or a known malware/phishing host
GONE = ("dead", "parked", "repurposed", "insecure", "notfound", "malicious")
# failures that can last a day (server, certificate renewal, this Mac's
# network): a site that worked is left out only when two checks in a row
# fail, so one bad day never throws its indexed pages away. Malware, parked
# and repurposed are about what the site is, so they count at once.
TRANSIENT = ("dead", "insecure", "notfound")
LIVE = ("ok", "moved")
# errors of this Mac's network, not of one site: no DNS, no route
NET_ERROR = re.compile(
    r"cannot resolve|network is unreachable|no route to host|"
    r"nodename nor servname|name resolution|name or service not known",
    re.I,
)
OUTAGE_SHARE = 0.3  # of sites that worked failing with NET_ERROR = outage
OUTAGE_MIN_LIVE = 5  # fewer working sites in a run: ask the internet probe
HEAL_PER_RUN = 300  # sites re-checked per hourly heal run
CANARIES = 12  # working sites added to a heal run as the network check
NOT_FOUND = {404, 410}
SEEDS_TRIED = 3  # bookmarked pages tried before a 404 home page means gone
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
READ_BYTES = 200_000
FIRST_TIMEOUT_S = 15.0
SECOND_TIMEOUT_S = 30.0
WORKERS = 24
ARCHIVE_WORKERS = 4
# Cloudflare: the site's own server is down or unknown behind it
ORIGIN_DOWN = {521, 522, 523, 525, 526, 530}
# a redirect here is a sign-in, consent or bot check, not a new site name
NOT_A_MOVE = re.compile(
    r"(^|\.)(accounts\.google\.com|login\.microsoftonline\.com|login\.live\.com|"
    r"okta\.com|auth0\.com|onelogin\.com|consent\.[a-z.]+|challenges\.cloudflare\.com|"
    r"captcha[a-z.]*|sso\.[a-z.]+|id\.[a-z.]+|auth\.[a-z.]+|login\.[a-z.]+|"
    r"signin\.[a-z.]+)$"
)
LOGIN_PATH = re.compile(r"/(log-?in|sign-?in|auth|sso|account/login|consent)\b", re.I)
PARKED = re.compile(
    r"(this domain (name )?(is|may be) for sale|buy this domain|domain is for sale|"
    r"the domain [\w.-]+ (is|may be) for sale|parked (free|domain)|"
    r"hugedomains\.com|sedoparking|parkingcrew|bodis\.com|dan\.com/buy|"
    r"afternic\.com|domain has expired|this domain has been registered|"
    r"is parked free, courtesy of|godaddy\.com/domainsearch|"
    # GoDaddy's parking page is one script hop: ``/lander`` then a sale page
    # (algorithmsandme.com read as "ok", its pages "short", 2026-12-25)
    r"""location\.href\s*=\s*["']/lander["'])""",
    re.I,
)
# a lapsed domain bought by a domain dealer: a "move" there is a sale page
SALE_HOSTS = re.compile(
    r"(^|\.)(hugedomains|dan|sedo|afternic|undeveloped|domainmarket|brandbucket|"
    r"buydomains|squadhelp|atom|epik|spaceship|godaddy|namecheap|sav|efty)\.com$"
)
# a lapsed domain taken over by gambling or spam (two different words needed)
SPAM = re.compile(
    r"\b(slot gacor|situs (?:judi|slot|togel)|togel|judi (?:online|bola)|casino online|"
    r"sportsbook|bandar|link alternatif|nh[aà] c[aá]i|c[aá] c[uư]ợc|xoilac|"
    r"maxwin|pragmatic play|bet88|betting tips|online casino)\b",
    re.I,
)
_META_REFRESH = re.compile(
    r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]*content=["']?\s*\d+\s*;\s*url=([^"'>\s]+)""",
    re.I,
)
_JS_MOVE = re.compile(
    r"""(?:window\.|document\.)?location(?:\.href)?\s*=\s*["'](https?://[^"']+)["']""",
    re.I,
)
# second-level labels under a country code (bbc.co.uk -> bbc)
_SLD = {"co", "com", "org", "net", "ac", "edu", "gov", "gen", "ind", "nic", "or", "ne"}


@dataclass
class Probe:
    state: str  # ok | moved | dead | parked
    final: str = ""  # the host it ended on (moved: the new host)
    detail: str = ""
    code: int = 0


def bare(host: str) -> str:
    return host.lower().split(":", 1)[0].removeprefix("www.")


def base(host: str) -> str:
    """Registrable part: ``a.b.example.co.uk`` -> ``example.co.uk``."""
    parts = bare(host).split(".")
    if len(parts) >= 3 and parts[-2] in _SLD and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _name(host: str) -> str:
    return base(host).split(".", 1)[0]


def is_move(old: str, new: str, path: str = "/") -> bool:
    """Did ``old`` move to ``new``? Not for www/case changes, sign-in or
    consent pages, or a country version of the same brand (.com -> .in)."""
    o, n = bare(old), bare(new)
    if not n or o == n or NOT_A_MOVE.search(n) or LOGIN_PATH.search(path or "/"):
        return False
    if n.endswith("." + o):  # en.example.org for example.org: same site
        return False
    return not (_name(o) == _name(n) and base(o) != base(n))


Opener = Callable[[str, float], tuple[int, str, bytes]]


def http_open(url: str, timeout: float) -> tuple[int, str, bytes]:
    """(status, final URL, first bytes). HTTP errors are answers, not
    failures; network failures raise OSError."""
    public_url(url)
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.8"}
    )
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return int(resp.status), str(resp.url), resp.read(READ_BYTES)
    except urllib.error.HTTPError as exc:
        body = b""
        with contextlib.suppress(OSError, http.client.HTTPException):
            body = exc.read(READ_BYTES)
        return int(exc.code), str(getattr(exc, "url", "") or url), body
    except (TimeoutError, http.client.HTTPException, ssl.SSLError) as exc:
        raise OSError(f"{type(exc).__name__}: {exc}") from exc


def _variants(url: str) -> list[str]:
    p = urllib.parse.urlsplit(url)
    host = bare(p.netloc)
    out = [f"https://{host}/"]
    if host.count(".") == 1 or p.netloc.lower().startswith("www."):
        out.append(f"https://www.{host}/")
    out.append(f"http://{host}/")
    return list(dict.fromkeys(out))


def _soft_move(raw: str, host: str) -> str:
    """A tiny page whose only job is to send you elsewhere (meta refresh or
    a JavaScript ``location =``): the host it sends you to."""
    if len(raw) > 6000:
        return ""
    for rx in (_META_REFRESH, _JS_MOVE):
        m = rx.search(raw)
        if m:
            try:
                to = urllib.parse.urlsplit(
                    urllib.parse.urljoin(f"https://{host}/", m[1])
                )
            except ValueError:  # an address urllib refuses: no move
                continue
            if to.hostname and is_move(host, to.hostname, to.path):
                return bare(to.hostname)
    return ""


def spam(raw: str) -> bool:
    return len({m.lower() for m in SPAM.findall(raw)}) >= 2


def _words(host: str) -> list[str]:
    """Name words of a host (``tylermcginnis.com`` -> ``tylermcginnis``)."""
    labels = bare(host).split(".")[:-1]
    skip = {"www", "blog", "docs", "learn", "app", "www2", "com", "co", "org", "m"}
    return [
        w
        for w in re.split(r"[^a-z0-9]+", ".".join(labels))
        if len(w) >= 4 and w not in skip
    ]


def _content_moved(
    host: str, new: str, seeds: list[str], timeout: float, open_: Opener
) -> bool | None:
    """Did what you bookmarked move with the site? A bookmarked page that
    lands on a real page (not the home page, not an error) of ``new`` says
    yes; all landing on the home page or an error says no; None: no answer."""
    tried = False
    for s in seeds[:3]:
        try:
            code, final, _ = open_(s, timeout)
        except (OSError, ValueError):
            continue
        tried = True
        f = urllib.parse.urlsplit(final)
        if (
            code < 400
            and bare(f.hostname or "") != bare(host)
            and f.path not in ("", "/")
        ):
            return True
        if code < 400 and bare(f.hostname or "") == bare(host):
            return True  # the old site still serves your pages
    return False if tried else None


def _verdict_move(
    host: str, new: str, raw: str, seeds: list[str], timeout: float, open_: Opener
) -> str:
    """``moved``, ``parked`` (dealer or spam) or ``repurposed`` (new owner)."""
    if SALE_HOSTS.search(bare(new)) or spam(raw):
        return "parked"
    deep = _content_moved(host, new, seeds, timeout, open_)
    if deep is not None:
        return "moved" if deep else "repurposed"
    low = raw.lower()  # a home-page bookmark: the new site names the old one
    words = _words(host)
    if not words or any(w in low for w in words) or base(new) == base(host):
        return "moved"
    return "repurposed"


def probe(
    host: str,
    url: str,
    timeout: float,
    open_: Opener = http_open,
    seeds: list[str] | None = None,
) -> Probe:
    """One host: the first variant that answers decides; all failing = dead."""
    errors: list[str] = []
    for v in _variants(url):
        try:
            code, final, body = open_(v, timeout)
        except ValueError as exc:  # resolves to a private address, bad URL
            errors.append(str(exc)[:80])
            continue
        except OSError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):  # answers, cert broken
                why = "certificate problem (expired, wrong or incomplete): not safe"
                return Probe("insecure", bare(host), why)
            errors.append(f"{urllib.parse.urlsplit(v).netloc}: {str(exc)[:80]}")
            continue
        if code in ORIGIN_DOWN:
            errors.append(f"{v}: HTTP {code} (site's server down)")
            continue
        f = urllib.parse.urlsplit(final)
        raw = body.decode("utf-8", errors="replace")
        if f.hostname and is_move(host, f.hostname, f.path):
            new = bare(f.hostname)
            st = _verdict_move(host, new, raw, seeds or [], timeout, open_)
            why = {
                "moved": f"redirects to {final}",
                "parked": f"redirects to a domain sale or spam page ({new})",
                "repurposed": f"now {new}: your bookmarked pages are not there",
            }[st]
            return Probe(st, new if st == "moved" else "", why, code)
        if code < 400 and spam(raw):
            return Probe("parked", bare(f.hostname or host), "spam page", code)
        if code < 400 and PARKED.search(raw[:READ_BYTES]):
            return Probe(
                "parked", bare(f.hostname or host), "domain-for-sale page", code
            )
        soft = _soft_move(raw, f.hostname or host)
        if soft:
            if SALE_HOSTS.search(soft):
                return Probe("parked", "", f"sends you to a domain sale ({soft})", code)
            return Probe("moved", soft, "page sends you to it", code)
        if code in NOT_FOUND and not _a_seed_answers(seeds or [], timeout, open_):
            why = f"HTTP {code} on the home page and on your bookmarked pages"
            return Probe("notfound", bare(f.hostname or host), why, code)
        return Probe("ok", bare(f.hostname or host), f"HTTP {code}", code)
    return Probe("dead", "", "; ".join(errors)[:300])


def _a_seed_answers(seeds: list[str], timeout: float, open_: Opener) -> bool:
    """A bookmarked page still answers (a GitHub Pages user root is 404
    while the project pages under it work)."""
    for u in seeds[:SEEDS_TRIED]:
        with contextlib.suppress(ValueError, OSError):
            if open_(u, timeout)[0] < 400:
                return True
    return False


ARCHIVE = "https://web.archive.org"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None  # the caller reads Location itself


_NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def archive_location(url: str, timeout: float) -> str:
    """Where an archived 3xx capture pointed (its Location), not followed:
    following it can end on the old, dead host."""
    public_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with _NO_REDIRECT.open(req, timeout=timeout) as resp:
            return str(resp.headers.get("Location") or resp.url)
    except urllib.error.HTTPError as exc:
        return str(exc.headers.get("Location") or "")
    except (http.client.HTTPException, ssl.SSLError) as exc:
        raise OSError(str(exc)) from exc


_ARCHIVED = re.compile(r"/web/\d+(?:id_)?/(https?://.+)$")


def _twice(call: Callable[[], Any], wait: float = 3.0) -> Any:
    """The archive refuses connections when asked too fast: one more try."""
    import time

    try:
        return call()
    except OSError:
        time.sleep(wait)
        return call()


def archived_move(
    host: str,
    seeds: list[str],
    open_: Opener = http_open,
    timeout: float = 30.0,
    locate: Callable[[str, float], str] = archive_location,
) -> Probe | None:
    """A site gone from DNS often renamed itself first: the Internet Archive's
    last visit to its home page then shows the redirect. The new host counts
    only when it answers now and has your bookmarked pages (same paths)."""
    q = urllib.parse.quote(f"{host}/", safe="")
    try:
        cdx = (
            f"{ARCHIVE}/cdx/search/cdx?url={q}&output=json&fl=timestamp,statuscode"
            "&limit=-8"
        )
        code, _, body = _twice(lambda: open_(cdx, timeout))
        rows = json.loads(body or b"[]")[1:] if code == 200 else []
    except (OSError, ValueError):
        return None
    last = next((r for r in reversed(rows) if r[1] not in ("-", "")), None)
    if not last or not str(last[1]).startswith("3"):
        return None  # last seen serving pages (or an error): no new name
    try:
        snap = f"{ARCHIVE}/web/{last[0]}id_/https://{host}/"
        final = _twice(lambda: locate(snap, timeout))
    except (OSError, ValueError):
        return None
    m = _ARCHIVED.search(final)
    to = urllib.parse.urlsplit(m[1]) if m else None
    if not to or not to.hostname or not is_move(host, to.hostname, to.path):
        return None
    new = bare(to.hostname)
    try:
        code, _, raw = open_(f"https://{new}/", timeout)
    except (OSError, ValueError):
        return None
    if code >= 400:
        return None
    moved_seeds = [
        urllib.parse.urlunsplit(("https", new, s.path, s.query, ""))
        for s in (urllib.parse.urlsplit(u) for u in seeds)
        if s.path not in ("", "/")
    ]
    st = _verdict_move(
        host, new, raw.decode("utf-8", errors="replace"), moved_seeds, timeout, open_
    )
    why = {
        "moved": f"renamed to {new} (Internet Archive, {last[0][:8]})",
        "parked": f"last redirected to a domain sale or spam page ({new})",
        "repurposed": f"last redirected to {new}: your bookmarked pages are not there",
    }[st]
    return Probe(st, new if st == "moved" else "", why)


def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / "alive.json"


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(path_of(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def save(paths: HubPaths, data: dict[str, dict[str, Any]]) -> None:
    p = path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def days_since_check(paths: HubPaths, today: dt.date | None = None) -> int | None:
    """Days since the newest check in ``alive.json`` (None: never checked)."""
    days = []
    for v in load(paths).values():
        with contextlib.suppress(ValueError, TypeError):
            days.append(dt.date.fromisoformat(str(v.get("checked"))))
    if not days:
        return None
    return ((today or clock.today()) - max(days)).days


def keep(paths: HubPaths, host: str, on: bool = True) -> None:
    """``--keep HOST``: index it whatever the check says (or undo that)."""
    data = load(paths)
    if on:
        data[bare(host)] = {"state": "kept", "checked": clock.today().isoformat()}
    else:
        data.pop(bare(host), None)
    save(paths, data)


def move_to(paths: HubPaths, host: str, new: str = "") -> None:
    """``--move HOST NEW``: HOST moved to NEW, proven by hand (a redirect of
    its posts, their canonical link, the same slugs): recorded as ``moved``
    and pinned, so later checks keep it (like ``kept``) and the candidates
    read HOST's sites under NEW (``apply``). ``new`` "" (``--unmove``) takes
    the record away: the next check decides again."""
    data = load(paths)
    if new:
        data[bare(host)] = {
            "state": "moved",
            "final": bare(new),
            "pinned": True,
            "checked": clock.today().isoformat(),
            "why": "moved by hand (study site alive --move)",
        }
    else:
        data.pop(bare(host), None)
    save(paths, data)


def _internet_up() -> bool:
    from workgraph.agents.study.siteindex import outage as siteindex_outage

    return siteindex_outage.internet_up()


def outage_hosts(
    out: dict[str, Probe],
    data: dict[str, dict[str, Any]],
    online: Callable[[], bool] | None = None,
) -> set[str]:
    """Hosts not to judge because this Mac's network failed during the
    check: every network-error dead host when at least ``OUTAGE_SHARE`` of
    the sites that worked before failed that way, or when the internet
    probe (``online``) fails. Empty when the network was fine."""
    net = {
        h for h, p in out.items() if p.state == "dead" and NET_ERROR.search(p.detail)
    }
    if not net:
        return set()
    live = [h for h in out if (data.get(h) or {}).get("state") in LIVE]
    failed = [h for h in live if h in net]
    if len(live) >= OUTAGE_MIN_LIVE and len(failed) >= OUTAGE_SHARE * len(live):
        return net
    return set() if (online or _internet_up)() else net


def heal_sites(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    today: dt.date | None = None,
    limit: int = HEAL_PER_RUN,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(sites to re-check, working sites as the network check) for one heal
    run: first sites a network error left out (dead, ``NET_ERROR``), then
    working sites that wait on their second check (``failing_since``); most
    bookmarked first, each at most once a day (``rechecked``)."""
    data = load(paths)
    day = (today or clock.today()).isoformat()

    def rank(st: dict[str, Any]) -> int | None:
        if st.get("rechecked") == day or st.get("state") == "kept":
            return None
        if st.get("pinned"):  # a move you recorded: no check undoes it
            return None
        if st.get("state") == "dead" and NET_ERROR.search(str(st.get("detail") or "")):
            return 0
        return 1 if st.get("failing_since") else None

    due = []
    canaries = []
    for s in sites:
        st = data.get(s["host"]) or {}
        r = rank(st)
        if r is not None:
            due.append((r, -int(s.get("bookmarks") or 0), s["host"], s))
        elif st.get("state") == "ok" and not st.get("failing_since"):
            canaries.append((-int(s.get("bookmarks") or 0), s["host"], s))
    picked = [t[-1] for t in sorted(due, key=lambda t: t[:3])[: max(0, limit)]]
    if not picked:
        return [], []
    return picked, [t[-1] for t in sorted(canaries, key=lambda t: t[:2])[:CANARIES]]


def check(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    open_: Opener = http_open,
    workers: int = WORKERS,
    today: dt.date | None = None,
    log: Log = lambda m: None,
    dry_run: bool = False,
    bad: set[str] | None = None,
    online: Callable[[], bool] | None = None,
    mark: str = "",
    archive: bool = True,
) -> dict[str, Probe]:
    """Probe ``sites``; a failure is tried again, slower, after the rest.
    A host on the malware/phishing list ``bad`` is not visited at all.
    A working site that fails (``TRANSIENT``) keeps its state until a check
    on a later day fails too. Saves each state (unless ``dry_run``) and
    returns them by host, as saved. Hosts that failed because this Mac's
    network was down (``outage_hosts``; ``online`` = internet probe) keep
    their saved state. ``mark``: a key set to the day on each saved host
    (``rechecked`` for heal runs); ``archive``: ask the Internet Archive
    where dead sites went."""
    from workgraph.agents.study.siteindex import blocklist

    day = (today or clock.today()).isoformat()
    out: dict[str, Probe] = {}
    for s in sites:
        if entry := blocklist.listed(s["host"], bad or set()):
            why = f"on a public malware/phishing list ({entry})"
            out[s["host"]] = Probe("malicious", "", why)
    todo = [(s["host"], s["url"]) for s in sites if s["host"] not in out]
    seeds = {s["host"]: list(s.get("seeds") or []) for s in sites}

    def one(item: tuple[str, str], timeout: float) -> tuple[str, Probe]:
        return item[0], probe(item[0], item[1], timeout, open_, seeds[item[0]])

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for i, (h, p) in enumerate(pool.map(lambda t: one(t, FIRST_TIMEOUT_S), todo)):
            out[h] = p
            if (i + 1) % 100 == 0:
                log(f"checked {i + 1}/{len(todo)}")
        again = [t for t in todo if out[t[0]].state == "dead"]
        if again:
            log(f"second, slower try for {len(again)} that did not answer")
            for h, p in pool.map(lambda t: one(t, SECOND_TIMEOUT_S), again):
                out[h] = p
    data = load(paths)
    outage = outage_hosts(out, data, online)
    if outage:
        log(
            f"network outage: {len(outage)} sites failed with a network error; "
            "they keep their last state and are checked again next run"
        )
    gone = [h for h, p in out.items() if p.state == "dead" and h not in outage]
    if gone and archive:  # the archive asks for gentle use: a few at a time
        log(f"asking the Internet Archive where {len(gone)} gone sites went")
        with ThreadPoolExecutor(max_workers=ARCHIVE_WORKERS) as pool:
            locate = (
                archive_location
                if open_ is http_open
                else (lambda u, t: open_(u, t)[1])
            )
            found = pool.map(
                lambda h: (h, archived_move(h, seeds[h], open_, locate=locate)), gone
            )
            for h, moved in found:
                if moved is not None:
                    out[h] = moved
    for h, p in list(out.items()):
        old = data.get(h) or {}
        if old.get("state") == "kept" or old.get("pinned"):
            continue  # your choice wins over the check
        if h in outage:  # this Mac was offline, not the site: no verdict
            why = f"not judged: this Mac's network failed ({p.detail[:120]})"
            st = str(old.get("state") or "unjudged")
            out[h] = Probe(st, str(old.get("final") or ""), why, p.code)
            continue
        extra = {mark: day} if mark else {}
        since = str(old.get("failing_since") or day)
        if p.state in TRANSIENT and old.get("state") in LIVE and since == day:
            # first bad check of a working site: it stays until the next one
            data[h] = old | {
                "checked": day, "failing_since": day, "failing": p.state, **extra,
            }  # fmt: skip
            why = f"{p.detail}; failed once, left out if the next check fails too"
            out[h] = Probe(str(old["state"]), str(old.get("final") or ""), why, p.code)
            continue
        data[h] = asdict(p) | {"checked": day, **extra}
    if not dry_run:
        save(paths, data)
    return out


def apply(
    paths: HubPaths, sites: list[dict[str, Any]], pinned_only: bool = False
) -> list[dict[str, Any]]:
    """Candidates without dead/parked sites, moved ones under their new host
    (merged with that host when you bookmarked it too). Bookmarked page URLs
    stay as they are: they follow the redirect themselves. ``pinned_only``:
    only the moves you recorded (``move_to``), nothing dropped; for sites
    added after the first pass (a company's built-in blog URL)."""
    states = load(paths)
    if pinned_only:
        states = {
            h: v
            for h, v in states.items()
            if v.get("pinned") and v.get("state") == "moved"
        }
    if not states:
        return sites
    by: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for s in sites:
        st = states.get(s["host"]) or {}
        if st.get("state") in GONE:
            continue
        if st.get("state") == "moved" and st.get("final"):
            new = str(st["final"])
            s = s | {"host": new, "url": f"https://{new}/", "moved_from": s["host"]}
        h = s["host"]
        if h in by:
            m = by[h]
            m["bookmarks"] += s["bookmarks"]
            m["seeds"] = list(dict.fromkeys([*m["seeds"], *s["seeds"]]))
            m["home"] = m["home"] or s["home"]
            m["priority"] = max(m["priority"], s["priority"])
            m["score"] = m.get("score", 0) + s.get("score", 0)
            m["budget"] = max(m.get("budget", 0), s.get("budget", 0))
        else:
            by[h] = dict(s)
            order.append(h)
    out = [by[h] for h in order]
    out.sort(key=lambda s: (-s.get("score", 0), s["host"]))
    return out
