# SPDX-License-Identifier: Apache-2.0
"""Auto sign-in with Continue with Google over CDP (ADR-0077 §39.1).

No real browser: a fake driver plays the site page, Google's chooser and the
session cookie. No AppleScript anywhere.
"""

from __future__ import annotations

import json
import socket
import struct
import threading
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cookies
from workgraph.agents.study import siteindex_autosignin as auto

ACCOUNT = "learner@example.com"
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
            self.signed = self.signed or reply in ("picked", "continued")
            return reply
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
