# SPDX-License-Identifier: Apache-2.0
"""Read JavaScript-built pages through workgraph's study Chrome (ADR-0077 §39.2).

Course platforms (Udemy, Coursera, Pluralsight, ...) send an empty HTML shell
and build the lesson in the browser, so a plain download indexes nothing. For
those pages the index opens the URL in a background tab of the study Chrome
(the same browser auto sign-in uses, so its sessions apply), waits until the
page's text stops growing, takes the finished HTML and, when the video player
has a captions track, appends the transcript. Only the fixed scripts below are
ever run in a page. Never AppleScript (skill ``no-applescript``).
"""

from __future__ import annotations

import contextlib
import html as _html
import json
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser.bookmarks_readers import ReadError
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.siteindex import autosignin as auto

Log = Callable[[str], None]
# what a page read raises in normal life: a site's block, short or gone page
# (``ReadError``) is the outside world, like the crawl's ``PAGE_ERRORS``
PAGE_ERRORS: tuple[type[Exception], ...] = (*report.READ_ERRORS, ReadError)

# Public course platforms known to build their pages in the browser. A host
# here (or a subdomain of it) is rendered first; any other site is rendered
# only when its downloaded page turns out to be an empty JavaScript shell.
RENDER_HOSTS = frozenset(
    {
        "udemy.com",
        "coursera.org",
        "pluralsight.com",
        "datacamp.com",
        "scrimba.com",
        "oreilly.com",
        "livebook.manning.com",
        "udacity.com",
        "learning.edx.org",
        "skillbuilder.aws",
        "frontendmasters.com",
    }
)
WAIT_S = 20.0  # longest wait for one page to finish building
POLL_S = 0.5
MIN_TEXT = 200  # characters of page text that count as "built"
CHROME_ERROR = "chrome-error:"  # location of Chrome's net-error page
CHROME_ERROR_META = "chrome_error_reread"  # day stored error pages were queued
START_S = 15.0  # longest wait for the study Chrome to start
SHELL_TEXT = 600  # a downloaded page with less text than this may be a shell
# A site whose downloads keep coming back as shells the browser then builds is
# rendered first from then on (no plain download before each render): counts
# per site in its index meta, written once per site by the run (``remember``).
LEARN_META = "render_learned"
LEARN_AFTER = 5  # shells built into a page of >= MIN_TEXT characters
_NOT_PAGE = re.compile(r"\.(?:xml|txt|json|rss|atom|gz|pdf|png|jpe?g|gif|svg)$", re.I)
_SHELL = re.compile(
    r"""id=["'](?:root|app|__next|__nuxt|ember\w*|main-app)["']|ng-version="""
    r"""|data-reactroot|enable javascript|javascript is (?:required|disabled)"""
    r"""|you need to enable javascript""",
    re.I,
)
_BOT_CHECK = re.compile(
    r"just a moment\.\.\.|verify you are human|checking your browser|"
    r"are you a robot|press (?:&amp;|&) hold|"
    # Cloudflare's block page (netflixtechblog.com, itnext.io, 2026-12-11)
    r"attention required! \| cloudflare|sorry, you have been blocked|"
    # Fastly's check (support.mozilla.org, 2027-01-02)
    r"<title>\s*client challenge\s*</title>",
    re.I,
)
# the title of a bot-check or block page read by a plain download
BLOCK_TITLE = re.compile(
    r"^\s*(?:attention required!?(?: \| cloudflare)?|just a moment\.\.\.|"
    r"access denied|are you a robot\??|verify you are human|"
    r"sorry, you have been blocked|client challenge)\s*$",
    re.I,
)

# The only scripts run in a page (fixed text, no input from the page).
READY_JS = (
    "JSON.stringify([document.readyState, location.href,"
    " document.body ? document.body.innerText.length : 0])"
)
HTML_JS = "document.documentElement.outerHTML"
TRANSCRIPT_JS = """(async () => {
  for (const t of document.querySelectorAll(
      'track[kind=captions], track[kind=subtitles]')) {
    if (!t.src) continue;
    const own = new URL(t.src, location.href).origin === location.origin;
    try {  // cookies go to the page's own origin only (captions CDNs: none)
      const r = await fetch(t.src, {credentials: own ? 'include' : 'omit'});
      if (r.ok) return (await r.text()).slice(0, 400000);
    } catch (e) {}
  }
  return '';
})()"""


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().split(":")[0].removeprefix("www.")


