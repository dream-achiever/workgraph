# SPDX-License-Identifier: Apache-2.0
"""The study browser for background index runs: headless, and only on need
(ADR-0077 §39.6).

A background run used to start the study Chrome (a real, if hidden, Chrome
app) at the start of every run. While it ran, macOS sent a Dock or Spotlight
launch of "Google Chrome" to it, so the person saw only the study profile.
Now:

- nothing starts up front. ``OnDemand.up`` starts a browser the first time a
  page needs one: a JavaScript-built page (``siteindex_render``) or a
  site whose session lives only in the study profile (``live_cookies``);
- that browser is Chrome's own binary with ``--headless=new`` on the study
  profile: no window, no Dock icon, no focus taken. It reads the profile's
  sessions as the visible study Chrome would;
- ``OnDemand.close`` closes it when the run ends (only when this run started
  it; a study Chrome you opened yourself is left alone);
- a visible window opens only when you sign in (``study site signin``); a
  headless browser still running then is closed first, so the sign-in window
  is the one you see (``close_headless``).
"""

from __future__ import annotations

import contextlib
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_autosignin as auto

Log = Callable[[str], None]
START_S = 15.0  # longest wait for the headless browser to answer
STOP_S = 10.0  # longest wait for a headless browser to go away


def binary(browser: str = "Google Chrome") -> Path | None:
    """The executable of the app named ``browser`` (``site_browser``), else
    the first Chromium browser installed (``screenshot.find_browser``)."""
    for root in (Path("/Applications"), Path.home() / "Applications"):
        exe = root / f"{browser}.app" / "Contents" / "MacOS" / browser
        if exe.is_file():
            return exe
    from workgraph.agents.study.screenshot import find_browser

    return find_browser()


def argv(exe: Path, user_data: Path, folder: str, port: int = auto.PORT) -> list[str]:
    """Headless Chrome on the study profile, DevTools on localhost only."""
    return [
        str(exe),
        "--headless=new",
        f"--user-data-dir={user_data}",
        f"--profile-directory={folder or 'Default'}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "about:blank",
    ]


def start(
    paths: HubPaths,
    browser: str,
    folder: str,
    popen: Callable[..., Any] = subprocess.Popen,
) -> Any:
    """Start the headless study browser; its process, or None when no
    browser is installed."""
    exe = binary(browser)
    if exe is None:
        return None
    d = auto.profile_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    return popen(
        argv(exe, d, folder),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # a Ctrl-C of the run does not reach it twice
    )


def _pgrep(pattern: str) -> bool:
    try:
        done = subprocess.run(
            ["/usr/bin/pgrep", "-f", "--", pattern],  # "--": pattern starts with -
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(done.stdout.strip())


def is_headless(cdp: auto.Cdp, pgrep: Callable[[str], bool] = _pgrep) -> bool:
    """Is the browser answering on the study port a headless one? Chrome's
    new headless mode reports a plain ``Chrome/<version>`` (verified on
    Chrome 158, 2026-11-30), so the process's own arguments decide."""
    try:
        info = cdp._http("/json/version") or {}
    except (OSError, ValueError):
        return False
    if "headless" in str(info.get("Browser") or "").lower():  # old headless
        return True
    port = cdp.base.rsplit(":", 1)[-1]
    return pgrep(f"--headless.*--remote-debugging-port={port}")


def close_headless(
    cdp: auto.Cdp | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    pgrep: Callable[[str], bool] = _pgrep,
) -> bool:
    """Close a headless study browser so a visible one can take the profile
    (a sign-in you do). True when one was closed."""
    cdp = cdp or auto.Cdp()
    if not cdp.alive() or not is_headless(cdp, pgrep):
        return False
    with contextlib.suppress(OSError, ValueError):
        cdp.browser_call("Browser.close", {})
    end = clock() + STOP_S
    while clock() < end and cdp.alive():
        sleep(0.5)
    return True


class OnDemand:
    """The study browser of one run: started headless on first need, closed
    at the end when this run started it."""

    def __init__(
        self,
        paths: HubPaths,
        browser: str = "Google Chrome",
        site_profile: str = "",
        log: Log = lambda m: None,
        drv: auto.Cdp | None = None,
        launch: Callable[[], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.paths = paths
        self.browser = browser
        self.folder = auto.study_profile(paths, site_profile) or "Default"
        self.log = log
        self.cdp = drv or auto.Cdp(auto.PORT)
        self.launch = launch or (lambda: start(paths, browser, self.folder))
        self.sleep = sleep
        self.clock = clock
        self.proc: Any = None
        self.started = False  # this run started the browser
        self._up: bool | None = None

    def up(self) -> bool:
        """Is a study browser answering (started headless once if not)?"""
        if self._up is not None:
            return self._up
        if self.cdp.alive():  # yours (a sign-in), or another run's: reuse it
            self._up = True
            return True
        self.proc = self.launch()
        ok = False
        if self.proc is not None:
            self.started = True
            end = self.clock() + START_S
            while self.clock() < end:
                if self.cdp.alive():
                    ok = True
                    break
                self.sleep(0.5)
        self.log(
            "site index: started the study browser headless (no window)"
            if ok
            else "site index: the headless study browser did not start; "
            "JavaScript pages and study-profile sessions are skipped this run"
        )
        self._up = ok
        return ok

    def close(self) -> None:
        """Close the browser when this run started it."""
        if not self.started:
            return
        with contextlib.suppress(OSError, ValueError):
            if self.cdp.alive():
                self.cdp.browser_call("Browser.close", {})
        proc, self.proc = self.proc, None
        if proc is not None and hasattr(proc, "wait"):
            try:
                proc.wait(timeout=STOP_S)
            except subprocess.TimeoutExpired:
                proc.terminate()
        self.started = False
        self._up = None
