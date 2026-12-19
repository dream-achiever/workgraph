# SPDX-License-Identifier: Apache-2.0
"""Auto sign-in with Continue with Google over CDP (ADR-0077 §39.1).

No real browser: a fake driver plays the site page, Google's chooser and the
session cookie. No AppleScript anywhere.
"""

from __future__ import annotations

import json
import shutil
import socket
import struct
import subprocess
import threading
from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cookies
from workgraph.agents.study import siteindex_autosignin as auto

ACCOUNT = "learner@example.com"
REAL_LIVE_COOKIES = auto.live_cookies  # conftest stubs it per test
SITE = {"host": "learn.example.org", "url": "https://learn.example.org/"}


class FakeDriver:
    def __init__(self, google: list[str], google_signed: bool = True) -> None:
        self.tabs: dict[str, str] = {}
        self.google = list(google)
        self.google_signed = google_signed
        self.signed = False
        self.closed: list[str] = []
        self.js: list[tuple[str, str]] = []

    def open(self, url: str) -> str:
        tab = f"t{len(self.tabs)}"
        self.tabs[tab] = url
        return tab

    def pages(self) -> list[tuple[str, str]]:
        return list(self.tabs.items())

    def run_js(self, tab: str, js: str) -> str:
        self.js.append((tab, js))
        if "accounts.google.com" in self.tabs[tab]:
            reply = self.google.pop(0) if self.google else "wait"
            if reply in ("picked", "continued"):
                self.signed = True
                del self.tabs[tab]  # Google hands back to the site
            return reply
        if "userStatus" in js:  # VERIFY on the rendered site page
            return "in" if self.signed else "out"
        if js == auto.CLICK_SITE:
            self.tabs["g"] = "https://accounts.google.com/o/oauth2/v2/auth"
            return "google"
        return "none"

    def cookie_names(self, tab: str, url: str) -> list[str]:
        if "accounts.google.com" in url:
            return ["__Secure-1PSID", "NID"] if self.google_signed else ["NID"]
        return ["_session_id", "_ga"] if self.signed else ["_ga", "csrftoken"]

    def close(self, tab: str) -> None:
        self.closed.append(tab)


def _one(drv: FakeDriver, **kw: object) -> str:
    return auto.sign_in(SITE, ACCOUNT, drv, sleep=lambda s: None, wait_s=5, **kw)  # type: ignore[arg-type]


def test_clicks_google_then_picks_account_and_closes_tab() -> None:
    drv = FakeDriver(["picked"])
    assert _one(drv) == "signed"
    assert "t0" in drv.closed


def test_stops_on_password_or_code() -> None:
    assert _one(FakeDriver(["password"])) == "needs-you"
    assert _one(FakeDriver(["challenge"])) == "needs-you"


def test_new_account_needs_permission() -> None:
    assert _one(FakeDriver(["consent"])) == "new-account"


def test_account_and_permission_reach_the_google_step() -> None:
    drv = FakeDriver(["picked"])
    _one(drv, allow_new=True)
    code = next(js for tab, js in drv.js if tab == "g")
    assert json.dumps(ACCOUNT) in code and code.endswith("true)")


def test_login_url_from_home_page() -> None:
    raw = '<a class="x" href="/users/sign_in?next=%2F">Log in</a>'
    assert (
        auto.login_url(raw, SITE["url"])
        == "https://learn.example.org/users/sign_in?next=%2F"
    )
    assert auto.login_url("", SITE["url"]) == SITE["url"]
    assert auto.login_url('<a href="javascript:x/login">', SITE["url"]) == SITE["url"]