def refuse_block(url: str, title: str) -> None:
    """Raise ``ReadError("blocked")`` when a downloaded page is a bot-check
    or block page (its title says so): it must never be kept as content."""
    if BLOCK_TITLE.match(title or ""):
        raise ReadError("blocked", f"{url}: the site showed a block page")


def known(host: str, extra: list[str] | tuple[str, ...] = ()) -> bool:
    """Is ``host`` (or a parent domain) a platform rendered first?"""
    host = host.lower().removeprefix("www.")
    names = RENDER_HOSTS | {h.lower().removeprefix("www.") for h in extra}
    return any(host == h or host.endswith("." + h) for h in names)


def learned_from(meta: object) -> bool:
    """Do a site's ``LEARN_META`` counts make it a site rendered first?
    ``LEARN_AFTER`` shells built, and the browser never met a bot check
    there (rendering first would only add a blocked try per page)."""
    got = meta if isinstance(meta, dict) else {}
    if got.get("off"):  # `study site render --remove HOST`: never learned again
        return False
    try:
        return int(got.get("built", 0)) >= LEARN_AFTER and not int(
            got.get("blocked", 0)
        )
    except (TypeError, ValueError):
        return False


def learned(paths: HubPaths, host: str) -> bool:
    """Is ``host`` a site the runs learned to render first? False without an
    index or with an unreadable one."""
    import sqlite3

    from workgraph.agents.study.siteindex import store

    try:
        with store.connect(paths, host, create=False, timeout_s=5.0) as con:
            return learned_from(store.get_meta(con, LEARN_META))
    except (OSError, sqlite3.Error):
        return False


def forget(paths: HubPaths, host: str) -> bool:
    """Stop rendering ``host`` first because the runs learned it (the undo of
    a learned site); True when it had an index. Counting stops too."""
    import sqlite3

    from workgraph.agents.study.siteindex import store

    try:
        with store.connect(paths, host, create=False, timeout_s=5.0) as con:
            old = store.get_meta(con, LEARN_META)
            store.set_meta(
                con, LEARN_META, {**(old if isinstance(old, dict) else {}), "off": 1}
            )
    except (OSError, sqlite3.Error):
        return False
    return True


def remember(con: Any, counts: dict[str, int]) -> dict[str, int]:
    """Add one site's counts from this run (``Renderer.take``) to its index
    meta; the stored counts. Nothing is written when there are none."""
    from workgraph.agents.study.siteindex import store

    old = store.get_meta(con, LEARN_META)
    got = {k: int(v) for k, v in (old if isinstance(old, dict) else {}).items()}
    if not any(counts.values()):
        return got
    for k, v in counts.items():
        got[k] = got.get(k, 0) + int(v)
    store.set_meta(con, LEARN_META, got)
    return got


# Shells the crawl reads another way after the download (``crawl``:
# ``medium.instead_of_shell`` reads a Medium blog's feed, ``roadmapsh`` the
# roadmap's JSON): such a shell must reach the crawl, never be refused here.
# Medium custom domains (itnext.io, netflixtechblog.com) are known only by
# their page, which always loads Medium's own asset hosts.
_MEDIUM_PAGE = re.compile(rb"cdn-client\.medium\.com|miro\.medium\.com", re.I)
ROUTE_HOSTS = frozenset({"medium.com", "roadmap.sh"})


def own_route(url: str, raw: bytes | str) -> bool:
    """Does the crawl read ``url``'s shell another way (Medium feed,
    roadmap.sh JSON)? Then a bot check in the browser does not block it."""
    host = host_of(url)
    if any(host == h or host.endswith("." + h) for h in ROUTE_HOSTS):
        return True
    data = raw if isinstance(raw, bytes) else raw.encode("utf-8", "replace")
    return bool(_MEDIUM_PAGE.search(data[:400_000]))


def sites_text(raw: bytes | str) -> str:
    """The page text the index would keep from ``raw`` HTML."""
    from workgraph.agents.study.learnsites import sites

    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    return str(sites.page_text(text)[1])


def store_counts(con: Any, renderer: Any, host: str, log: Log) -> None:
    """Store this run's render counts for ``host`` in its index (learned
    render-first sites, ``remember``); say so once a site
    becomes one."""
    take = getattr(renderer, "take", None)
    if take is None:
        return
    from workgraph.agents.study.siteindex import store

    counts = take(host)
    if not counts:
        return
    was = learned_from(store.get_meta(con, LEARN_META))
    now = learned_from(remember(con, counts))
    if now and not was:
        log(
            f"site {host}: its pages are built by JavaScript; "
            "rendered first from now on"
        )


