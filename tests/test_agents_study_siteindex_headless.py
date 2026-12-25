# SPDX-License-Identifier: Apache-2.0
"""Background index runs start a browser only on need, and headless (§39.6)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_headless as headless
from workgraph.agents.study import siteindex_run

REAL_LIVE = auto.live_cookies  # conftest replaces it per test, after import
REAL_START = headless.start  # (same)
REAL_CLOSE_ORPHAN = headless.close_orphan  # (same)
REAL_YOURS = headless.yours_open  # (same)


class FakeCdp(auto.Cdp):
    def __init__(self, up: bool = False, kind: str = "HeadlessChrome/158.0") -> None:
        super().__init__(1)
        self.up, self.kind, self.calls = up, kind, []

    def alive(self) -> bool:
        return self.up

    def _http(self, path: str, method: str = "GET") -> Any:
        return {"Browser": self.kind}

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(method)
        if method == "Browser.close":
            self.up = False
        if method == "Storage.getCookies":
            return {"cookies": [{"name": "sess", "value": "v", "domain": "a.dev"}]}
        return {}


def _on(cdp: FakeCdp, starts: list[int]) -> headless.OnDemand:
    def launch() -> object:
        starts.append(1)
        cdp.up = True
        return object()

    return headless.OnDemand(
        HubPaths(Path("/nonexistent")), drv=cdp, launch=launch, sleep=lambda s: None
    )


def test_argv_is_headless_on_the_study_profile_never_the_app() -> None:
    a = headless.argv(Path("/C/Chrome"), Path("/u"), "Profile 2", 9339)
    assert a[0] == "/C/Chrome" and "--headless=new" in a
    assert "--user-data-dir=/u" in a and "--profile-directory=Profile 2" in a
    assert "--remote-debugging-address=127.0.0.1" in a
    assert "/usr/bin/open" not in a  # the app (and its Dock icon) is never used


def test_nothing_starts_until_needed_then_once() -> None:
    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    assert starts == []  # created: still no browser
    assert on.up() and on.up()
    assert starts == [1] and on.started


def test_close_only_what_the_run_started() -> None:
    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    on.close()  # never started: nothing to close
    assert cdp.calls == []
    on.up()
    on.close()
    assert cdp.calls == ["Browser.close"] and not cdp.up

    yours = FakeCdp(up=True, kind="Chrome/158.0")  # a sign-in you are doing
    on2 = _on(yours, starts := [])
    assert on2.up() and starts == []
    on2.close()
    assert yours.calls == [] and yours.up


def test_no_browser_installed_means_no_start(tmp_path: Path) -> None:
    cdp = FakeCdp()
    on = headless.OnDemand(
        HubPaths(tmp_path), drv=cdp, launch=lambda: None, sleep=lambda s: None
    )
    assert on.up() is False and not on.started


def test_live_cookies_start_the_browser_only_when_asked() -> None:
    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    assert REAL_LIVE("a.dev", drv=cdp) == {} and starts == []  # no start given
    assert REAL_LIVE("a.dev", drv=cdp, start=on.up) == {"sess": "v"}
    assert starts == [1]


def test_close_headless_frees_the_profile_for_a_visible_signin() -> None:
    no_proc = lambda pattern: False  # noqa: E731
    h = FakeCdp(up=True)  # old headless: says so in its version
    assert headless.close_headless(h, sleep=lambda s: None, pgrep=no_proc)
    assert h.calls == ["Browser.close"] and not h.up
    v = FakeCdp(up=True, kind="Chrome/158.0")  # your visible sign-in window
    assert not headless.close_headless(v, sleep=lambda s: None, pgrep=no_proc)
    assert v.calls == [] and v.up


def test_new_headless_is_found_by_its_process_arguments() -> None:
    """Chrome 158's --headless=new reports a plain Chrome/158 version."""
    seen: list[str] = []
    n = FakeCdp(up=True, kind="Chrome/158.0")
    n.base = "http://127.0.0.1:9339"
    assert headless.close_headless(
        n, sleep=lambda s: None, pgrep=lambda pat: seen.append(pat) or True
    )
    assert seen == ["--headless.*--remote-debugging-port=9339"] and not n.up


