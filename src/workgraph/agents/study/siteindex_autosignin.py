# SPDX-License-Identifier: Apache-2.0
"""Sign in to your bookmarked learning sites for you, with "Continue with
Google" (ADR-0077 §39.1). No AppleScript, no password handled.

workgraph keeps its **own Chrome profile** for study
(``<study>/siteindex/browser``) and drives it over the Chrome DevTools
Protocol (CDP) on ``127.0.0.1`` only. Chrome refuses remote debugging on your
everyday profile, so this one is separate:

1. ``setup`` (once, by you): opens Google sign-in in that window; you sign in
   to Google with ``site_account`` yourself (password and 2-step stay yours).
   Chrome drops cookies copied from another profile, so this cannot be
   skipped by copying your everyday profile.

Sites you open by hand (``study site signin --open``) open in a new window of
your everyday profile signed in as ``site_account`` (``profile_for``), where
Google is already signed in; the indexer reads that profile's cookies too.
2. ``run_all``: for each waiting site, opens its sign-in link in that
   profile, clicks the site's "Continue / Sign in with Google" button, picks
   your account in Google's chooser, and finishes when the site's session
   cookie appears. The tab is then closed.

It stops and leaves the tab to you on a password, code or challenge
(``needs-you``) and, unless ``allow_new``, on Google's "share your name and
email" screen for a site you have no account on yet (``new-account``).
The profile's cookies are read like any browser's (``cookies.stores``), so the
next index run reads those sites signed in.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import socket
import struct
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, Protocol

from workgraph.agents.context import HubPaths
from workgraph.agents.study import signin as browsers
from workgraph.agents.study import siteindex_signin as si
from workgraph.agents.study import siteindex_store as store

Log = Callable[[str], None]
PORT = 9339
RESULTS = (
    "signed", "no-google", "needs-you", "new-account", "timeout", "no-tab", "paid",
    "closed",  # the study browser went away mid sign-in (quit, or crashed)
)  # fmt: skip

# workgraph never subscribes, starts a trial or pays (ADR-0090): a button or
# page about money is never clicked, even with ``allow_new``. "Subscribe with
# Google" on news sites starts a paid subscription; it names Google too.
PAID = (
    r"subscri|upgrade|premium|free trial|start (?:your |a )?trial|\bbuy\b|purchase|"
    r"checkout|billing|payment|\bpay\b|credit card|debit card|add (?:a )?card|"
    r"pricing|\bplans?\b|per month|/mo\b|order now"
)
PAID_URL = (
    r"/(?:checkout|billing|payment|pricing|subscribe|subscription|upgrade|plans?"
    r"|cart)\b"
)
GOOGLE = "accounts.google.com"
_GOOGLE_SIGNED = re.compile(r"^(?:__Secure-[13]P)?SID$|^SAPISID$")

# Click the site's Google button; else its sign-in link. Returns what it did.
CLICK_SITE_JS = r"""(() => {
 const els = [...document.querySelectorAll('button,a,[role=button],div[tabindex]')];
 const txt = e => ((e.innerText||'')+' '+(e.getAttribute('aria-label')||'')+' '+
   (e.title||'')+' '+[...e.querySelectorAll('img')].map(i=>i.alt||'').join(' ')).trim();
 const vis = e => { const r = e.getBoundingClientRect();
   return r.width > 0 && r.height > 0; };
 if (new RegExp(PAID_URL, 'i').test(location.pathname)) return 'paid';
 const free = e => !new RegExp(PAID, 'i').test(txt(e));
 const ok = e => vis(e) && free(e);
 const g = els.find(e => ok(e) && /google/i.test(txt(e)) && txt(e).length < 60);
 if (g) { g.click(); return 'google'; }
 const l = els.find(e => ok(e) && /^\s*(log ?in|sign ?in)\s*$/i.test(e.innerText||''));
 if (l) { l.click(); return 'login'; }
 return 'none';
})()"""

# Is this rendered page signed in? 'in' / 'out' / 'unknown'. Cookie names
# alone lie: many sites set a session cookie for signed-out visitors too.
VERIFY = r"""((acc) => {
 const q = s => document.querySelector(s);
 const b = document.body;
 const body = (b && b.innerText || '').toLowerCase();
 const status = ((b && b.dataset.userStatus) || '').toLowerCase();
 const m = q('meta[name="user-signed-in"],meta[name="user-login"]');
 const meta = ((m || {}).content || '').toLowerCase();
 if (status === 'logged-in' || (meta && meta !== 'false')) return 'in';
 if (acc && body.includes(acc)) return 'in';
 const outs = ['logout', 'log-out', 'signout', 'sign_out', 'sign-out'];
 if (outs.some(w => q(`a[href*="${w}"],form[action*="${w}"]`))) return 'in';
 if (status === 'logged-out' || meta === 'false') return 'out';
 const vis = e => {
   const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
 const word = /^\s*(log ?in|sign ?in|sign up|join|continue with google)\s*$/i;
 const href = /\/(login|signin|sign_in|sign-in|enter)(\b|\?|$)/i;
 const login = [...document.querySelectorAll('a,button')].some(e => vis(e) &&
   (word.test(e.innerText || '') || href.test(e.getAttribute('href') || '')));
 return login ? 'out' : 'unknown';
})"""

# On Google: pick the account, or say why we stop.
PICK_ACCOUNT_JS = r"""((acc, allowNew) => {
 const body = (document.body && document.body.innerText || '').toLowerCase();
 if (document.querySelector('input[type=password]')) return 'password';
 if (/verify it.s you|2-step|enter the code|captcha|not a robot/.test(body))
   return 'challenge';
 const pick = [...document.querySelectorAll('[data-identifier],[data-email]')]
   .find(e => ((e.getAttribute('data-identifier')||e.getAttribute('data-email')||'')
     .toLowerCase() === acc));
 if (pick) { pick.click(); return 'picked'; }
 const btn = [...document.querySelectorAll('button,[role=button]')]
   .find(e => /^\s*(continue|allow|confirm)\s*$/i.test(e.innerText||''));
 if (btn && new RegExp(PAID, 'i').test(body)) return 'paid';
 if (btn) {
   const isNew = /wants to access|will share your name|create.*account|sign up/;
   if (!allowNew && isNew.test(body)) return 'consent';
   btn.click(); return 'continued';
 }
 return 'wait';
})"""


def _with_paid(js: str) -> str:
    """``js`` with ``PAID`` and ``PAID_URL`` defined for it (JSON strings)."""
    consts = f"const PAID = {json.dumps(PAID)}, PAID_URL = {json.dumps(PAID_URL)};"
    return f"(() => {{ {consts} return {js}; }})()"


CLICK_SITE = _with_paid(CLICK_SITE_JS)
PICK_ACCOUNT = _with_paid(PICK_ACCOUNT_JS)


class Driver(Protocol):
    def open(self, url: str) -> str: ...
    def pages(self) -> list[tuple[str, str]]: ...
    def run_js(self, tab: str, js: str) -> str: ...
    def cookie_names(self, tab: str, url: str) -> list[str]: ...
    def close(self, tab: str) -> None: ...


APP_DIR = {  # browser app name -> key in signin.BROWSERS
    "Google Chrome": "Chrome",
    "Brave Browser": "Brave",
    "Microsoft Edge": "Edge",
    "Chromium": "Chromium",
}


def root_of(home: Path, browser: str) -> Path | None:
    rel = browsers.BROWSERS.get(APP_DIR.get(browser, ""), "")
    return (home / rel) if rel else None


def profiles(home: Path, browser: str) -> dict[str, tuple[str, str]]:
    """Profile folder -> (name, email) of your everyday ``browser``."""
    root = root_of(home, browser)
    return _read_profiles(root) if root else {}


def _read_profiles(root: Path) -> dict[str, tuple[str, str]]:
    """Profile folder -> (name, email) in a Chrome data folder. A profile
    created a moment ago may be missing from ``Local State``; its
    ``Preferences`` count."""
    out: dict[str, tuple[str, str]] = {}
    if not root.is_dir():
        return out
    with contextlib.suppress(OSError, ValueError):
        state = json.loads((root / "Local State").read_text("utf-8"))
        for k, v in ((state.get("profile") or {}).get("info_cache") or {}).items():
            if isinstance(v, dict):
                out[str(k)] = (str(v.get("name") or ""), str(v.get("user_name") or ""))
    for d in (root / "Default", *root.glob("Profile *")):
        if d.name in out:
            continue
        with contextlib.suppress(OSError, ValueError):
            prefs = json.loads((d / "Preferences").read_text("utf-8"))
            accts = prefs.get("account_info") or [{}]
            out[d.name] = (
                str((prefs.get("profile") or {}).get("name") or ""),
                str(accts[0].get("email") or "") if accts else "",
            )
    return out


def profile_for(home: Path, browser: str, spec: str, account: str = "") -> str:
    """The profile folder for ``spec`` (a profile name, folder or email), else
    the one signed in as ``account``; '' if none matches."""
    return _match(profiles(home, browser), spec, account)


def study_profile(paths: HubPaths, spec: str) -> str:
    """The folder of ``spec`` (``site_profile``: name, folder or email) inside
    workgraph's study Chrome; '' when it is not there."""
    return _match(_read_profiles(profile_dir(paths)), spec, "")


def _match(found: dict[str, tuple[str, str]], spec: str, account: str) -> str:
    for want in (spec, account):
        w = want.strip().lower()
        if not w:
            continue
        for folder, (name, email) in found.items():
            if w in (folder.lower(), name.lower(), email.lower()):
                return folder
    return ""


def profile_dir(paths: HubPaths) -> Path:
    """workgraph's own study browser profile (a Chrome ``--user-data-dir``)."""
    return store.root(paths) / "browser"


# ------------------------------------------------------- minimal websocket
class _WS:
    """Just enough RFC 6455 for CDP on localhost: text frames, client mask."""

    def __init__(self, url: str, timeout: float = 15.0) -> None:
        u = urllib.parse.urlparse(url)
        if u.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("CDP only on this Mac")
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                f"GET {u.path or '/'} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise OSError("websocket closed during handshake")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OSError("websocket handshake refused")
        self.buf = head.split(b"\r\n\r\n", 1)[1]

    def _take(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OSError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text: str) -> None:
        data = text.encode()
        n = len(data)
        head = bytes([0x81])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(
            head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        )

    def recv(self) -> str:
        parts = b""
        while True:
            b1, b2 = self._take(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._take(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._take(8))[0]
            payload = self._take(n)
            if b1 & 0x0F == 0x8:
                raise OSError("websocket closed by browser")
            if b1 & 0x0F in (0x0, 0x1, 0x2):
                parts += payload
                if b1 & 0x80:
                    return parts.decode("utf-8", errors="replace")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


class Cdp:
    """Driver over Chrome's DevTools endpoint on ``127.0.0.1:port``."""

    def __init__(self, port: int = PORT) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.n = 0

    def _http(self, path: str, method: str = "GET") -> Any:
        req = urllib.request.Request(self.base + path, method=method)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"null")

    def alive(self) -> bool:
        try:
            return bool(self._http("/json/version"))
        except (OSError, ValueError):
            return False

    def _ws(self, tab: str) -> str:
        for t in self._http("/json/list"):
            if t.get("id") == tab:
                return str(t.get("webSocketDebuggerUrl") or "")
        return ""

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        url = self._ws(tab)
        if not url:
            return {}
        ws = _WS(url)
        try:
            self.n += 1
            ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == self.n:
                    return dict(msg.get("result") or {})
        finally:
            ws.close()

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """A call on the browser target (not a tab)."""
        ws = _WS(str(self._http("/json/version").get("webSocketDebuggerUrl") or ""))
        try:
            self.n += 1
            ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == self.n:
                    return dict(msg.get("result") or {})
        finally:
            ws.close()

    def open(self, url: str) -> str:
        t = self._http("/json/new?" + urllib.parse.quote(url, safe=":/?&=%"), "PUT")
        return str(t.get("id") or "")

    def pages(self) -> list[tuple[str, str]]:
        return [
            (str(t["id"]), str(t.get("url") or ""))
            for t in self._http("/json/list")
            if t.get("type") == "page"
        ]

    def run_js(self, tab: str, js: str) -> str:
        # Only workgraph's fixed CLICK_SITE / PICK_ACCOUNT scripts reach here.
        try:
            got = self.call(
                tab, "Runtime.evaluate", {"expression": js, "returnByValue": True}
            )
        except (OSError, ValueError):
            return ""
        return str((got.get("result") or {}).get("value") or "")

    def cookie_names(self, tab: str, url: str) -> list[str]:
        try:
            got = self.call(tab, "Network.getCookies", {"urls": [url]})
        except (OSError, ValueError):
            return []
        return [str(c.get("name")) for c in got.get("cookies") or []]

    def close(self, tab: str) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._http(f"/json/close/{tab}")


def live_cookies(
    host: str, drv: Cdp | None = None, start: Callable[[], bool] | None = None
) -> dict[str, str]:
    """``host``'s cookies from the running study Chrome, as Chrome itself
    hands them to its own DevTools client on this Mac. Used when its cookie
    file cannot be decrypted (Chrome protects that profile's key); {} when it
    is not running and ``start`` (start it headless, ``siteindex_headless``)
    is not given or fails."""
    from workgraph.agents.study import cookies

    cdp = drv or Cdp()
    if not cdp.alive() and not (start is not None and start() and cdp.alive()):
        return {}
    try:
        got = cdp.browser_call("Storage.getCookies", {})
    except (OSError, ValueError):
        got = {}
    if not got.get("cookies"):  # newer Chrome refuses it on the browser target
        got = _tab_cookies(cdp, host)
    now = time.time()
    out: dict[str, str] = {}
    for c in got.get("cookies") or []:
        exp = float(c.get("expires") or -1)
        if not cookies.applies(str(c.get("domain") or ""), host.lower()):
            continue
        if exp > 0 and exp < now:
            continue
        name, value = str(c.get("name") or ""), str(c.get("value") or "")
        if name and value and "\n" not in value and "\r" not in value:
            out[name] = value
    return out


def _tab_cookies(cdp: Cdp, host: str) -> dict[str, Any]:
    """``host``'s cookies asked through a short-lived blank tab: Chrome 13x+
    answers ``Storage.getCookies`` on the browser target with "Browser
    context management is not supported" and the study Chrome often has no
    tab open. The tab is always closed again."""
    try:
        tab = cdp.open("about:blank")
    except (OSError, ValueError):
        return {}
    if not tab:
        return {}
    try:
        return cdp.call(tab, "Network.getCookies", {"urls": [f"https://{host}/"]})
    except (OSError, ValueError):
        return {}
    finally:
        cdp.close(tab)


def ensure_running(
    paths: HubPaths,
    browser: str = "Google Chrome",
    site_profile: str = "",
    run: Callable[[list[str]], int] = si._run,
    drv: Cdp | None = None,
) -> bool:
    """Start the study Chrome hidden in the background (``open -g -j``) when
    ``site_profile`` is one of its profiles and it is not running, so signed-in
    indexing can read its session. False when not configured."""
    folder = study_profile(paths, site_profile) if site_profile else ""
    if not folder:
        return False
    cdp = drv or Cdp()
    if cdp.alive():
        return True
    return launch(paths, "about:blank", browser, run=run, profile=folder, hidden=True)


def quit_if_idle(drv: Cdp | None = None) -> bool:
    """Close the study Chrome when only blank tabs are left.

    While the study Chrome runs, macOS sends a Dock or Spotlight launch of
    "Google Chrome" to it, so the person sees only the study profile and none
    of their own. A background run therefore never leaves it open. A tab on
    any real page (a sign-in the person is doing) keeps it open. True when
    it was asked to close."""
    cdp = drv or Cdp()
    if not cdp.alive():
        return False
    try:
        if any(u not in ("", "about:blank") for _, u in cdp.pages()):
            return False
        cdp.browser_call("Browser.close", {})
    except (OSError, ValueError):
        pass  # the browser drops the socket as it closes
    return True


@contextlib.contextmanager
def closed_after(drv: Cdp | None = None) -> Generator[None]:
    """Close the study Chrome at the end of the block when the block started
    it (it was not running before) and it is idle."""
    cdp = drv or Cdp()
    was_up = cdp.alive()
    try:
        yield
    finally:
        if not was_up:
            quit_if_idle(cdp)


# ------------------------------------------------------------- the flow
def launch(
    paths: HubPaths,
    url: str,
    browser: str = "Google Chrome",
    port: int = PORT,
    run: Callable[[list[str]], int] = si._run,
    profile: str = "Default",
    hidden: bool = False,
) -> bool:
    """Start (or reuse) the study Chrome with CDP on localhost, at ``url``,
    straight into ``profile`` (no "Who's using Chrome?" picker)."""
    d = profile_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    argv = [
        "/usr/bin/open",
        *(["-g", "-j"] if hidden else []),  # background, hidden: no focus taken
        "-na",
        browser,
        "--args",
        f"--user-data-dir={d}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--profile-directory={profile or 'Default'}",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    ]
    return run(argv) == 0


def google_ready(drv: Driver) -> bool:
    """Is the study profile signed in to Google?"""
    tab = drv.open("https://accounts.google.com/")
    try:
        return any(
            _GOOGLE_SIGNED.match(n)
            for n in drv.cookie_names(tab, "https://accounts.google.com/")
        )
    finally:
        drv.close(tab)


def login_url(raw: str, url: str) -> str:
    """The site's own sign-in link from its home page (not a recruiter or
    business login), else the home page."""
    for m in re.finditer(
        r"href=[\"']([^\"']*(?:/login|/log-in|/signin|/sign-in|/sign_in|"
        r"/accounts/login|/users/sign_in)[^\"']*)[\"']",
        raw[:2_000_000],
        re.I,
    ):
        href = m.group(1).replace("&amp;", "&")
        if _NOT_LEARNER.search(href):
            continue
        if href.startswith("https://"):
            return href
        if href.startswith("/") and not href.startswith("//"):
            return "/".join(url.split("/", 3)[:3]) + href
    return url


# Sign-in pages for learners where a site's home links to another login
# (HackerEarth's home links only the recruiter login). Config site_login wins.
LOGIN_PAGES = {"hackerearth.com": "https://www.hackerearth.com/login/"}
_NOT_LEARNER = re.compile(r"recruit|employer|business|enterprise|/hire|for-teams", re.I)


def no_auto(host: str, patterns: list[str]) -> bool:
    """Is ``host`` excluded from auto sign-in? A pattern with a dot matches the
    host and its subdomains; one without matches any part of the name."""
    h = host.lower().removeprefix("www.")
    parts = h.split(".")
    for p in patterns:
        p = p.strip().lower().removeprefix("www.")
        if not p:
            continue
        if "." in p:
            if h == p or h.endswith("." + p):
                return True
        elif p in parts:
            return True
    return False


def start_page(site: dict[str, Any], raw_home: str, login: dict[str, str]) -> str:
    """Where sign-in starts: your ``site_login`` page, a known learner page,
    else the site's own (non-recruiter) sign-in link, else its home page."""
    host = site["host"].lower().removeprefix("www.")
    for table in (login, LOGIN_PAGES):
        url = table.get(host) or table.get("www." + host) or ""
        if url.startswith("https://"):
            return url
    return login_url(raw_home, site["url"])


def _signed(names: list[str]) -> bool:
    return any(si._SESSION.search(n) and not si._NOT_SESSION.search(n) for n in names)


def _sent_away(drv: Driver, tab: str, url: str) -> bool:
    """The site's /login page sent us elsewhere on the site and a session
    cookie is set: already signed in (bytebytego.com shows no sign-out link)."""
    now = dict(drv.pages()).get(tab, "")
    if not now or re.search(r"log-?in|sign-?in", urllib.parse.urlparse(now).path, re.I):
        return False
    same = urllib.parse.urlparse(now).hostname == urllib.parse.urlparse(url).hostname
    return same and _signed(drv.cookie_names(tab, url))


def sign_in(
    site: dict[str, Any],
    account: str,
    drv: Driver,
    *,
    allow_new: bool = False,
    wait_s: float = 60.0,
    raw_home: str = "",
    sleep: Callable[[float], None] = time.sleep,
    login: dict[str, str] | None = None,
) -> str:
    """Sign in to one site in the study profile; one of ``RESULTS``."""
    start = start_page(site, raw_home, login or {})
    if not start.startswith("https://"):
        return "no-tab"
    tab = drv.open(start)
    if not tab:
        return "no-tab"
    pick = f"({PICK_ACCOUNT})({json.dumps(account.lower())},{json.dumps(allow_new)})"
    verify = f"({VERIFY})({json.dumps(account.lower())})"
    clicks = ins = 0
    result = "timeout"
    since = time.monotonic()
    deadline = since + wait_s
    # the home page shows no sign-in control (bytebytego.com, 2026-12-19:
    # a JavaScript header with no login link): its /login page once, then give up
    fallback = urllib.parse.urljoin(start, "/login")
    while time.monotonic() < deadline:
        sleep(2.0)
        google = [
            t for t, u in drv.pages() if urllib.parse.urlparse(u).hostname == GOOGLE
        ]
        if google:
            got = drv.run_js(google[0], pick)
            if got in ("password", "challenge"):
                result = "needs-you"
                break
            if got == "consent":
                result = "new-account"
                break
            if got == "paid":  # never subscribe, start a trial or pay
                result = "paid"
                break
            continue
        seen = drv.run_js(tab, verify)
        ok = seen == "in" or (
            seen == "unknown" and clicks and _signed(drv.cookie_names(tab, site["url"]))
        )
        ins = ins + 1 if ok else 0
        if ins >= 2:  # twice in a row: a page mid-load can read wrong once
            result = "signed"
            break
        if ok:
            continue
        got = drv.run_js(tab, CLICK_SITE)
        if got == "paid":  # the site sent us to a plan, checkout or upgrade page
            result = "paid"
            break
        if got == "google" or (got == "login" and clicks < 3):
            clicks += 1
        elif got == "none" and clicks == 0 and time.monotonic() > since + wait_s / 2:
            if fallback and urllib.parse.urlparse(start).path.rstrip("/") == "":
                drv.close(tab)
                tab, start, fallback = drv.open(fallback), fallback, ""
                if not tab:
                    return "no-tab"
                since = time.monotonic()
                deadline = max(deadline, since + wait_s)
                continue
            if not fallback and _sent_away(drv, tab, site["url"]):
                result = "signed"
                break
            result = "no-google"
            break
    if result == "signed":
        drv.close(tab)
    return result


def run_all(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    account: str,
    *,
    browser: str = "Google Chrome",
    allow_new: bool = False,
    wait_s: float = 60.0,
    log: Log = lambda m: None,
    fetch_home: Callable[[str], str] = lambda u: "",
    site_profile: str = "",
    noauto: list[str] | None = None,
    login: dict[str, str] | None = None,
    drv: Driver | None = None,
    start: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Sign in to each site in turn. ``{"blocked": why}`` when it cannot start."""
    if not account:
        return {"blocked": "no site account: `study site account <email>`"}
    from workgraph.agents.study import siteindex_signin_close as sclose

    with sclose.busy(paths):  # a watcher left open must not close it under us
        return _run_all(
            paths, sites, account, browser=browser, allow_new=allow_new,
            wait_s=wait_s, log=log, fetch_home=fetch_home,
            site_profile=site_profile, noauto=noauto, login=login, drv=drv,
            start=start, sleep=sleep,
        )  # fmt: skip


def _run_all(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    account: str,
    *,
    browser: str,
    allow_new: bool,
    wait_s: float,
    log: Log,
    fetch_home: Callable[[str], str],
    site_profile: str,
    noauto: list[str] | None,
    login: dict[str, str] | None,
    drv: Driver | None,
    start: Callable[[], bool] | None,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    cdp = Cdp()
    driver: Driver = drv or cdp
    if drv is None:  # a background run's headless browser: you need a window
        from workgraph.agents.study.siteindex_headless import close_headless

        close_headless(cdp, sleep)
    if drv is None and not cdp.alive():
        folder = study_profile(paths, site_profile) or "Default"
        (start or (lambda: launch(paths, "about:blank", browser, profile=folder)))()
        for _ in range(15):
            if cdp.alive():
                break
            sleep(1.0)
        else:
            return {"blocked": f"could not start the study window of {browser}"}
    if not google_ready(driver):
        return {
            "blocked": (
                "automatic sign-in needs Google signed in once in workgraph's study "
                "window (Chrome allows automation only outside your everyday "
                "profile): `workgraph agents study site signin --setup`. Or open the "
                "sites in your own signed-in profile: `study site signin --open 10`"
            )
        }
    out: dict[str, Any] = {"profile": str(profile_dir(paths)), "sites": {}}
    skipped = [s["host"] for s in sites if no_auto(s["host"], noauto or [])]
    out["manual"] = skipped
    for s in sites:
        if s["host"] in skipped:
            log(f"site {s['host']}: no auto sign-in (site_noauto): sign in yourself")
            continue
        try:
            got = sign_in(
                s,
                account,
                driver,
                allow_new=allow_new,
                wait_s=wait_s,
                raw_home=fetch_home(s["url"]),
                sleep=sleep,
                login=login,
            )
        except (OSError, ValueError) as exc:  # a slow tab must not stop the rest
            log(f"site {s['host']}: auto sign-in failed ({type(exc).__name__})")
            alive = getattr(driver, "alive", None)
            got = "closed" if alive is not None and not alive() else "timeout"
        out["sites"][s["host"]] = got
        if got == "signed":  # verified on the rendered page: the gate trusts it
            import datetime as dt

            with store.connect(paths, s["host"]) as con:
                old = store.get_meta(con, "signin") or {}
                store.set_meta(
                    con, "signin", old | {"auto": dt.date.today().isoformat()}
                )
        log(f"site {s['host']}: auto sign-in: {got}")
    return out


def setup(
    paths: HubPaths, browser: str = "Google Chrome", site_profile: str = ""
) -> bool:
    """Open Google sign-in in the study Chrome for you (once)."""
    from workgraph.agents.study.siteindex_headless import close_headless

    close_headless()  # the window you sign in to must be a visible one
    folder = study_profile(paths, site_profile) or "Default"
    return launch(
        paths, "https://accounts.google.com/ServiceLogin", browser, profile=folder
    )


def open_for_signin(
    paths: HubPaths,
    url: str,
    *,
    home: Path,
    browser: str,
    site_profile: str,
    account: str,
    run: Callable[[list[str]], int] = si._run,
    drv: Cdp | None = None,
) -> str:
    """Open ``url`` for you to sign in (or sign in again): in the study Chrome
    when ``site_profile`` is its profile (a new tab if it runs), else a new
    window of your everyday profile named ``site_profile`` or signed in as
    ``account``. Returns where: ``study``, ``everyday`` or ''."""
    if not url.startswith("https://"):
        return ""
    folder = study_profile(paths, site_profile)
    if folder:
        cdp = drv or Cdp()
        if drv is None:  # a headless one cannot show you the page
            from workgraph.agents.study.siteindex_headless import close_headless

            close_headless(cdp)
        if cdp.alive() and cdp.open(url):
            return "study"
        return "study" if launch(paths, url, browser, run=run, profile=folder) else ""
    mine = profile_for(home, browser, site_profile, account)
    return "everyday" if si.open_site(url, browser, run, mine) else ""