def needs_render(raw: bytes | str) -> bool:
    """Is a downloaded page an empty shell that JavaScript fills in?"""
    from workgraph.agents.study.learnsites import sites

    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    low = text[:400_000].lower()
    if "<html" not in low and "<body" not in low:
        return False  # not a web page (feed, JSON, plain text)
    body = sites.page_text(text)[1]
    if len(body) >= SHELL_TEXT:
        return False
    return bool(_SHELL.search(low)) or low.count("<script") >= 8


def transcript_text(vtt: str) -> str:
    """Plain text of a WebVTT/SRT captions file: no timings, cue numbers,
    tags or repeated lines."""
    out: list[str] = []
    for line in vtt.splitlines():
        s = line.strip()
        if (
            not s
            or s.upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION"))
            or "-->" in s
            or s.isdigit()
        ):
            continue
        s = re.sub(r"<[^>]+>", "", s).strip()
        if s and (not out or out[-1] != s):
            out.append(s)
    return " ".join(out)


def with_transcript(page: str, text: str) -> str:
    """``page`` with a Transcript section inside its main content."""
    if not text:
        return page
    block = (
        '<section class="wg-transcript"><h2>Transcript</h2>'
        f"<p>{_html.escape(text)}</p></section>"
    )
    low = page.lower()
    for tag in ("</main>", "</article>", "</body>"):
        i = low.rfind(tag)
        if i >= 0:
            return page[:i] + block + page[i:]
    return page + block


def _launch(paths: HubPaths, browser: str, folder: str) -> bool:
    """Start the study Chrome headless: no window, no Dock icon (§39.6;
    tests replace this: no real browser)."""
    from workgraph.agents.study.siteindex import headless as siteindex_headless

    return siteindex_headless.start(paths, browser, folder) is not None


