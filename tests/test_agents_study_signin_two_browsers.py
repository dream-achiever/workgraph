# SPDX-License-Identifier: Apache-2.0
"""No suspicious Google sign-in, by design (ADR-0077 §39.1, ``core.google``):
a browser workgraph drives never reaches Google, the window you sign in to is
never driven, and Google's cookies stay in the browser."""

from __future__ import annotations

import argparse
import ast
import json
import signal
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import cli_site, cli_talks_subs
from workgraph.agents.study.core import cookies, google, windows_native
from workgraph.agents.study.siteindex import (
    autosignin,
    cdp,
    crawl,
    headless,
    signin_close,
    signin_job,
    signin_window,
    store,
)
from workgraph.agents.study.videos import talks_review

ME = "learner@example.com"
SITE = {"host": "learn.example.org", "url": "https://learn.example.org/"}
SRC = Path(__file__).resolve().parent.parent / "src" / "workgraph"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    p = HubPaths(tmp_path)
    signin_window.profile_dir(p).mkdir(parents=True)
    return p


def _lock(paths: HubPaths, pid: int = 4242) -> None:
    lock = signin_window.profile_dir(paths) / "SingletonLock"
    lock.unlink(missing_ok=True)
    lock.symlink_to(f"my-mac.local-{pid}")


def _runs(monkeypatch: pytest.MonkeyPatch, paths: HubPaths, *extra: str) -> None:
    """The study Chrome runs as pid 4242 with ``extra`` arguments."""
    _lock(paths)
    cmd = f"/A/Chrome --user-data-dir={signin_window.profile_dir(paths)} "
    monkeypatch.setattr(
        signin_window.holder, "__defaults__", (lambda pid: cmd + " ".join(extra),)
    )


def _cookie(paths: HubPaths, host: str, *names: str) -> None:
    db = signin_window.profile_dir(paths) / "Default" / "Cookies"
    db.parent.mkdir(exist_ok=True)
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE IF NOT EXISTS cookies(host_key, name, encrypted_value, value, "
        "expires_utc, last_access_utc)"
    )
    con.executemany(
        "INSERT INTO cookies VALUES (?, ?, x'00', '', 0, 1)", [(host, n) for n in names]
    )
    con.commit()
    con.close()


# ------------------------------------------ rule 1: driven = no Google
def test_every_browser_with_a_devtools_port_cannot_reach_google(
    paths: HubPaths,
) -> None:
    seen: list[list[str]] = []
    autosignin.launch(paths, "about:blank", run=lambda a: seen.append(a) or 0)
    seen.append(headless.argv(Path("/C"), Path("/p"), "Default"))
    for args in seen:
        assert any(a.startswith("--remote-debugging-port") for a in args)
        assert google.browser_flags()[0] in args
    autosignin.launch(
        paths, "about:blank", run=lambda a: seen.append(a) or 0, google=True
    )
    assert not any("host-resolver" in a for a in seen[-1])  # --google auto


def test_only_the_two_known_places_start_a_driven_browser_on_the_study_profile() -> (
    None
):
    """A new launcher must go through ``core.google.browser_flags`` too."""
    found = {
        str(p.relative_to(SRC))
        for p in (SRC / "agents" / "study").rglob("*.py")
        if "--remote-debugging-port={" in p.read_text(encoding="utf-8")
        and "browser_flags(" not in p.read_text(encoding="utf-8")
    }
    assert found == set()


def test_devtools_client_never_opens_reads_or_scripts_a_google_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    urls = {"g": "https://accounts.google.co.in/x", "s": "https://learn.example.org/"}
    tabs = [{"id": i, "url": u, "webSocketDebuggerUrl": "w"} for i, u in urls.items()]

    def http(self: Any, path: str, method: str = "GET") -> Any:
        asked.append(path)
        return tabs if path == "/json/list" else {"id": "new"}

    monkeypatch.setattr(cdp.Cdp, "_http", http)
    c = cdp.Cdp(1)
    assert c.open("https://accounts.google.com/") == "" and asked == []
    assert c._ws("g") == "" and c._ws("s") == "w"
    assert c.run_js("g", "1") == "" and c.cookie_names("g", urls["g"]) == []
    assert c.open("https://learn.example.org/") == "new"
    yours = cdp.Cdp(1, google=True)  # --google auto
    assert yours.open("https://accounts.google.com/") == "new"
    assert yours._ws("g") == "w"


