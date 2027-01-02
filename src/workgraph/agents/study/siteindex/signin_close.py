"""Close the study Chrome once your sign-in is done.

workgraph opens sign-in pages in its own study Chrome (a separate
``--user-data-dir``, the profile you sign in with). While that Chrome runs,
macOS sends every launch of "Google Chrome" (Dock, Spotlight, links) to it,
so clicking Chrome kept opening the study profile instead of your own. And
on macOS closing its last window does not quit it.

So whenever workgraph opens a sign-in page in your sign-in window it starts
one small background watcher (``start``) that closes that Chrome properly
(Chrome saves the cookies and quits). That window has no DevTools port
(``signin_window``), so the watcher (``watch_window``) reads cookie names
from disk and asks macOS whether a window is left; ``watch`` is the same for
the driven window of ``--google auto``. It closes when

- every site opened in it is signed in (a new session cookie appeared since
  the watcher first saw the site; Google: its sign-in cookies), or
- no web page is left (you closed the sign-in tabs or the window),

for ``GRACE_S`` seconds in a row, or after ``CAP_S`` at the latest.
``study site signin --done`` closes it at once. A headless study browser
(an index run) is never touched.
"""

from __future__ import annotations

import contextlib
import os
import re  # noqa: F401 (a public name of the old siteindex_signin_close path)
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock as _clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.core import google as google_rules
from workgraph.agents.study.siteindex import signin_window as window
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

CAP_S = 30 * 60.0  # close at the latest this long after the sign-in page opened
POLL_S = 5.0
GRACE_S = 20.0  # done must hold this long (redirects finish, cookies settle)
PID = "signin-close.pid"
BUSY = "signin-auto.pid"  # an automatic sign-in drives the study Chrome now


def pid_path(paths: HubPaths) -> Path:
    return store.root(paths) / PID


def busy_path(paths: HubPaths) -> Path:
    return store.root(paths) / BUSY


@contextlib.contextmanager
def busy(paths: HubPaths) -> Any:
    """Mark the study Chrome as driven by an automatic sign-in for the block,
    so a watcher left by an earlier sign-in does not close it mid-run (its
    tabs read as signed in long before the run has checked every site)."""
    p = busy_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, f"{os.getpid()}\n")
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            p.unlink()


