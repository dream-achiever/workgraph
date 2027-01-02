# SPDX-License-Identifier: Apache-2.0
"""Auto sign-in (ADR-0077 §39.1): the CDP client, websocket framing, the
sign-in loop's stop reasons and the run/launch helpers. No real browser:
CDP HTTP and the websocket are faked or served on a local port-0 socket."""

from __future__ import annotations

import io
import json
import socket
import struct
import threading
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_cdp, siteindex_headless
from workgraph.agents.study import siteindex_store as store

REAL_LIVE_COOKIES = auto.live_cookies  # conftest stubs these per test
REAL_ALIVE = auto.Cdp.alive
ACCOUNT = "me@example.com"
SITE = {"host": "learn.example.org", "url": "https://learn.example.org/"}


# ----------------------------------------------------------- websocket


def _exact(conn: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = conn.recv(n - len(out))
        if not chunk:
            break
        out += chunk
    return out


def _read_frame(conn: socket.socket) -> bytes:
    _, b2 = _exact(conn, 2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", _exact(conn, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", _exact(conn, 8))[0]
    mask = _exact(conn, 4)
    return bytes(b ^ mask[i % 4] for i, b in enumerate(_exact(conn, n)))


def _serve(script: Callable[[socket.socket], None]) -> int:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run() -> None:
        conn, _ = srv.accept()
        try:
            script(conn)
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    return int(srv.getsockname()[1])


def _handshake(conn: socket.socket) -> None:
    head = b""
    while b"\r\n\r\n" not in head:
        head += conn.recv(1024)
    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")


# _WS does not close its socket when the handshake fails (finalizer warning)
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.filterwarnings("ignore::ResourceWarning")
def test_websocket_handshake_closed_and_refused() -> None:
    def closes(conn: socket.socket) -> None:
        conn.recv(4096)

    port = _serve(closes)
    with pytest.raises(OSError, match="closed during handshake"):
        auto._WS(f"ws://127.0.0.1:{port}/x")

    def refuses(conn: socket.socket) -> None:
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

    port = _serve(refuses)
    with pytest.raises(OSError, match="handshake refused"):
        auto._WS(f"ws://localhost:{port}/x")


def test_websocket_long_frames_fragments_and_close() -> None:
    got: list[bytes] = []

    def script(conn: socket.socket) -> None:
        _handshake(conn)
        got.append(_read_frame(conn))  # 16-bit length
        got.append(_read_frame(conn))  # 64-bit length
        big = b"y" * 70000
        conn.sendall(bytes([0x81, 127]) + struct.pack(">Q", len(big)) + big)
        # a fragmented message: binary start, continuation end; a ping between
        conn.sendall(bytes([0x01, 3]) + b"abc")
        conn.sendall(bytes([0x89, 0]))
        conn.sendall(bytes([0x80, 3]) + b"def")
        conn.sendall(bytes([0x88, 0]))  # close frame

    port = _serve(script)
    ws = auto._WS(f"ws://127.0.0.1:{port}/devtools/page/x")
    ws.send("m" * 300)
    ws.send("n" * 70000)
    assert ws.recv() == "y" * 70000
    assert ws.recv() == "abcdef"
    with pytest.raises(OSError, match="closed by browser"):
        ws.recv()
    ws.close()
    ws.close()  # a second close is harmless
    assert got == [b"m" * 300, b"n" * 70000]


def test_websocket_peer_hangs_up_mid_frame() -> None:
    def script(conn: socket.socket) -> None:
        _handshake(conn)
        conn.sendall(bytes([0x81]))

    port = _serve(script)
    ws = auto._WS(f"ws://127.0.0.1:{port}/x")
    with pytest.raises(OSError, match="websocket closed"):
        ws.recv()
    ws.close()


# ----------------------------------------------------------------- CDP


class FakeWS:
    """Replies to each sent request with an unrelated event, then its answer."""

    sent: ClassVar[list[dict[str, Any]]] = []
    result: ClassVar[dict[str, Any]] = {"ok": 1}

    def __init__(self, url: str) -> None:
        if not url:
            raise ValueError("no url")
        self.url = url
        self.queue: list[str] = []
        self.closed = False

    def send(self, text: str) -> None:
        msg = json.loads(text)
        FakeWS.sent.append(msg)
        self.queue += [
            json.dumps({"method": "Event"}),
            json.dumps({"id": msg["id"], "result": FakeWS.result}),
        ]

    def recv(self) -> str:
        return self.queue.pop(0)

    def close(self) -> None:
        self.closed = True


class HttpCdp(auto.Cdp):
    def __init__(self, routes: dict[str, Any]) -> None:
        super().__init__(port=1)
        self.routes = routes
        self.calls: list[tuple[str, str]] = []

    def _http(self, path: str, method: str = "GET") -> Any:
        self.calls.append((path, method))
        for prefix, value in self.routes.items():
            if path.startswith(prefix):
                if isinstance(value, Exception):
                    raise value
                return value
        raise OSError(f"no route {path}")


def test_cdp_http_uses_urlopen(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    class Resp(io.BytesIO):
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

    def urlopen(req: Any, timeout: float) -> Resp:
        seen.append((req.full_url, req.get_method(), timeout))
        return Resp(b"" if "close" in req.full_url else b'{"Browser": "Chrome"}')

    monkeypatch.setattr(auto.urllib.request, "urlopen", urlopen)
    cdp = auto.Cdp(port=4242)
    assert cdp._http("/json/version") == {"Browser": "Chrome"}
    assert cdp._http("/json/close/x") is None
    assert REAL_ALIVE(cdp) is True
    assert seen[0] == ("http://127.0.0.1:4242/json/version", "GET", 10)


def test_cdp_alive_tab_calls_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(siteindex_cdp, "_WS", FakeWS)
    FakeWS.sent = []
    FakeWS.result = {"result": {"value": "in"}}
    cdp = HttpCdp(
        {
            "/json/version": {"webSocketDebuggerUrl": "ws://127.0.0.1:1/b"},
            "/json/list": [
                {"id": "t1", "type": "page", "url": "https://a/",
                 "webSocketDebuggerUrl": "ws://127.0.0.1:1/t1"},
                {"id": "w", "type": "service_worker"},
            ],
            "/json/new?": {"id": "t9"},
            "/json/close/": None,
        }
    )  # fmt: skip
    assert REAL_ALIVE(cdp) is True
    assert cdp.pages() == [("t1", "https://a/")]
    assert cdp.open("https://x.org/a b") == "t9"
    assert ("/json/new?https://x.org/a%20b", "PUT") in cdp.calls
    assert cdp.run_js("t1", "1+1") == "in"
    assert FakeWS.sent[-1]["method"] == "Runtime.evaluate"
    # an unknown tab has no websocket: empty answer
    assert cdp.call("nope", "X", {}) == {}
    assert cdp.run_js("nope", "1") == ""
    FakeWS.result = {"cookies": [{"name": "sid"}, {"name": "csrf"}]}
    assert cdp.cookie_names("t1", "https://a/") == ["sid", "csrf"]
    assert cdp.browser_call("Storage.getCookies", {}) == FakeWS.result
    cdp.close("t1")
    assert ("/json/close/t1", "GET") in cdp.calls

    broken = HttpCdp({"/json/version": OSError("down"), "/json/list": OSError("x")})
    assert REAL_ALIVE(broken) is False
    assert broken.run_js("t1", "1") == ""
    assert broken.cookie_names("t1", "https://a/") == []
    broken.close("t1")  # errors are swallowed


class LiveCdp(auto.Cdp):
    def __init__(
        self,
        up: bool = True,
        browser: Any = None,
        tab: Any = "t1",
        tab_call: Any = None,
        pages: Any = None,
    ) -> None:
        super().__init__(port=1)
        self.up = up
        self.browser = browser
        self.tab = tab
        self.tab_call = tab_call
        self.page_list = pages or []
        self.closed: list[str] = []
        self.browser_calls: list[str] = []

    def alive(self) -> bool:
        return self.up

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.browser_calls.append(method)
        if isinstance(self.browser, Exception):
            raise self.browser
        return dict(self.browser or {})

    def open(self, url: str) -> str:
        if isinstance(self.tab, Exception):
            raise self.tab
        return str(self.tab)

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if isinstance(self.tab_call, Exception):
            raise self.tab_call
        return dict(self.tab_call or {})

    def close(self, tab: str) -> None:
        self.closed.append(tab)

    def pages(self) -> list[tuple[str, str]]:
        if isinstance(self.page_list, Exception):
            raise self.page_list
        return list(self.page_list)


def test_live_cookies_start_and_fallbacks() -> None:
    down = LiveCdp(up=False)
    assert REAL_LIVE_COOKIES("a.org", down) == {}
    assert REAL_LIVE_COOKIES("a.org", down, start=lambda: False) == {}

    class Starts(LiveCdp):
        def alive(self) -> bool:
            return self.up

    cdp = Starts(up=False, browser=OSError("refused"), tab_call={"cookies": []})

    def start() -> bool:
        cdp.up = True
        return True

    assert REAL_LIVE_COOKIES("a.org", cdp, start=start) == {}
    assert cdp.closed == ["t1"]  # the blank tab is closed again

    good = LiveCdp(
        browser={
            "cookies": [
                {"domain": ".a.org", "name": "sid", "value": "1", "expires": -1},
                {"domain": ".a.org", "name": "old", "value": "2", "expires": 1},
                {"domain": "b.org", "name": "other", "value": "3"},
                {"domain": "a.org", "name": "bad", "value": "x\ny"},
                {"domain": "a.org", "name": "", "value": "4"},
            ]
        }
    )
    assert REAL_LIVE_COOKIES("A.org", good) == {"sid": "1"}


def test_tab_cookies_error_paths() -> None:
    assert auto._tab_cookies(LiveCdp(tab=OSError("no")), "a.org") == {}
    assert auto._tab_cookies(LiveCdp(tab=""), "a.org") == {}
    cdp = LiveCdp(tab_call=ValueError("bad json"))
    assert auto._tab_cookies(cdp, "a.org") == {}
    assert cdp.closed == ["t1"]


def _study(paths: HubPaths, name: str = "Study") -> None:
    d = auto.profile_dir(paths)
    (d / "Default").mkdir(parents=True)
    state = {"profile": {"info_cache": {"Default": {"name": name}}}}
    (d / "Local State").write_text(json.dumps(state))


def test_profiles_from_preferences_when_missing_in_local_state(tmp_path: Path) -> None:
    root = tmp_path / "Library/Application Support/Google/Chrome"
    (root / "Default").mkdir(parents=True)
    (root / "Profile 2").mkdir()
    (root / "Profile 3").mkdir()
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"name": "Me"}, "x": 1}}})
    )
    (root / "Profile 2" / "Preferences").write_text(
        json.dumps({"profile": {"name": "Work"}, "account_info": [{"email": "w@x"}]})
    )
    (root / "Profile 3" / "Preferences").write_text(
        json.dumps({"profile": {}, "account_info": []})
    )
    found = auto.profiles(tmp_path, "Google Chrome")
    assert found["Default"] == ("Me", "")
    assert found["Profile 2"] == ("Work", "w@x")
    assert found["Profile 3"] == ("", "")
    assert auto.profile_for(tmp_path, "Google Chrome", "", "w@x") == "Profile 2"
    assert auto.profiles(tmp_path, "Safari") == {}
    assert auto.profiles(tmp_path / "none", "Google Chrome") == {}