class Renderer:
    """Renders pages in the study Chrome; starts it headless on first need."""

    # Class defaults keep subclasses that skip ``__init__`` working.
    # ``lock``: one thread at a time drives the browser (sites read at once
    # share it: ``siteindex_turns``); ``outside`` lets the run's lock go while
    # a thread waits on the browser (identity when sites run one by one).
    counts: dict[str, dict[str, int]]
    _learned: dict[str, bool]
    lock: Any = contextlib.nullcontext()
    yours: Callable[[], bool] | None = None
    outside: Callable[[Callable[..., Any]], Callable[..., Any]] = staticmethod(
        lambda f: f
    )

    def __init__(
        self,
        paths: HubPaths,
        browser: str = "Google Chrome",
        site_profile: str = "",
        extra: list[str] | tuple[str, ...] = (),
        log: Log = lambda m: None,
        drv: auto.Cdp | None = None,
        start: Callable[[], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        yours: Callable[[], bool] | None = None,
    ) -> None:
        self.paths = paths
        self.yours = yours  # is the browser a window you sign in with?
        self.browser = browser
        self.site_profile = site_profile
        self.extra = tuple(extra)
        self.log = log
        self.cdp = drv or auto.Cdp(auto.PORT)
        self.start = start
        self.sleep = sleep
        self.clock = clock
        self._ready: bool | None = None
        self.rendered = 0
        # per host this run: shells the browser built / met a bot check on
        self.counts: dict[str, dict[str, int]] = {}
        self._learned: dict[str, bool] = {}
        self.lock = threading.RLock()

    def first(self, host: str) -> bool:
        """Is ``host`` rendered first: a known platform, one you added, or a
        site the runs learned builds its pages in the browser?"""
        if known(host, self.extra):
            return True
        seen = self.__dict__.setdefault("_learned", {})
        if host not in seen:
            paths = getattr(self, "paths", None)
            seen[host] = paths is not None and learned(paths, host)
        return bool(seen[host])

    def take(self, host: str) -> dict[str, int]:
        """This run's counts for ``host`` (``remember`` stores them), reset."""
        got: dict[str, int] = self.__dict__.setdefault("counts", {}).pop(host, {})
        return got

    def _count(self, host: str, key: str) -> None:
        row = self.__dict__.setdefault("counts", {}).setdefault(host, {})
        row[key] = row.get(key, 0) + 1

    def ready(self) -> bool:
        """Is the study Chrome up (started headless if not)? A failed start
        is cached for the run; a browser closed between sites starts again."""
        with self.lock:
            return self._ready_now()

    def _ready_now(self) -> bool:
        if self._ready is False or self._in_your_window():
            return False
        if self._ready and (self.start is None or self.cdp.alive()):
            return True
        if self.cdp.alive():
            self._ready = True
            return True
        folder = auto.study_profile(self.paths, self.site_profile) or "Default"
        started = (self.start or (lambda: _launch(self.paths, self.browser, folder)))()
        ok = False
        if started:
            end = self.clock() + START_S
            while self.clock() < end:
                if self.cdp.alive():
                    ok = True
                    break
                self.sleep(1.0)
        if not ok:
            self.log(
                "site render: the study browser did not start; JavaScript course "
                "pages are read as plain downloads"
            )
        self._ready = ok
        return ok

    def _in_your_window(self) -> bool:
        """Is the running browser your visible sign-in window? No page is read
        in it: unlike the hidden browser it reaches Google, so a page's Google
        frame would use your session from a script (2027-01-02)."""
        return self.yours is not None and self.yours()

    def _eval(self, tab: str, js: str, wait_promise: bool = False) -> Any:
        got = self.cdp.call(
            tab,
            "Runtime.evaluate",
            {"expression": js, "returnByValue": True, "awaitPromise": wait_promise},
        )
        return (got.get("result") or {}).get("value")

    def render(self, url: str) -> bytes:
        """The finished HTML of ``url`` (raises ``ReadError``/``OSError``)."""
        with self.lock:
            if self._in_your_window():  # it opened while this page waited
                raise OSError("your sign-in window is open")
            return self._render_now(url)

    def _render_now(self, url: str) -> bytes:
        made = self.cdp.browser_call(
            "Target.createTarget", {"url": url, "background": True}
        )
        tab = str(made.get("targetId") or "")
        if not tab:
            raise OSError(f"study browser opened no tab for {url}")
        try:
            end = self.clock() + WAIT_S
            last, steady, href = -1, 0, url
            while self.clock() < end:
                self.sleep(POLL_S)
                try:
                    state, href, size = json.loads(self._eval(tab, READY_JS) or "[]")
                except (OSError, ValueError, TypeError):
                    continue  # page busy (script running) or still navigating
                size = int(size or 0)
                if state == "complete" and size >= MIN_TEXT and size == last:
                    steady += 1
                    if steady >= 2:
                        break
                else:
                    steady = 0
                last = size
            try:
                page = str(self._eval(tab, HTML_JS) or "")
            except OSError:  # one retry: a heavy page can hold the reply
                self.sleep(2.0)
                page = str(self._eval(tab, HTML_JS) or "")
            if not page:
                raise OSError(f"study browser gave an empty page for {url}")
            if str(href or "").startswith(CHROME_ERROR):
                # Chrome's own "This site can't be reached" page, not the
                # site's: stored, it became 3 pages of ERR_TIMED_OUT (12-15)
                raise OSError(f"study browser could not load {url} (Chrome error page)")
            if not host_of(str(href or "")):
                # the tab never left about:blank: its empty page replaced a
                # good download and was stored "short" (algomaster.io, 12-29)
                raise OSError(f"study browser never opened {url} (still {href!r})")
            if _BOT_CHECK.search(page[:20_000]):
                raise ReadError("blocked", "the site showed a bot check")
            vtt = ""
            with contextlib.suppress(OSError, ValueError):
                vtt = str(self._eval(tab, TRANSCRIPT_JS, wait_promise=True) or "")
            page = with_transcript(page, transcript_text(vtt))
            if href and host_of(str(href)) != host_of(url):
                self.log(f"site render: {url} moved to {host_of(str(href))}")
            self.rendered += 1
            return page.encode("utf-8")
        finally:
            self.cdp.close(tab)

    def wrap(self, site: dict[str, Any], base: Fetch) -> Fetch:
        """``base`` for one site, rendering pages that need the browser.

        A download that is an empty JavaScript shell while the browser met a
        bot check on the same page raises ``ReadError("blocked")``: the shell
        is not the page, and kept it was stored as read with no content
        (educative.io: 52 shells kept, 2026-12-19..25). The crawl's blocked
        retries (feed, archive) take it from there; the bot check is never
        passed some other way."""
        host = str(site.get("host") or host_of(str(site.get("url") or "")))
        first = self.first(host)
        _up, _rend = self.outside(self.ready), self.outside(self.render)

        def up() -> bool:
            return bool(_up())

        def rend(url: str) -> bytes:
            return bytes(_rend(url))

        def shell_blocked(url: str, raw: bytes) -> None:
            if needs_render(raw) and not own_route(url, raw):
                raise ReadError(
                    "blocked",
                    f"{url}: the browser met a bot check and the download is "
                    "an empty JavaScript shell",
                )

        def get(url: str) -> bytes:
            if _NOT_PAGE.search(urllib.parse.urlsplit(url).path):
                return base(url)  # robots.txt, sitemaps, files: never rendered
            bot_check = False
            if first and up():
                try:
                    return rend(url)
                except Exception as exc:  # the plain download may still work
                    report.exception("study-sites", "get", exc, expected=PAGE_ERRORS)
                    self.log(f"site render: {url}: {exc}; trying a plain download")
                    bot_check = getattr(exc, "reason", "") == "blocked"
                    if bot_check:
                        self._count(host, "blocked")
            try:
                raw = base(url)
            except OSError as exc:  # Chrome completes a chain Python refuses
                from workgraph.agents.study.feeds import BotChallenge
                from workgraph.agents.study.siteindex.http import cert_error

                # and may pass a bot check (AWS WAF challenge: levels.fyi)
                challenge = isinstance(exc, BotChallenge)
                if first or not (cert_error(exc) or challenge) or not up():
                    raise
                if not challenge:
                    return rend(url)
                try:
                    return rend(url)
                except Exception:  # the browser did not pass it: still blocked
                    report.exception("study-sites", "get", expected=PAGE_ERRORS)
                    raise exc from None
            if bot_check:
                shell_blocked(url, raw)
            if not first and needs_render(raw) and up():
                try:
                    page = rend(url)
                except Exception as exc:
                    report.exception("study-sites", "get", exc, expected=PAGE_ERRORS)
                    if getattr(exc, "reason", "") == "blocked":
                        self._count(host, "blocked")
                        self.log(f"site render: {url}: {exc}; the download is a shell")
                        shell_blocked(url, raw)
                    self.log(f"site render: {url}: {exc}; keeping the download")
                    return raw
                text = len(sites_text(page))
                if text >= MIN_TEXT:
                    self._count(host, "built")
                elif text < len(sites_text(raw)):
                    # the browser was read before the page drew: the lesson
                    # intro the download holds was lost and the page stored
                    # "short" (algomaster.io, 8 pages, 2027-01-02)
                    self.log(f"site render: {url}: less text; keeping the download")
                    return raw
                return page
            return raw

        return get


def for_run(
    paths: HubPaths, cfg: Any, log: Log, start: Callable[[], bool] | None = None
) -> Renderer | None:
    """The run's renderer, or None when ``site_render`` is off. ``start``:
    the run's on-demand browser (``siteindex_headless.OnDemand.up``)."""
    if not getattr(cfg, "site_render", True):
        return None
    from workgraph.agents.study.siteindex import signin_window
    from workgraph.agents.study.siteindex.headless import is_headless

    cdp = auto.Cdp(auto.PORT)
    return Renderer(
        paths,
        browser=cfg.site_browser,
        site_profile=cfg.site_profile,
        extra=list(getattr(cfg, "site_render_hosts", []) or []),
        log=log,
        start=start,
        yours=lambda: (
            bool(signin_window.visible(paths)) or (cdp.alive() and not is_headless(cdp))
        ),
    )


def requeue_chrome_errors(con: Any, day: str) -> int:
    """Once per index: pages stored as Chrome's net-error page (before
    ``render`` refused it, 2026-12-15) are read again as a re-read, so the
    30-day freshness does not skip them. Returns pages queued."""
    from workgraph.agents.study.siteindex import store
    from workgraph.agents.study.siteindex.pageaudit import error_page
    from workgraph.agents.study.siteindex.refresh import VIA as REREAD

    if store.get_meta(con, CHROME_ERROR_META):
        return 0
    rows = con.execute(
        "SELECT url, depth, title, text FROM pages WHERE status='ok' "
        "AND length(text) < 2000 AND text LIKE '%ERR\\_%' ESCAPE '\\'"
    ).fetchall()
    n = 0
    for url, depth, title, text in rows:
        if error_page(str(title or ""), str(text or "")):
            store.enqueue(con, url, int(depth or 0), 2.5, REREAD)
            n += 1
    store.set_meta(con, CHROME_ERROR_META, day)
    return n