def driving(paths: HubPaths) -> bool:
    """Is an automatic sign-in driving the study Chrome now (its process is alive)?"""
    try:
        pid = int(busy_path(paths).read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def log_path(paths: HubPaths) -> Path:
    return store.root(paths) / "logs" / "signin-close.log"


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def _web(url: str) -> bool:
    return url.startswith(("https://", "http://"))


def _session(names: set[str]) -> set[str]:
    from workgraph.agents.study.siteindex import signin as si

    return {n for n in names if si._SESSION.search(n) and not si._NOT_SESSION.search(n)}


def signed(host: str, names: set[str], before: set[str]) -> bool:
    """Has ``host`` signed you in? Google: its sign-in cookies; any other site:
    a session cookie that was not there when the watcher first saw it (a site
    sets some session cookies before you sign in, so those do not count)."""
    if google_rules.session_host(host):
        return google_rules.signed_in(names)
    return bool(_session(names) - _session(before))


def quit_now(drv: Any = None, paths: HubPaths | None = None) -> bool:
    """Close the visible study Chrome now, whatever tabs it has. False when
    none runs (or only a headless one, which an index run closes itself)."""
    if paths is not None and window.close(paths):
        return True
    from workgraph.agents.study.siteindex import autosignin as auto
    from workgraph.agents.study.siteindex.headless import is_headless

    cdp = drv or auto.Cdp()
    if not cdp.alive() or is_headless(cdp):
        return False
    _close(cdp)
    return True


def _close(cdp: Any) -> None:
    """Quit Chrome the way its own Quit does (it saves cookies and tabs)."""
    with contextlib.suppress(OSError, ValueError):  # it drops the socket closing
        cdp.browser_call("Browser.close", {})


def watch(
    drv: Any = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    cap_s: float = CAP_S,
    poll_s: float = POLL_S,
    grace_s: float = GRACE_S,
    headless: Callable[[Any], bool] | None = None,
    log: Callable[[str], None] = lambda m: None,
    busy: Callable[[], bool] = lambda: False,
) -> str:
    """Wait until your sign-in is done, then close the study Chrome. Returns
    why it stopped: ``signed``, ``no-tabs``, ``timeout``, ``gone`` (you quit
    it) or ``headless`` (not a window of yours). Never closes it while
    ``busy()`` (an automatic sign-in drives it): done counts again after."""
    from workgraph.agents.study.siteindex import autosignin as auto
    from workgraph.agents.study.siteindex.headless import is_headless

    cdp = drv or auto.Cdp()
    is_hl = headless or is_headless
    start = clock()
    before: dict[str, set[str]] = {}
    done_since: float | None = None
    away_since: float | None = None
    while True:
        # a hidden index browser closing as your window opens looks gone or
        # headless for a moment: three watchers quit on that and your window
        # stayed open with none (2027-01-02 12:24)
        away = "gone" if not cdp.alive() else "headless" if is_hl(cdp) else ""
        if away:
            away_since = clock() if away_since is None else away_since
            if clock() - away_since >= grace_s:
                return away
            sleep(poll_s)
            continue
        away_since = None
        why = ""
        try:
            pages = [(t, u) for t, u in cdp.pages() if _web(u)]
            waiting = []
            for tab, url in pages:
                h = _host(url)
                names = set(cdp.cookie_names(tab, url))
                before.setdefault(h, names)
                if not signed(h, names, before[h]):
                    waiting.append(h)
            why = "" if waiting else ("signed" if pages else "no-tabs")
        except (OSError, ValueError):
            why = ""  # a tab closing mid-check: look again
        now = clock()
        if busy():
            done_since = None
            sleep(poll_s)
            continue
        if why:
            done_since = now if done_since is None else done_since
            if now - done_since >= grace_s:
                log(f"sign-in done ({why}): closing the study browser")
                _close(cdp)
                return why
        else:
            done_since = None
        if now - start >= cap_s:
            log("sign-in not finished in time: closing the study browser")
            _close(cdp)
            return "timeout"
        sleep(poll_s)


def watch_window(
    paths: HubPaths,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    cap_s: float = CAP_S,
    poll_s: float = POLL_S,
    grace_s: float = GRACE_S,
    log: Callable[[str], None] = lambda m: None,
) -> str:
    """:func:`watch` for your sign-in window, which has no DevTools port:
    ``signed``, ``no-tabs`` (no window left), ``timeout`` or ``gone``. The
    cap counts from the last page opened for you."""
    start = clock()
    asked: set[str] = set()
    before: dict[str, set[str]] = {}  # names each site had before you signed in
    done_since: float | None = None
    away_since: float | None = None
    while True:
        pid = window.visible(paths)
        now = clock()
        if not pid:
            away_since = now if away_since is None else away_since
            if now - away_since >= grace_s:
                window.forget(paths)
                return "gone"
            sleep(poll_s)
            continue
        away_since = None
        pages = window.opened(paths)
        if set(pages) - asked:
            asked, start = asked | set(pages), now
        waiting = []
        for h, old in pages.items():
            names = window.cookie_names(paths, h)
            if names is None:  # Chrome is writing them: look again
                waiting.append(h)
                continue
            # an expired session's cookie (thita.ai) that the site cleared
            # counts as new when it comes back
            before[h] = before.get(h, old) & names
            if not signed(h, names, before[h]):
                waiting.append(h)
        why = "signed" if pages and not waiting else ""
        if window.windows(pid) == 0:
            why = "no-tabs"
        if not why:
            done_since = None
        elif done_since is None:
            done_since = now
        elif now - done_since >= grace_s:
            log(f"sign-in done ({why}): closing the study browser")
            window.close(paths)
            return why
        if now - start >= cap_s:
            log("sign-in not finished in time: closing the study browser")
            window.close(paths)
            return "timeout"
        sleep(poll_s)


def _running(paths: HubPaths) -> bool:
    """Is another process watching (``start`` notes our own pid for us)?"""
    try:
        pid = int(pid_path(paths).read_text(encoding="utf-8").strip())
        if pid == os.getpid():
            return False
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def serve(paths: HubPaths, log: Callable[[str], None] = print) -> str:
    """The watcher process itself (``study site signin --close-when-done``):
    one at a time, its pid in ``signin-close.pid``."""
    if _running(paths):
        return "already-watching"
    p = pid_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, f"{os.getpid()}\n")
    try:
        if window.opened(paths):
            return watch_window(paths, log=log)
        from workgraph.agents.study import config as cfgmod
        from workgraph.agents.study.siteindex import autosignin as auto

        drv = auto.Cdp(google=cfgmod.load(paths).site_google_auto)
        return watch(drv, log=log, busy=lambda: driving(paths))
    finally:
        with contextlib.suppress(OSError):
            p.unlink()


def start(paths: HubPaths, popen: Callable[..., Any] | None = None) -> bool:
    """Start the watcher detached (no-op while one runs). True when started."""
    if _running(paths):
        return False
    log = log_path(paths)
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "workgraph", "agents", "study", "site", "signin"]
    with log.open("ab") as out:
        out.write(f"\n=== {_clock.local().isoformat(timespec='seconds')}\n".encode())
        out.flush()
        proc = (popen or subprocess.Popen)(
            [*argv, "--close-when-done"],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # outlives the command that opened the page
            cwd=str(Path.home()),
            env={
                **os.environ,
                "PYTHONUNBUFFERED": "1",
                "WORKGRAPH_HUB_HOME": str(paths.home),
            },
        )
    # now, not when it is up: pages opened in the same second started three
    if pid := getattr(proc, "pid", 0):
        write_text_atomic(pid_path(paths), f"{pid}\n")
    return True