def test_a_run_with_nothing_to_render_starts_no_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old run started the study Chrome up front on every run."""
    started: list[Any] = []
    monkeypatch.setattr(headless, "start", lambda *a, **k: started.append(a))
    monkeypatch.setattr(
        auto, "launch", lambda *a, **k: pytest.fail("the Chrome app was opened")
    )
    monkeypatch.setattr(
        auto, "ensure_running", lambda *a, **k: pytest.fail("eager start")
    )
    out = siteindex_run.run(HubPaths(tmp_path), today=dt.date(2026, 11, 30))
    assert started == [] and out["sites"] == {}


def test_a_skipped_site_never_starts_the_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live 2026-11-30: a skipped site with a study-profile session started
    the headless browser to read its cookies before the skip was seen."""
    from workgraph.agents.study import siteindex_signin as si

    paths = HubPaths(tmp_path)
    site = {"host": "skipped.dev", "url": "https://skipped.dev/", "seeds": []}
    si.choose(paths, "skipped.dev", "skip")
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: [site])
    read: list[str] = []
    monkeypatch.setattr(
        siteindex_run.sites, "signed_fetch", lambda *a, **k: read.append("x") or None
    )
    out = siteindex_run.run(paths, is_signed=lambda h, host: True)
    assert out["skipped"] == ["skipped.dev"] and read == []


# ---- the hidden Chrome must never outlive its run (2026-12-02) -------------
# Even headless it is "Google Chrome" to macOS: while it runs, a Dock click on
# Chrome opens no window.


def test_argv_ties_chrome_to_the_run_by_a_pipe() -> None:
    a = headless.argv(Path("/C/Chrome"), Path("/u"), "Default", 9339)
    assert "--remote-debugging-pipe" in a and "--remote-debugging-port=9339" in a


def test_start_hands_chrome_the_pipe_and_keeps_our_ends(tmp_path: Path) -> None:
    import os

    seen: dict[str, Any] = {}

    class Proc:
        pass

    def spawn(args: list[str], c_in: int, c_out: int) -> Proc:
        seen.update(args=args, fds=(c_in, c_out))
        return Proc()

    exe = tmp_path / "Chrome"
    exe.write_text("")
    real = headless.binary
    headless.binary = lambda browser="": exe  # type: ignore[assignment]
    try:
        proc = REAL_START(HubPaths(tmp_path), "Google Chrome", "Default", spawn)
    finally:
        headless.binary = real  # type: ignore[assignment]
    assert all(fd >= 10 for fd in seen["fds"])  # Chrome's ends, moved to 3 and 4
    for fd in seen["fds"]:
        with pytest.raises(OSError):
            os.fstat(fd)  # closed in the run once Chrome has them
    ours = proc.lifeline
    assert len(ours) == 2 and all(fd >= 10 for fd in ours)
    for fd in ours:
        os.fstat(fd)  # still open while the run lives
    headless.cut_lifeline(proc)
    assert proc.lifeline == ()
    for fd in ours:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_start_works_when_fds_3_and_4_are_closed(tmp_path: Path) -> None:
    """A launchd job may start with fds 3 and 4 closed. subprocess makes the
    pass_fds inheritable before preexec_fn runs, so the launch failed with
    [Errno 9] Bad file descriptor (study.log, 2026-12-09, site aced.io)."""
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(f"""
        import os, subprocess
        from pathlib import Path
        for fd in (3, 4):
            try:
                os.close(fd)
            except OSError:
                pass
        from workgraph.agents.study import siteindex_headless as h
        from workgraph.agents.context import HubPaths
        h.binary = lambda browser="": Path("/bin/sh")
        h.argv = lambda exe, d, folder, port=0: [
            "/bin/sh", "-c", "test -e /dev/fd/3 && test -e /dev/fd/4"]
        proc = h.start(HubPaths(Path({str(tmp_path)!r})), "Google Chrome", "Default")
        raise SystemExit(proc.wait())
        """)
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr


def test_close_cuts_the_lifeline_too() -> None:
    cut: list[object] = []
    cdp, proc = FakeCdp(), object()
    on = headless.OnDemand(
        HubPaths(Path("/nonexistent")),
        drv=cdp,
        launch=lambda: (setattr(cdp, "up", True), proc)[1],
        sleep=lambda s: None,
    )
    real = headless.cut_lifeline
    headless.cut_lifeline = cut.append  # type: ignore[assignment]
    try:
        on.up()
        on.close()
    finally:
        headless.cut_lifeline = real  # type: ignore[assignment]
    assert cut == [proc] and not on.started


PS = [
    (500, 1, "/A/Google Chrome --headless=new --remote-debugging-port=9339 x"),
    (501, 500, "/A/Helper --type=renderer --remote-debugging-port=9339"),
    (600, 77, "/A/Google Chrome --headless=new --remote-debugging-port=9339"),
    (700, 1, "/A/Google Chrome --remote-debugging-port=9339"),  # your window
    (800, 1, "/A/Google Chrome --headless=new --remote-debugging-port=9440"),
]


def test_orphans_are_only_ownerless_headless_browsers_on_the_port() -> None:
    assert headless.orphans(9339, lambda: PS) == [500]  # 600's run still lives