def test_blocked_until_setup(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert "site account" in auto.run_all(paths, [SITE], "")["blocked"]
    out = auto.run_all(paths, [SITE], ACCOUNT, drv=FakeDriver([], google_signed=False))
    assert "--setup" in out["blocked"]
    out = auto.run_all(paths, [SITE], ACCOUNT, drv=FakeDriver(["picked"]))
    assert out["sites"] == {"learn.example.org": "signed"}


def test_launch_uses_own_profile_on_localhost(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    auto.launch(HubPaths(tmp_path), "about:blank", run=lambda a: seen.append(a) or 0)
    argv = " ".join(seen[0])
    assert f"--user-data-dir={auto.profile_dir(HubPaths(tmp_path))}" in argv
    assert "--remote-debugging-address=127.0.0.1" in argv
    assert "osascript" not in argv


def test_cookie_stores_include_study_profile(tmp_path: Path) -> None:
    db = auto.profile_dir(HubPaths(tmp_path)) / "Default" / "Cookies"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    assert ("Chrome", db) in cookies.stores(tmp_path)
    assert ("Chrome", db) not in cookies.stores(tmp_path, "Profile 9")


def test_websocket_round_trip() -> None:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve() -> None:
        conn, _ = srv.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
        _, b2 = conn.recv(2)
        n = b2 & 0x7F
        mask = conn.recv(4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(conn.recv(n)))
        reply = data.upper() * 30  # > 125 bytes: 16-bit length frame
        conn.sendall(bytes([0x81, 126]) + struct.pack(">H", len(reply)) + reply)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    ws = auto._WS(f"ws://127.0.0.1:{port}/devtools/page/x")
    ws.send('{"id":1}')
    assert ws.recv() == '{"ID":1}' * 30
    ws.close()
    srv.close()


def test_websocket_refuses_other_hosts() -> None:
    try:
        auto._WS("ws://example.org:9222/x")
    except ValueError:
        return
    raise AssertionError("must refuse non-local CDP")


def _chrome(home: Path, who: str = ACCOUNT) -> Path:
    root = home / "Library/Application Support/Google/Chrome"
    (root / "Default" / "Network").mkdir(parents=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": who}}}})
    )
    return root


def test_profile_for_finds_the_google_signed_in_profile(tmp_path: Path) -> None:
    _chrome(tmp_path, who="Learner@Example.com")
    assert auto.profile_for(tmp_path, "Google Chrome", ACCOUNT) == "Default"
    assert auto.profile_for(tmp_path, "Google Chrome", "other@example.com") == ""
    assert auto.profile_for(tmp_path, "Safari", ACCOUNT) == ""


def test_open_site_uses_the_signed_in_profile() -> None:
    from workgraph.agents.study import siteindex_signin as si

    seen: list[list[str]] = []
    si.open_site(SITE["url"], "Google Chrome", lambda a: seen.append(a) or 0, "Default")
    assert seen[0][:3] == ["/usr/bin/open", "-na", "Google Chrome"]
    assert "--profile-directory=Default" in seen[0]
    si.open_site(SITE["url"], "Google Chrome", lambda a: seen.append(a) or 0)
    assert seen[1] == ["/usr/bin/open", "-a", "Google Chrome", SITE["url"]]


def test_profile_by_name_folder_email_or_account(tmp_path: Path) -> None:
    root = _chrome(tmp_path)
    state = json.loads((root / "Local State").read_text())
    state["profile"]["info_cache"]["Profile 4"] = {
        "name": "My Automation",
        "user_name": "",
    }
    (root / "Local State").write_text(json.dumps(state))
    find = auto.profile_for
    assert find(tmp_path, "Google Chrome", "my automation") == "Profile 4"
    assert find(tmp_path, "Google Chrome", "Profile 4") == "Profile 4"
    assert find(tmp_path, "Google Chrome", "", ACCOUNT) == "Default"
    assert find(tmp_path, "Google Chrome", "nope", ACCOUNT) == "Default"
    assert find(tmp_path, "Google Chrome", "nope") == ""


def test_new_profile_found_before_chrome_saves_local_state(tmp_path: Path) -> None:
    root = _chrome(tmp_path)
    (root / "Profile 12").mkdir()
    prefs = {"profile": {"name": "My Automation"}, "account_info": [{"email": "a@b.c"}]}
    (root / "Profile 12" / "Preferences").write_text(json.dumps(prefs))
    assert auto.profiles(tmp_path, "Google Chrome")["Profile 12"] == (
        "My Automation",
        "a@b.c",
    )
    assert auto.profile_for(tmp_path, "Google Chrome", "My Automation") == "Profile 12"


def test_site_profile_round_trips_in_config(tmp_path: Path) -> None:
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    assert cfg.site_profile == ""
    cfg.site_profile = "My Automation"
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).site_profile == "My Automation"


def _study(paths: HubPaths, name: str = "My Automation") -> None:
    d = auto.profile_dir(paths)
    (d / "Default").mkdir(parents=True)
    state = {
        "profile": {"info_cache": {"Default": {"name": name, "user_name": ACCOUNT}}}
    }
    (d / "Local State").write_text(json.dumps(state))


class _DeadCdp(auto.Cdp):
    def alive(self) -> bool:
        return False


def test_site_profile_inside_study_chrome_is_used_for_signin(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _study(paths)
    assert auto.study_profile(paths, "my automation") == "Default"
    assert auto.study_profile(paths, "Other") == ""
    seen: list[list[str]] = []
    got = auto.open_for_signin(
        paths,
        SITE["url"],
        home=tmp_path,
        browser="Google Chrome",
        site_profile="My Automation",
        account=ACCOUNT,
        run=lambda a: seen.append(a) or 0,
        drv=_DeadCdp(),
    )
    argv = " ".join(seen[0])
    assert got == "study"
    assert f"--user-data-dir={auto.profile_dir(paths)}" in argv
    assert "--profile-directory=Default" in argv and SITE["url"] in argv


def test_without_study_profile_opens_everyday_profile(tmp_path: Path) -> None:
    _chrome(tmp_path)
    seen: list[list[str]] = []
    got = auto.open_for_signin(
        HubPaths(tmp_path),
        SITE["url"],
        home=tmp_path,
        browser="Google Chrome",
        site_profile="",
        account=ACCOUNT,
        run=lambda a: seen.append(a) or 0,
        drv=_DeadCdp(),
    )
    assert got == "everyday"
    assert "--profile-directory=Default" in seen[0]
    assert not any(a.startswith("--user-data-dir") for a in seen[0])


def test_launch_skips_the_profile_picker(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    auto.launch(HubPaths(tmp_path), "about:blank", run=lambda a: seen.append(a) or 0)
    assert "--profile-directory=Default" in seen[0]


def test_one_slow_site_does_not_stop_the_rest(tmp_path: Path) -> None:
    class Slow(FakeDriver):
        def open(self, url: str) -> str:
            if "slow" in url:
                raise TimeoutError("timed out")
            return super().open(url)

    slow = {"host": "slow.example.org", "url": "https://slow.example.org/"}
    out = auto.run_all(HubPaths(tmp_path), [slow, SITE], ACCOUNT, drv=Slow(["picked"]))
    assert out["sites"] == {
        "slow.example.org": "timeout",
        "learn.example.org": "signed",
    }


def test_live_cookies_from_running_study_chrome() -> None:
    class Live(auto.Cdp):
        def alive(self) -> bool:
            return True

        def browser_call(self, method: str, params: dict) -> dict:  # type: ignore[type-arg]
            assert method == "Storage.getCookies"
            return {
                "cookies": [
                    {
                        "name": "_s",
                        "value": "v",
                        "domain": ".learn.example.org",
                        "expires": -1,
                    },
                    {
                        "name": "old",
                        "value": "x",
                        "domain": "learn.example.org",
                        "expires": 1,
                    },
                    {
                        "name": "x",
                        "value": "y",
                        "domain": ".other.example.com",
                        "expires": -1,
                    },
                ]
            }

    assert REAL_LIVE_COOKIES("learn.example.org", Live()) == {"_s": "v"}


def test_live_cookies_through_a_tab_when_chrome_refuses_the_browser_call() -> None:
    """Newer Chrome answers Storage.getCookies on the browser target with an
    error; the cookies are asked through a blank tab, which is closed again."""
    seen: list[str] = []

    class Refusing(auto.Cdp):
        def alive(self) -> bool:
            return True

        def browser_call(self, method: str, params: dict) -> dict:  # type: ignore[type-arg]
            return {}  # the error reply carries no result

        def open(self, url: str) -> str:
            seen.append(f"open {url}")
            return "t1"

        def call(self, tab: str, method: str, params: dict) -> dict:  # type: ignore[type-arg]
            seen.append(f"{method} {params['urls'][0]}")
            jar = {"name": "_s", "value": "v", "domain": ".learn.example.org"}
            return {"cookies": [{**jar, "expires": -1}]}

        def close(self, tab: str) -> None:
            seen.append(f"close {tab}")

    assert REAL_LIVE_COOKIES("learn.example.org", Refusing()) == {"_s": "v"}
    assert seen == [
        "open about:blank",
        "Network.getCookies https://learn.example.org/",
        "close t1",
    ]


def test_ensure_running_starts_hidden_only_when_configured(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    seen: list[list[str]] = []
    run = lambda a: seen.append(a) or 0  # noqa: E731
    assert not auto.ensure_running(
        paths, site_profile="My Automation", run=run, drv=_DeadCdp()
    )
    _study(paths)
    assert auto.ensure_running(
        paths, site_profile="My Automation", run=run, drv=_DeadCdp()
    )
    assert seen[0][:4] == ["/usr/bin/open", "-g", "-j", "-na"]


def test_session_cookie_alone_is_not_signed_in() -> None:
    """dev.to/GitHub set a session cookie for signed-out visitors too."""

    class Anonymous(FakeDriver):
        def cookie_names(self, tab: str, url: str) -> list[str]:
            return ["_Devto_Forem_Session"]  # looks signed, page says logged-out

    assert _one(Anonymous(["consent"])) != "signed"
    assert _one(Anonymous([])) == "timeout"


def test_gate_trusts_a_verified_auto_signin_over_a_cached_home_page(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_signin as si
    from workgraph.agents.study import siteindex_store as store

    paths = HubPaths(tmp_path)
    si.choose(paths, SITE["host"], "signin")  # a site you want signed
    cached = b'<a href="/enter">Log in</a>'  # same HTML for everyone
    args = (paths, SITE, True, lambda u: cached, lambda u: cached)
    assert si.gate(*args, today="2026-11-28") == "needs"
    with store.connect(paths, SITE["host"]) as con:
        store.set_meta(con, "signin", {"auto": "2026-11-28"})
    assert si.gate(*args, today="2026-11-28") == "signed"
    assert si.gate(*args, today="2027-02-01") == "needs"  # too old: check again


def test_no_auto_matches_hosts_and_name_parts() -> None:
    pats = ["linkedin.com", "github.com", "amazon", "aws", "digitalocean.com"]
    for host in (
        "www.linkedin.com",
        "github.com",
        "gist.github.com",
        "aws.amazon.com",
        "developer.amazon.com",
        "amazon.in",
        "docs.aws.example.org",
        "www.digitalocean.com",
    ):
        assert auto.no_auto(host, pats), host
    for host in ("leetcode.com", "notgithub.com", "amazonaws-study.dev", "dev.to"):
        assert not auto.no_auto(host, pats), host


def test_excluded_sites_are_never_opened(tmp_path: Path) -> None:
    drv = FakeDriver(["picked"])
    gh = {"host": "github.com", "url": "https://github.com/"}
    out = auto.run_all(
        HubPaths(tmp_path), [gh, SITE], ACCOUNT, drv=drv, noauto=["github.com"]
    )
    assert out["manual"] == ["github.com"]
    assert out["sites"] == {"learn.example.org": "signed"}
    assert not any("github.com/" in u for u in drv.tabs.values())


def test_hackerearth_starts_at_the_developer_login() -> None:
    he = {"host": "www.hackerearth.com", "url": "https://www.hackerearth.com/"}
    home = '<a href="https://app.hackerearth.com/recruiters/login/">Login</a>'
    assert auto.start_page(he, home, {}) == "https://www.hackerearth.com/login/"
    mine = {"hackerearth.com": "https://www.hackerearth.com/login/?next=/practice"}
    assert auto.start_page(he, home, mine) == mine["hackerearth.com"]


def test_login_url_skips_recruiter_and_business_logins() -> None:
    raw = (
        '<a href="https://app.example.org/recruiters/login/">Hire</a>'
        '<a href="/business/login">Teams</a><a href="/login">Log in</a>'
    )
    assert auto.login_url(raw, SITE["url"]) == "https://learn.example.org/login"
    only = '<a href="https://app.example.org/recruiters/login/">Login</a>'
    assert auto.login_url(only, SITE["url"]) == SITE["url"]


def test_noauto_and_login_round_trip_in_config(tmp_path: Path) -> None:
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(tmp_path)
    cfg = cfgmod.load(paths)
    cfg.site_noauto = ["amazon", "linkedin.com"]
    cfg.site_login = {"hackerearth.com": "https://www.hackerearth.com/login/"}
    cfgmod.save(paths, cfg)
    back = cfgmod.load(paths)
    assert back.site_noauto == ["amazon", "linkedin.com"]
    assert back.site_login == cfg.site_login


# -- never subscribe, start a trial or pay (ADR-0090) ---------------------------


class PaywallSite(FakeDriver):
    def run_js(self, tab: str, js: str) -> str:
        if js == auto.CLICK_SITE:
            self.js.append((tab, js))
            return "paid"
        return super().run_js(tab, js)


def test_stops_when_google_or_the_site_asks_for_money() -> None:
    assert _one(FakeDriver(["paid"]), allow_new=True) == "paid"
    assert _one(PaywallSite([])) == "paid"


_NODE = shutil.which("node")


def _run_js(script: str, els: list[str], body: str = "", path: str = "/") -> str:
    """Run a click script against a tiny fake page; '<result> <clicked text>'."""
    page = (
        "let clicked = '';"
        "const el = t => ({innerText: t, title: '', getAttribute: () => null,"
        " querySelectorAll: () => [],"
        " getBoundingClientRect: () => ({width: 1, height: 1}),"
        " click() { clicked = t; }});"
        f"const els = {json.dumps(els)}.map(el);"
        "globalThis.document = {querySelectorAll: () => els, querySelector: () => null,"
        f" body: {{innerText: {json.dumps(body)}}}}};"
        f"globalThis.location = {{pathname: {json.dumps(path)}}};"
        f"const r = {script};"
        "console.log(r + ' ' + clicked);"
    )
    done = subprocess.run(
        [str(_NODE), "-e", page], capture_output=True, text=True, timeout=20
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.skipif(_NODE is None, reason="node not installed")
def test_click_scripts_never_press_a_paid_button() -> None:
    both = ["Subscribe with Google", "Continue with Google"]
    assert _run_js(auto.CLICK_SITE, both) == "google Continue with Google"
    assert _run_js(auto.CLICK_SITE, ["Subscribe with Google"]) == "none"
    assert _run_js(auto.CLICK_SITE, ["Sign in"], path="/pricing") == "paid"
    pick = f"({auto.PICK_ACCOUNT})('me@example.com', true)"
    trial = "Start your free trial. $9 per month after."
    assert _run_js(pick, ["Continue"], body=trial) == "paid"
    assert _run_js(pick, ["Continue"], body="Choose an account") == "continued Continue"


# ------------------------------- no sign-in control on the home page (2026-12-19)
class HomeWithoutLogin:
    """bytebytego.com: the home page shows no sign-in control, /login shows
    Continue with Google."""

    def __init__(self, login_has_google: bool = True) -> None:
        self.tabs: dict[str, str] = {}
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.login_has_google = login_has_google
        self.signed = False

    def open(self, url: str) -> str:
        tab = f"t{len(self.opened)}"
        self.opened.append(url)
        self.tabs[tab] = url
        return tab

    def pages(self) -> list[tuple[str, str]]:
        return list(self.tabs.items())

    def run_js(self, tab: str, js: str) -> str:
        url = self.tabs.get(tab, "")
        if "accounts.google.com" in url:
            self.signed = True
            del self.tabs[tab]
            return "picked"
        if "userStatus" in js:
            return "in" if self.signed else "unknown"
        if js == auto.CLICK_SITE:
            if url.endswith("/login") and self.login_has_google:
                self.tabs["g"] = "https://accounts.google.com/o/oauth2/v2/auth"
                return "google"
            return "none"
        return "none"

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return []

    def close(self, tab: str) -> None:
        self.closed.append(tab)
        self.tabs.pop(tab, None)


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    import types

    now = [0.0]
    monkeypatch.setattr(auto, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_home_without_sign_in_control_tries_the_login_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = _clock(monkeypatch)
    drv = HomeWithoutLogin()
    got = auto.sign_in(
        SITE, ACCOUNT, drv, wait_s=60,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
    )  # fmt: skip
    assert got == "signed"
    assert drv.opened == [SITE["url"], "https://learn.example.org/login"]
    assert drv.closed[0] == "t0"  # the home tab goes before /login opens


def test_login_page_without_google_still_says_no_google(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = _clock(monkeypatch)
    drv = HomeWithoutLogin(login_has_google=False)
    got = auto.sign_in(
        SITE, ACCOUNT, drv, wait_s=60,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
    )  # fmt: skip
    assert got == "no-google"
    assert drv.opened == [SITE["url"], "https://learn.example.org/login"]  # once


def test_a_configured_login_page_is_not_followed_by_a_guess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = _clock(monkeypatch)
    drv = HomeWithoutLogin(login_has_google=False)
    login = {SITE["host"]: "https://learn.example.org/account/enter"}
    got = auto.sign_in(
        SITE, ACCOUNT, drv, wait_s=60, login=login,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
    )  # fmt: skip
    assert got == "no-google"
    assert drv.opened == ["https://learn.example.org/account/enter"]


# ------------------- gate: a session-named cookie that exists signed out
def _walled(paths: HubPaths, url: str) -> None:
    from workgraph.agents.study import siteindex_store as store

    with store.connect(paths, SITE["host"]) as con:
        con.execute(
            "INSERT INTO pages(url, status, fetched) VALUES (?, 'signin', ?)",
            (url, "2026-12-19"),
        )


def _raises(code: int):  # type: ignore[no-untyped-def]
    import io
    import urllib.error

    def get(url: str) -> bytes:
        if url.endswith("/"):
            return b"<html>no login link, no logout link</html>"
        raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]

    return get


def test_gate_checks_a_walled_page_when_the_home_page_cannot_tell(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_signin as si

    paths = HubPaths(tmp_path)
    _walled(paths, "https://learn.example.org/courses/one")
    home = lambda u: b"<html>no login link</html>"  # noqa: E731
    # signed-out session: the walled page still says 401 -> not signed
    assert si.gate(paths, SITE, True, home, _raises(401), today="2026-12-19") == (
        "public"
    )
    assert si.gate(paths, SITE, True, home, _raises(403), today="2026-12-19") == (
        "public"
    )
    # other failures, or the page reads: unchanged (signed)
    assert si.gate(paths, SITE, True, home, _raises(500), today="2026-12-19") == (
        "signed"
    )
    assert si.gate(paths, SITE, True, home, lambda u: b"ok", today="2026-12-19") == (
        "signed"
    )


def test_gate_without_walled_pages_is_unchanged(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_signin as si

    paths = HubPaths(tmp_path)
    home = lambda u: b"<html>no login link</html>"  # noqa: E731
    assert si.gate(paths, SITE, True, home, _raises(401), today="2026-12-19") == (
        "signed"
    )


class SignedHome(HomeWithoutLogin):
    """Already signed in: /login sends you back home; a session cookie is set."""

    def __init__(self, cookie: str = "__Host-app_session") -> None:
        super().__init__(login_has_google=False)
        self.cookie = cookie

    def open(self, url: str) -> str:
        tab = super().open(url)
        if url.endswith("/login"):
            self.tabs[tab] = SITE["url"]  # redirected away from the login page
        return tab

    def cookie_names(self, tab: str, url: str) -> list[str]:
        return [self.cookie, "_ga"] if self.cookie else ["_ga"]


def test_login_page_that_sends_you_home_with_a_session_is_signed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = _clock(monkeypatch)
    drv = SignedHome()
    got = auto.sign_in(
        SITE, ACCOUNT, drv, wait_s=60,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
    )  # fmt: skip
    assert got == "signed"
    # no session cookie: a redirect alone proves nothing
    now = _clock(monkeypatch)
    got = auto.sign_in(
        SITE, ACCOUNT, SignedHome(cookie=""), wait_s=60,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
    )  # fmt: skip
    assert got == "no-google"
