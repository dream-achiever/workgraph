# SPDX-License-Identifier: Apache-2.0
"""The window you sign in to: an ordinary Chrome nobody drives.

workgraph's study profile (``siteindex/browser``) is used by two browsers,
one at a time (ADR-0077 §39.1):

- the **hidden** one (``siteindex.headless``) is driven over DevTools and
  cannot reach Google (``core.google``);
- **this** one is yours. It has no DevTools port, so a site or Google sees a
  person in Chrome, not a program. You can use "Continue with Google" here.

Without DevTools workgraph still has to know when you are done:

- which sites: it notes each page it opens (``signin-window.json``) with the
  cookie names the site had then;
- signed in: a new session cookie *name* in the profile's cookie file (names
  are not encrypted; no value is read);
- closed: macOS says the process has no window left
  (``core.windows_native``).

It is closed as a log-out would close it (SIGTERM: Chrome saves the cookies
and quits), and only after its process is checked to be the study Chrome.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study.core import cookies, windows_native
from workgraph.agents.study.siteindex import store
from workgraph.state import read_json, write_text_atomic

STATE = "signin-window.json"
WAIT_S = 10.0  # for the hidden browser to let go of the profile, or ours to show
Runner = Callable[[list[str]], int]


def state_path(paths: HubPaths) -> Path:
    return store.root(paths) / STATE


def profile_dir(paths: HubPaths) -> Path:
    return store.root(paths) / "browser"


# ------------------------------------------------------- which browser runs
def _command(pid: int) -> str:
    try:
        return subprocess.run(
            ["/bin/ps", "-ww", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def holder(
    paths: HubPaths, command: Callable[[int], str] = _command
) -> tuple[int, str]:
    """``(pid, command)`` of the Chrome that holds the study profile, from
    Chrome's own lock (``SingletonLock`` -> ``host-pid``); ``(0, "")`` when
    none does. A lock a crash left names a dead or another process."""
    try:
        pid = int(os.readlink(profile_dir(paths) / "SingletonLock").rpartition("-")[2])
    except (OSError, ValueError):
        return 0, ""
    cmd = command(pid)
    if not re.search(
        re.escape(f"--user-data-dir={profile_dir(paths)}") + r"(\s|$)", cmd
    ):
        return 0, ""
    return pid, cmd


def visible(paths: HubPaths) -> int:
    """The pid of a study Chrome with a window of yours; 0 when none runs or
    the hidden one does."""
    pid, cmd = holder(paths)
    return pid if pid and "--headless" not in cmd else 0


# ------------------------------------------------------------ opened pages
def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def _load(paths: HubPaths) -> dict[str, list[str]]:
    data = read_json(state_path(paths), default={})
    got = data.get("hosts") if isinstance(data, dict) else None
    return {str(h): list(n) for h, n in got.items()} if isinstance(got, dict) else {}


def opened(paths: HubPaths) -> dict[str, set[str]]:
    """Sites opened in the window for you -> their cookie names at that time."""
    return {h: set(n) for h, n in _load(paths).items()}


def open_hosts(paths: HubPaths) -> set[str]:
    """Sites that wait in your open window now (none when it is closed)."""
    return set(_load(paths)) if visible(paths) else set()


def forget(paths: HubPaths) -> None:
    with contextlib.suppress(OSError):
        state_path(paths).unlink()


def cookie_names(paths: HubPaths, host: str) -> set[str] | None:
    """Names of ``host``'s cookies in the study profile's files, those of its
    parent domains too (``accounts.google.com`` signs in with ``.google.com``
    cookies); None when they cannot be read just now (Chrome is writing)."""
    labels = host.split(".")
    domains = [".".join(labels[i:]) for i in range(max(1, len(labels) - 1))]
    now = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US
    out: set[str] = set()
    base = profile_dir(paths)
    for folder in (base / "Default", *sorted(base.glob("Profile *"))):
        for db in (folder / "Cookies", folder / "Network" / "Cookies"):
            if not db.is_file():
                continue
            try:
                for d in domains:
                    out |= {r[0] for r in cookies.rows(db, d, now)[1]}
            except sqlite3.Error:
                return None
    return out


# ------------------------------------------------------------- open, close
def argv(paths: HubPaths, url: str, browser: str, folder: str) -> list[str]:
    """``open`` for an ordinary Chrome on the study profile: no DevTools port,
    no automation flag. A second call adds a tab to the window that runs."""
    return [
        "/usr/bin/open",
        "-na",
        browser,
        "--args",
        f"--user-data-dir={profile_dir(paths)}",
        f"--profile-directory={folder or 'Default'}",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    ]


def open_page(
    paths: HubPaths,
    url: str,
    *,
    browser: str,
    folder: str,
    run: Runner,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Open ``url`` in your sign-in window (started when it does not run).
    The caller closes the hidden browser first (``headless.close_headless``);
    this waits until it has let go of the profile, or Chrome would hand the
    page to it."""
    from workgraph.agents.study.siteindex import signin_close

    with signin_close.busy(paths):  # an index run does not start a hidden one now
        end = clock() + WAIT_S
        while holder(paths)[0] and not visible(paths):
            if clock() >= end:
                return False  # still the hidden one: never open a page in it
            sleep(0.25)
        fresh = not visible(paths)
        hosts = {} if fresh else _load(paths)
        host = host_of(url)
        hosts.setdefault(host, sorted(cookie_names(paths, host) or ()))
        if run(argv(paths, url, browser, folder)) != 0:
            return False
        state_path(paths).parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(state_path(paths), json.dumps({"hosts": hosts}, indent=1))
        end = clock() + WAIT_S
        while fresh and not visible(paths) and clock() < end:
            sleep(0.25)
    return True


def close(paths: HubPaths, kill: Callable[[int, int], None] = os.kill) -> bool:
    """Close your sign-in window; True when one was open."""
    pid = visible(paths)
    forget(paths)
    if not pid:
        return False
    with contextlib.suppress(OSError):
        kill(pid, signal.SIGTERM)
    return True


def windows(pid: int) -> int | None:
    return windows_native.count(pid)