def test_close_orphan_asks_then_ends_it() -> None:
    cdp = FakeCdp(up=True)
    cdp.base = "http://127.0.0.1:9339"
    killed: list[tuple[int, int]] = []
    t = [0.0]

    def sleep(s: float) -> None:
        t[0] += s

    assert REAL_CLOSE_ORPHAN(
        cdp,
        ps=lambda: PS,  # never goes away: killed after the wait
        kill=lambda pid, sig: killed.append((pid, sig)),
        sleep=sleep,
        clock=lambda: t[0],
    )
    assert cdp.calls == ["Browser.close"] and killed == [(500, 15)]
    assert not REAL_CLOSE_ORPHAN(cdp, ps=lambda: PS[1:], kill=None)  # type: ignore[arg-type]


def test_renderer_starts_the_browser_again_after_a_close_between_sites() -> None:
    from workgraph.agents.study import siteindex_render as render

    cdp, starts = FakeCdp(), []
    on = _on(cdp, starts)
    r = render.Renderer(
        HubPaths(Path("/nonexistent")), drv=cdp, start=on.up, sleep=lambda s: None
    )
    assert r.ready() and starts == [1]
    on.close()  # between sites
    assert r.ready() and starts == [1, 1]
    failed = render.Renderer(
        HubPaths(Path("/nonexistent")),
        drv=FakeCdp(),
        start=lambda: False,
        sleep=lambda s: None,
        clock=iter(range(0, 1000, 20)).__next__,
    )
    assert not failed.ready() and not failed.ready()  # a failed start is kept


def test_a_run_sweeps_orphans_and_closes_the_browser_after_each_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    monkeypatch.setattr(headless, "close_orphan", lambda **k: events.append("sweep"))
    monkeypatch.setattr(headless.OnDemand, "close", lambda self: events.append("close"))
    sites = [
        {"host": f"s{i}.dev", "url": f"https://s{i}.dev/", "seeds": []} for i in (1, 2)
    ]
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: sites)
    monkeypatch.setattr(
        siteindex_run.crawl, "crawl", lambda *a, **k: events.append("crawl") or {}
    )
    # one site after the other (sites read at once close it when none is left
    # in flight: tests/test_agents_study_siteindex_parallel.py)
    siteindex_run.run(HubPaths(tmp_path), today=dt.date(2026, 12, 2), parallel=1)
    assert events[0] == "sweep"
    assert events[1:] == ["crawl", "close", "crawl", "close", "close"]


def test_sites_read_at_once_close_the_browser_when_none_is_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    monkeypatch.setattr(headless, "close_orphan", lambda **k: None)
    monkeypatch.setattr(headless.OnDemand, "close", lambda self: events.append("close"))
    sites = [
        {"host": f"s{i}.dev", "url": f"https://s{i}.dev/", "seeds": []} for i in (1, 2)
    ]
    monkeypatch.setattr(siteindex_run.crawl, "candidates", lambda p, **k: sites)
    monkeypatch.setattr(
        siteindex_run.crawl, "crawl", lambda *a, **k: events.append("crawl") or {}
    )
    siteindex_run.run(HubPaths(tmp_path), today=dt.date(2026, 12, 2), parallel=3)
    assert events.count("crawl") == 2
    assert events[-1] == "close"  # closed at the end of the run, always


APP = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def test_hidden_browser_waits_while_your_chrome_is_closed() -> None:
    """With only the hidden browser up, a Dock/Spotlight launch of Chrome went
    to it and none of your profiles opened (2026-12-15): it starts only while
    your own Chrome runs."""
    cdp, starts, logs = FakeCdp(), [], []

    def launch() -> object:
        starts.append(1)
        cdp.up = True
        return object()

    closed = headless.OnDemand(
        HubPaths(Path("/nonexistent")),
        drv=cdp,
        launch=launch,
        sleep=lambda s: None,
        log=logs.append,
        yours=lambda: False,
    )
    assert closed.up() is False and starts == [] and not closed.started
    assert "your own Google Chrome" in logs[0]
    cdp.up = True  # a study browser already up (yours or another run's): reuse
    reuse = headless.OnDemand(
        HubPaths(Path("/nonexistent")), drv=cdp, launch=launch, yours=lambda: False
    )
    assert reuse.up() and starts == []


def test_yours_open_counts_only_your_own_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(headless, "binary", lambda b="": Path(APP))
    study = f"{APP} --headless=new --user-data-dir=/u/siteindex/browser"
    tool = f"{APP} --user-data-dir=/tmp/playwright --remote-debugging-port=1"
    helper = f"{APP} Helper --type=renderer"
    assert REAL_YOURS(ps=lambda: f"{study}\n{tool}\n{helper}\n") is False
    assert REAL_YOURS(ps=lambda: f"{study}\n{APP}\n") is True
    assert REAL_YOURS(ps=lambda: f"{APP} --restore-last-session\n") is True
    monkeypatch.setattr(headless, "binary", lambda b="": None)
    assert REAL_YOURS(ps=lambda: "") is True  # no such app: nothing to guard