# -------------------------------------- rule 2: your window is not driven
@pytest.mark.parametrize("how", ["page", "setup"])
def test_the_window_you_sign_in_to_has_no_devtools_port(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(signin_window, "WAIT_S", 0.0)
    monkeypatch.setattr(autosignin.si, "_run", lambda a: seen.append(a) or 0)
    if how == "setup":
        assert autosignin.setup(paths)
    else:
        assert signin_window.open_page(
            paths, SITE["url"], browser="Google Chrome", folder="Default",
            run=autosignin.si._run,
        )  # fmt: skip
    args = " ".join(seen[0])
    assert f"--user-data-dir={signin_window.profile_dir(paths)}" in args
    for driven in ("remote-debugging", "headless", "automation", "host-resolver"):
        assert driven not in args


def test_a_page_is_never_handed_to_the_hidden_browser(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, paths, "--headless=new")
    monkeypatch.setattr(signin_window, "WAIT_S", 0.0)
    assert not signin_window.open_page(
        paths, SITE["url"], browser="Google Chrome", folder="Default",
        run=lambda a: pytest.fail("opened in the hidden browser"),
    )  # fmt: skip
    assert signin_window.visible(paths) == 0


def test_which_browser_holds_the_profile(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert signin_window.holder(paths) == (0, "")  # no lock
    _runs(monkeypatch, paths)
    assert signin_window.visible(paths) == 4242
    # a lock left by a crash: that pid is another program now
    for other in ("", "/usr/bin/vim", f"x --user-data-dir={paths.home}/other"):
        assert signin_window.holder(paths, command=lambda pid, o=other: o) == (0, "")
    lock = signin_window.profile_dir(paths) / "SingletonLock"
    lock.unlink()
    lock.symlink_to("nonsense")
    assert signin_window.visible(paths) == 0


def test_hidden_browser_waits_while_your_window_is_open_and_starts_after(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chrome would hand the hidden browser's start to your window."""
    _runs(monkeypatch, paths)
    started: list[int] = []
    logs: list[str] = []
    on = headless.OnDemand(
        paths, log=logs.append, launch=lambda: started.append(1), yours=lambda: True,
        sleep=lambda s: None, clock=iter(range(0, 9999, 5)).__next__,
    )  # fmt: skip
    assert not on.up() and not on.up() and started == []
    assert sum("sign-in window is open" in m for m in logs) == 1
    (signin_window.profile_dir(paths) / "SingletonLock").unlink()
    on.up()
    assert started == [1]


def test_close_ends_only_the_study_chrome(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[tuple[int, int]] = []
    kill = lambda pid, sig: killed.append((pid, sig))  # noqa: E731
    assert not signin_window.close(paths, kill)
    _runs(monkeypatch, paths, "--headless=new")
    assert not signin_window.close(paths, kill) and killed == []
    _runs(monkeypatch, paths)
    assert signin_window.close(paths, kill) and killed == [(4242, signal.SIGTERM)]


# ------------------------------------------ the watcher without DevTools
class _Time:
    def __init__(self, at: dict[int, Any] | None = None) -> None:
        self.t, self.at = 0.0, at or {}

    def sleep(self, s: float) -> None:
        self.t += s
        for when in [w for w in self.at if w <= self.t]:
            self.at.pop(when)()


def _watch(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    at: dict[int, Any] | None = None,
    windows: Any = lambda pid: 1,
    **kw: Any,
) -> tuple[str, float, list[int]]:
    t, closed = _Time(at), []
    monkeypatch.setattr(signin_window, "windows", windows)
    monkeypatch.setattr(signin_window, "close", lambda p: closed.append(1))
    why = signin_close.watch_window(paths, sleep=t.sleep, clock=lambda: t.t, **kw)
    return why, t.t, closed


def _opened(paths: HubPaths, **hosts: list[str]) -> None:
    data = {"hosts": {h.replace("_", "."): n for h, n in hosts.items()}}
    signin_window.state_path(paths).write_text(json.dumps(data))


def test_watcher_closes_after_a_new_session_cookie_on_every_site(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, paths)
    _cookie(paths, "a.example.org", "old_session")  # there before you signed in
    _opened(paths, a_example_org=["old_session"], accounts_google_com=[])
    why, t, closed = _watch(
        paths,
        monkeypatch,
        {
            60: lambda: _cookie(paths, "a.example.org", "user_session"),
            120: lambda: _cookie(paths, ".google.com", "SID"),
        },
    )
    assert (why, closed) == ("signed", [1]) and t >= 120 + signin_close.GRACE_S


def test_watcher_sees_an_expired_session_renewed_under_the_same_name(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, paths)
    _opened(paths, a_example_org=["auth-session"])
    _cookie(paths, "a.example.org", "auth-session")
    db = signin_window.profile_dir(paths) / "Default" / "Cookies"
    why, t, _ = _watch(
        paths,
        monkeypatch,
        {
            30: db.unlink,  # the site clears the expired one
            90: lambda: _cookie(paths, "a.example.org", "auth-session"),
        },
    )
    assert why == "signed" and t >= 90


def test_watcher_closes_when_no_window_is_left_but_not_when_unknown(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, paths)
    _opened(paths, a_example_org=[])
    assert _watch(paths, monkeypatch, windows=lambda pid: 0)[0] == "no-tabs"
    why, t, _ = _watch(paths, monkeypatch, windows=lambda pid: None, cap_s=300)
    assert why == "timeout" and t >= 300


def test_watcher_cap_counts_from_the_last_page_opened(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, paths)
    _opened(paths, a_example_org=[])
    more = {200: lambda: _opened(paths, a_example_org=[], b_example_org=[])}
    why, t, _ = _watch(paths, monkeypatch, more, cap_s=300)
    assert why == "timeout" and t >= 500


def test_watcher_stops_when_you_quit_chrome(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _opened(paths, a_example_org=[])
    why, _, closed = _watch(paths, monkeypatch)
    assert why == "gone" and closed == []
    assert signin_window.opened(paths) == {}  # the next window starts clean


def test_serve_picks_the_watcher_for_the_window(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(signin_close, "watch_window", lambda p, log: "window")
    monkeypatch.setattr(signin_close, "watch", lambda drv, **k: f"driven {drv.google}")
    assert signin_close.serve(paths) == "driven False"
    _opened(paths, a_example_org=[])
    assert signin_close.serve(paths) == "window"


def test_window_count_answers_on_this_mac() -> None:
    got = windows_native.count(1)  # launchd has no window
    assert got in (0, None)


# ------------------------------------------ rule 3: cookies stay inside
def test_google_cookies_leave_the_browser_only_when_asked_for(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cookie(paths, ".youtube.com", "SID")
    monkeypatch.setattr(cookies, "_values", lambda found, key, v: {"SID": "x"})
    got = {
        flag: cookies.for_host(
            paths.home, "www.youtube.com", password=lambda b: "k", google=flag
        )
        for flag in (False, True)
    }
    assert got == {False: {}, True: {"SID": "x"}}


def test_callers_that_ask_for_google_cookies_are_known() -> None:
    """A new ``for_host(..., google=True)`` needs a decision, not a copy."""
    found = {
        p.name
        for p in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and "for_host" in ast.unparse(node.func)
        and any(k.arg == "google" for k in node.keywords)
    }
    assert found == {"bookmarks_readers.py", "talks.py", "youtube_subs.py"}


@pytest.mark.parametrize("on", [False, True])
def test_talks_job_unsubscribes_only_with_google_auto(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(talks_review, "refresh", lambda *a, **k: {})
    monkeypatch.setattr(
        talks_review, "review", lambda *a, **k: seen.append(k["unsubscribe"]) or {}
    )
    cfg = cfgmod.StudyConfig(talks_unsubscribe=True, site_google_auto=on)
    cli_talks_subs.scheduled(paths, cfg, None, lambda m: None)
    assert seen == [on]


# ------------------------------------------------- `signin --auto` itself
class _Hidden:
    """``check_sessions``'s answer, and what was opened after it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, out: dict[str, Any]) -> None:
        self.opened: list[str] = []
        self.watchers = 0
        sites = [SITE, {"host": "b.example.org", "url": "http://b.example.org/"}]
        monkeypatch.setattr(crawl, "candidates", lambda p: sites)
        monkeypatch.setattr(signin_job, "check_sessions", lambda *a, **k: out)
        monkeypatch.setattr(
            autosignin, "run_all", lambda *a, **k: pytest.fail("drove a window")
        )
        monkeypatch.setattr(autosignin, "open_for_signin", self.open)
        monkeypatch.setattr(signin_close, "start", self.watch)
        monkeypatch.setattr("workgraph.agents.study.feeds.fetch", lambda u: b"")

    def open(self, paths: HubPaths, url: str, **kw: Any) -> str:
        self.opened.append(url)
        return "study"

    def watch(self, paths: HubPaths) -> bool:
        self.watchers += 1
        return True


def _auto(paths: HubPaths, **cfg: Any) -> int:
    args = argparse.Namespace(auto="example.org", limit=9, allow_new=False, wait=1.0)
    return cli_site._auto_signin(
        args, paths, cfgmod.StudyConfig(**({"site_account": ME} | cfg))
    )


def test_auto_looks_hidden_then_opens_the_rest_in_your_window(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    h = _Hidden(
        monkeypatch, {"sites": {SITE["host"]: "signed", "b.example.org": "needs-you"}}
    )
    assert _auto(paths) == 0
    assert h.opened == ["https://b.example.org/"] and h.watchers == 1
    state = signin_job._load(paths)
    assert state[SITE["host"]]["signed"] and state["b.example.org"]["opened"]
    assert "signed in to 1 of 2 sites" in capsys.readouterr().out


def test_auto_opens_pages_even_when_sessions_cannot_be_checked(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    h = _Hidden(monkeypatch, {"blocked": "no browser"})
    assert _auto(paths) == 0
    assert len(h.opened) == 2 and "not checked (no browser)" in capsys.readouterr().out


def test_auto_again_opens_no_second_tab(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    h = _Hidden(monkeypatch, {"blocked": "your sign-in window is open", "later": True})
    _runs(monkeypatch, paths)
    _opened(paths, learn_example_org=[])
    assert _auto(paths) == 0
    assert h.opened == ["https://b.example.org/"]
    assert "open already" in capsys.readouterr().out


def test_auto_signed_everywhere_opens_nothing(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = {SITE["host"]: "signed", "b.example.org": "signed"}
    h = _Hidden(monkeypatch, {"sites": done})
    assert _auto(paths) == 0 and h.opened == [] and h.watchers == 0


def test_auto_without_an_account_says_so(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = _Hidden(monkeypatch, {"sites": {}})
    assert _auto(paths, site_account="") == 2 and h.opened == []


def test_sessions_are_never_checked_in_a_visible_window(paths: HubPaths) -> None:
    out = autosignin.run_all(paths, [SITE], ME, google=False)
    assert "hidden browser only" in out["blocked"]


def test_check_waits_for_your_open_window(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, paths)
    monkeypatch.setattr(
        headless.OnDemand, "up", lambda self: pytest.fail("took the profile")
    )
    assert signin_job.check_sessions(paths, [SITE], ME)["later"]


def test_open_hosts_counts_only_while_the_window_runs(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.root(paths).mkdir(parents=True, exist_ok=True)
    _opened(paths, a_example_org=[])
    assert signin_window.open_hosts(paths) == set()
    _runs(monkeypatch, paths)
    assert signin_window.open_hosts(paths) == {"a.example.org"}