def test_ensure_running(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert auto.ensure_running(paths, site_profile="") is False
    _study(paths)
    assert auto.ensure_running(paths, site_profile="Nope") is False
    assert auto.ensure_running(paths, site_profile="study", drv=LiveCdp()) is True
    seen: list[list[str]] = []
    ok = auto.ensure_running(
        paths,
        site_profile="Study",
        run=lambda a: seen.append(a) or 0,
        drv=LiveCdp(up=False),
    )
    assert ok is True and seen[0][:3] == ["/usr/bin/open", "-g", "-j"]


def test_quit_if_idle_and_closed_after() -> None:
    assert auto.quit_if_idle(LiveCdp(up=False)) is False
    busy = LiveCdp(pages=[("t", "https://site/")])
    assert auto.quit_if_idle(busy) is False and busy.browser_calls == []
    idle = LiveCdp(pages=[("t", "about:blank"), ("u", "")])
    assert auto.quit_if_idle(idle) is True and idle.browser_calls == ["Browser.close"]
    dropping = LiveCdp(pages=OSError("socket dropped"))
    assert auto.quit_if_idle(dropping) is True

    class Toggle(LiveCdp):
        def alive(self) -> bool:
            return self.up

    cdp = Toggle(up=False)
    with auto.closed_after(cdp):
        cdp.up = True  # the block started it
    assert cdp.browser_calls == ["Browser.close"]
    up = LiveCdp()
    with auto.closed_after(up):
        pass
    assert up.browser_calls == []


# -------------------------------------------------------------- helpers


def test_login_url_no_auto_and_start_page() -> None:
    raw = (
        '<a href="/for-teams/login">teams</a>'
        '<a href="https://learn.example.org/users/sign_in?a=1&amp;b=2">x</a>'
    )
    assert (
        auto.login_url(raw, SITE["url"])
        == "https://learn.example.org/users/sign_in?a=1&b=2"
    )
    assert auto.login_url('<a href="/login">', SITE["url"]) == (
        "https://learn.example.org/login"
    )
    assert auto.login_url('<a href="//cdn/login">', SITE["url"]) == SITE["url"]
    assert auto.no_auto("www.Sub.Example.com", ["", "example.com"]) is True
    assert auto.no_auto("example.com", ["example"]) is True
    assert auto.no_auto("example.com", ["other.org", "exam"]) is False
    site = {"host": "www.hackerearth.com", "url": "https://www.hackerearth.com/"}
    assert auto.start_page(site, "", {}) == "https://www.hackerearth.com/login/"
    mine = {"www.learn.example.org": "https://learn.example.org/me"}
    assert auto.start_page(SITE, "", mine) == "https://learn.example.org/me"
    assert auto.start_page(SITE, "", {"learn.example.org": "http://x"}) == SITE["url"]


def test_google_ready_closes_its_tab() -> None:
    drv = Script(cookies=["__Secure-3PSID"])
    assert auto.google_ready(drv) is True and drv.closed == ["t1"]
    assert auto.google_ready(Script(cookies=["NID"])) is False


class Script:
    """A driver whose replies come from lists, one per call."""

    def __init__(
        self,
        google: list[str] | None = None,
        verify: list[str] | None = None,
        click: list[str] | None = None,
        cookies: list[str] | None = None,
        tab: str = "t1",
    ) -> None:
        self.google = list(google or [])
        self.verify = list(verify or [])
        self.click = list(click or [])
        self.cookies = list(cookies or [])
        self.tab = tab
        self.closed: list[str] = []

    def open(self, url: str) -> str:
        return self.tab

    def pages(self) -> list[tuple[str, str]]:
        if self.google:
            return [("g", "https://accounts.google.com/o")]
        return [(self.tab, "https://learn.example.org/")]

    def run_js(self, tab: str, js: str) -> str:
        if tab == "g":
            return self.google.pop(0)
        if js == auto.CLICK_SITE:
            return self.click.pop(0) if self.click else "none"
        return self.verify.pop(0) if self.verify else "out"

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return list(self.cookies)

    def close(self, tab: str) -> None:
        self.closed.append(tab)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(auto, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    return now


def _sleeper(now: list[float]) -> Callable[[float], None]:
    def sleep(s: float) -> None:
        now[0] += s

    return sleep


@pytest.mark.parametrize(
    ("google", "want"),
    [(["password"], "needs-you"), (["challenge"], "needs-you"),
     (["consent"], "new-account"), (["wait", "paid"], "paid")],
)  # fmt: skip
def test_sign_in_stops_on_google_screens(
    clock: list[float], google: list[str], want: str
) -> None:
    drv = Script(google=google)
    got = auto.sign_in(SITE, ACCOUNT, drv, wait_s=60, sleep=_sleeper(clock))
    assert got == want and drv.closed == []


def test_sign_in_no_tab_paid_no_google_signed_timeout(clock: list[float]) -> None:
    sleep = _sleeper(clock)
    assert auto.sign_in({"host": "x", "url": "http://x/"}, ACCOUNT, Script()) == (
        "no-tab"
    )
    assert auto.sign_in(SITE, ACCOUNT, Script(tab="")) == "no-tab"
    assert auto.sign_in(SITE, ACCOUNT, Script(click=["paid"]), sleep=sleep) == "paid"
    # no Google button and no sign-in link past half the wait: give up
    assert auto.sign_in(SITE, ACCOUNT, Script(), wait_s=10, sleep=sleep) == "no-google"
    # signed in once a click happened and the session cookie shows, twice in a row
    drv = Script(
        verify=["out", "unknown", "unknown"], click=["google"], cookies=["sessionid"]
    )
    assert auto.sign_in(SITE, ACCOUNT, drv, wait_s=60, sleep=sleep) == "signed"
    assert drv.closed == ["t1"]
    # login links clicked forever but never signed in: timeout
    drv = Script(click=["login"] * 100)
    assert auto.sign_in(SITE, ACCOUNT, drv, wait_s=20, sleep=sleep) == "timeout"


# --------------------------------------------------------------- run_all


def test_run_all_blocked_without_account(tmp_path: Path) -> None:
    out = auto.run_all(HubPaths(tmp_path), [SITE], "")
    assert "no site account" in out["blocked"]


def test_run_all_cannot_start_study_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(siteindex_headless, "close_headless", lambda *a, **k: False)
    started: list[bool] = []
    slept: list[float] = []
    out = auto.run_all(
        HubPaths(tmp_path),
        [SITE],
        ACCOUNT,
        start=lambda: started.append(True) or True,
        sleep=slept.append,
    )
    assert "could not start the study window of Google Chrome" in out["blocked"]
    assert started == [True] and len(slept) == 15


def test_run_all_starts_window_then_needs_google(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(siteindex_headless, "close_headless", lambda *a, **k: False)
    up = [False]
    monkeypatch.setattr(auto.Cdp, "alive", lambda self: up[0])
    monkeypatch.setattr(auto.Cdp, "open", lambda self, url: "t")
    monkeypatch.setattr(auto.Cdp, "cookie_names", lambda self, t, u: [])
    monkeypatch.setattr(auto.Cdp, "close", lambda self, t: None)

    def start() -> bool:
        up[0] = True
        return True

    out = auto.run_all(HubPaths(tmp_path), [SITE], ACCOUNT, start=start)
    assert "needs Google signed in once" in out["blocked"]


def test_run_all_signs_in_skips_noauto_and_records(
    tmp_path: Path, clock: list[float]
) -> None:
    paths = HubPaths(tmp_path)
    logs: list[str] = []
    skip = {"host": "skip.example.com", "url": "https://skip.example.com/"}
    drv = Script(verify=["in", "in"], cookies=["SID"])
    out = auto.run_all(
        paths,
        [skip, SITE],
        ACCOUNT,
        drv=drv,
        noauto=["skip.example.com"],
        log=logs.append,
        sleep=_sleeper(clock),
    )
    assert out["manual"] == ["skip.example.com"]
    assert out["sites"] == {"learn.example.org": "signed"}
    assert any("no auto sign-in (site_noauto)" in m for m in logs)
    assert any("auto sign-in: signed" in m for m in logs)
    with store.connect(paths, SITE["host"]) as con:
        assert "auto" in store.get_meta(con, "signin")


def test_setup_opens_google_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(siteindex_headless, "close_headless", lambda *a, **k: False)
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        auto.window,
        "open_page",
        lambda p, url, browser, folder, run: seen.append((url, folder)) or True,
    )
    paths = HubPaths(tmp_path)
    assert auto.setup(paths) is True
    _study(paths, "Mine")
    assert auto.setup(paths, site_profile="Mine") is True
    assert seen == [
        ("https://accounts.google.com/ServiceLogin", "Default"),
        ("https://accounts.google.com/ServiceLogin", "Default"),
    ]


def test_open_for_signin_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = HubPaths(tmp_path)
    kw: dict[str, Any] = {
        "home": tmp_path,
        "browser": "Google Chrome",
        "account": ACCOUNT,
    }
    assert auto.open_for_signin(paths, "http://x/", site_profile="", **kw) == ""
    _study(paths)
    monkeypatch.setattr(auto.window, "WAIT_S", 0.0)
    got = auto.open_for_signin(
        paths, SITE["url"], site_profile="Study", drv=LiveCdp(up=False),
        run=lambda a: 0, **kw,
    )  # fmt: skip
    assert got == "study"
    # not running, the launch fails
    got = auto.open_for_signin(
        paths, SITE["url"], site_profile="Study", run=lambda a: 1,
        drv=LiveCdp(up=False), **kw,
    )  # fmt: skip
    assert got == ""
    # no driver given: a headless study Chrome is closed first
    closed: list[Any] = []
    monkeypatch.setattr(
        siteindex_headless, "close_headless", lambda *a, **k: closed.append(a)
    )
    got = auto.open_for_signin(
        paths, SITE["url"], site_profile="Study", run=lambda a: 0, **kw
    )
    assert got == "study" and closed
    # everyday profile whose open fails
    got = auto.open_for_signin(
        paths, SITE["url"], site_profile="", run=lambda a: 1, **kw
    )
    assert got == ""
