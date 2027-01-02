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
- ``OnDemand.close`` closes it after each site and when the run ends (only
  when this run started it; a study Chrome you opened yourself is left alone).
  Even headless, it is "Google Chrome" to macOS (bundle ``com.google.Chrome``,
  verified 2026-12-02): while it runs, a Dock or Spotlight launch of Chrome
  goes to it and no window opens, so it must live only while pages need it;
- it is tied to the run by a DevTools pipe (``--remote-debugging-pipe``): when
  the run's process ends in any way (a job time limit, ``kill -9``, sleep), the
  pipe closes and Chrome quits within a second (verified on Chrome 158). A
  hidden browser left by an older run, whose owner is gone, is closed at the
  start of the next run (``close_orphan``);
- a visible window opens only when you sign in (``study site signin``); a
  headless browser still running then is closed first, so the sign-in window
  is the one you see (``close_headless``).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import autosignin as auto

Log = Callable[[str], None]
START_S = 15.0  # longest wait for the headless browser to answer
STOP_S = 10.0  # longest wait for a headless browser to go away


def _ps_commands() -> str:
    try:
        return subprocess.run(
            ["/bin/ps", "-axo", "command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def yours_open(
    browser: str = "Google Chrome", ps: Callable[[], str] = _ps_commands
) -> bool:
    """Is your own ``browser`` running: its main process, not the study, a
    headless or a tool browser (those have their own ``--user-data-dir``)?

    While it runs, a Dock or Spotlight launch of Chrome goes to it, with all
    your profiles, even when a hidden study browser runs too (2026-12-15:
    ``open -a`` with both up brought your Chrome to the front). When only the
    hidden one runs, the launch went to it and no window opened."""
    exe = binary(browser)
    if exe is None:
        return True  # no such app: nothing of yours to keep reachable
    for line in ps().splitlines():
        cmd = line.strip()
        if (
            cmd.startswith(str(exe))
            and "--type=" not in cmd
            and "--headless" not in cmd
            and "--user-data-dir" not in cmd
        ):
            return True
    return False


def binary(browser: str = "Google Chrome") -> Path | None:
    """The executable of the app named ``browser`` (``site_browser``), else
    the first Chromium browser installed (``screenshot.find_browser``)."""
    for root in (Path("/Applications"), Path.home() / "Applications"):
        exe = root / f"{browser}.app" / "Contents" / "MacOS" / browser
        if exe.is_file():
            return exe
    from workgraph.agents.study.core.screenshot import find_browser

    return find_browser()


# The hidden browser holds your Google session. Google saw it as a second,
# headless browser using that session (site pages embed Google's sign-in
# frame, automatic sign-in opened its account chooser) and sent "suspicious
# sign-in" alerts, so it never talks to Google's sign-in servers at all, nor
# to any other host that gets your Google session: a reCAPTCHA or YouTube
# frame in an article sent it there too. Fonts and scripts (googleapis.com,
# gstatic.com) get no session and still load.
# Cookies stay: a page that needs Google waits for your visible window.
GOOGLE_SIGNIN = (
    "accounts.google.com",
    "accounts.youtube.com",
    "oauthaccountmanager.googleapis.com",
    "oauth2.googleapis.com",
    "google.com",
    "*.google.com",
    "youtube.com",
    "*.youtube.com",
    # your country's Google (google.co.in) holds the session too; ai.google.dev
    # and sre.google do not and still load
    *(f"{sub}google.{tld}" for tld in ("??", "co.??", "com.??") for sub in ("", "*.")),
)


def argv(exe: Path, user_data: Path, folder: str, port: int = auto.PORT) -> list[str]:
    """Headless Chrome on the study profile, DevTools on localhost only."""
    return [
        str(exe),
        "--headless=new",
        f"--user-data-dir={user_data}",
        f"--profile-directory={folder or 'Default'}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-pipe",  # lifeline: quits when the run's process ends
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--disable-sync",
        "--host-resolver-rules="
        + ",".join(f"MAP {h} ~NOTFOUND" for h in GOOGLE_SIGNIN),
        "about:blank",
    ]


def _lifeline() -> tuple[tuple[int, int], tuple[int, int]]:
    """Two pipes for Chrome's ``--remote-debugging-pipe`` (it reads fd 3 and
    writes fd 4): (Chrome's ends, ours). Chrome quits when ours close, which
    the kernel does when this process ends, however it ends. Every fd is
    close-on-exec and at least 10, so no other child inherits a pipe and the
    move to 3 and 4 in Chrome's child never overwrites one of them."""
    r_in, w_in = os.pipe()  # we write -> Chrome reads (fd 3)
    r_out, w_out = os.pipe()  # Chrome writes (fd 4) -> we read
    ends = (r_in, w_out, w_in, r_out)
    fds = [fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in ends]
    for fd in (r_in, w_in, r_out, w_out):
        os.close(fd)
    return (fds[0], fds[1]), (fds[2], fds[3])


class Spawned:
    """The started browser: the part of ``subprocess.Popen`` the run uses."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.lifeline: tuple[int, ...] = ()

    def poll(self) -> int | None:
        if self.returncode is None:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.returncode = 0
            else:
                if pid:
                    self.returncode = os.waitstatus_to_exitcode(status)
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        end = None if timeout is None else time.monotonic() + timeout
        while (code := self.poll()) is None:
            if end is not None and time.monotonic() >= end:
                raise subprocess.TimeoutExpired(str(self.pid), timeout or 0)
            time.sleep(0.05)
        return code

    def terminate(self) -> None:
        if self.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGTERM)


def _spawn(args: list[str], c_in: int, c_out: int) -> Spawned:
    """Start ``args`` with our pipe ends as its fds 3 and 4. posix_spawn's
    dup2 file actions do it in one step; ``subprocess`` with pass_fds=(3, 4)
    and a preexec dup2 failed now and then with [Errno 9] Bad file descriptor
    (it marks fds 3 and 4 inheritable before preexec_fn runs, and another
    thread can close the fd there before the fork)."""
    null = os.devnull
    actions = [
        (os.POSIX_SPAWN_OPEN, 0, null, os.O_RDONLY, 0),
        (os.POSIX_SPAWN_OPEN, 1, null, os.O_WRONLY, 0),
        (os.POSIX_SPAWN_OPEN, 2, null, os.O_WRONLY, 0),
        (os.POSIX_SPAWN_DUP2, c_in, 3),
        (os.POSIX_SPAWN_DUP2, c_out, 4),
    ]
    pid = os.posix_spawn(
        args[0],
        args,
        dict(os.environ),
        file_actions=actions,
        setsid=True,  # a Ctrl-C of the run does not reach it twice
    )
    return Spawned(pid)


def start(
    paths: HubPaths,
    browser: str,
    folder: str,
    spawn: Callable[[list[str], int, int], Any] = _spawn,
) -> Any:
    """Start the headless study browser; its process (``.lifeline`` holds our
    pipe ends), or None when no browser is installed."""
    exe = binary(browser)
    if exe is None:
        return None
    d = auto.profile_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    (c_in, c_out), ours = _lifeline()
    try:
        proc = spawn(argv(exe, d, folder), c_in, c_out)
    except BaseException:
        for fd in ours:
            os.close(fd)
        raise
    finally:
        os.close(c_in)
        os.close(c_out)
    with contextlib.suppress(AttributeError):
        proc.lifeline = ours
    return proc


def cut_lifeline(proc: Any) -> None:
    """Close our pipe ends: Chrome quits on its own."""
    for fd in getattr(proc, "lifeline", ()) or ():
        with contextlib.suppress(OSError):
            os.close(fd)
    with contextlib.suppress(AttributeError):
        proc.lifeline = ()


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


def _ps() -> list[tuple[int, int, str]]:
    try:
        done = subprocess.run(
            ["/bin/ps", "-axww", "-o", "pid=,ppid=,command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in done.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out.append((int(parts[0]), int(parts[1]), parts[2]))
    return out


def orphans(
    port: int = auto.PORT, ps: Callable[[], list[tuple[int, int, str]]] = _ps
) -> list[int]:
    """Headless study browsers on ``port`` whose owner is gone (the run that
    started them ended without closing them, so launchd, pid 1, adopted
    them). Helpers (``--type=``) are left to their browser."""
    flag = f"--remote-debugging-port={port}"
    return [
        pid
        for pid, ppid, cmd in ps()
        if ppid == 1 and "--headless" in cmd and flag in cmd and "--type=" not in cmd
    ]


def close_orphan(
    cdp: auto.Cdp | None = None,
    log: Log = lambda m: None,
    ps: Callable[[], list[tuple[int, int, str]]] = _ps,
    kill: Callable[[int, int], None] = os.kill,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Close a hidden study browser left by an ended run: while it runs,
    clicking Chrome in the Dock opens nothing. True when one was closed."""
    cdp = cdp or auto.Cdp()
    port = int(cdp.base.rsplit(":", 1)[-1])
    pids = orphans(port, ps)
    if not pids:
        return False
    with contextlib.suppress(OSError, ValueError):
        if cdp.alive():
            cdp.browser_call("Browser.close", {})
    end = clock() + STOP_S
    while clock() < end and orphans(port, ps):
        sleep(0.5)
    for pid in orphans(port, ps):  # it did not answer: end it
        with contextlib.suppress(OSError):
            kill(pid, 15)
    log(f"site index: closed a hidden study browser left by an earlier run ({pids})")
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
        yours: Callable[[], bool] | None = None,
    ) -> None:
        self.paths = paths
        # start a hidden browser only while your own Chrome runs (``yours_open``)
        self.yours = yours or (lambda: yours_open(browser))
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
        if self._up and self.started and self._ended():
            self._forget()  # a sign-in closed ours to open its window
        if self._up and not self.started and not self.cdp.alive():
            self._up = None  # your sign-in window closed: start our own
        if self._up is not None:
            return self._up
        if self.cdp.alive():  # yours (a sign-in), or another run's: reuse it
            self._up = True
            return True
        if self._sign_in_window():
            self._up = True
            return True
        if not self.yours():
            self.log(
                f"site index: the hidden study browser waits for your own "
                f"{self.browser} to be open (else a launch of it would go to "
                "the hidden one and hide your profiles); JavaScript pages and "
                "automatic sign-in wait for a later run"
            )
            self._up = False
            return False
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
            # ours ended: what answers now is a sign-in window, never closed
            # here (ionos.com, neuronpedia.org lost theirs, 2026-12-30 21:34)
            if not self._ended() and self.cdp.alive():
                self.cdp.browser_call("Browser.close", {})
        self._forget()

    def _sign_in_window(self) -> bool:
        """An automatic sign-in is opening its window: wait for that one (a
        second browser on the same profile would take it over)."""
        from workgraph.agents.study.siteindex import signin_close

        end = self.clock() + START_S
        while signin_close.driving(self.paths) and self.clock() < end:
            if self.cdp.alive():
                return True
            self.sleep(0.5)
        return False

    def _ended(self) -> bool:
        """Has the browser this run started gone away?"""
        poll = getattr(self.proc, "poll", None)
        return poll is not None and poll() is not None

    def _forget(self) -> None:
        """Let go of the browser this run started; it quits if still up."""
        proc, self.proc = self.proc, None
        if proc is not None:
            cut_lifeline(proc)  # quits even if Browser.close got no answer
        if proc is not None and hasattr(proc, "wait"):
            try:
                proc.wait(timeout=STOP_S)
            except subprocess.TimeoutExpired:
                proc.terminate()
        self.started = False
        self._up = None
