# SPDX-License-Identifier: Apache-2.0
"""Sign-in cookies read fresh from the browser: domain matching, expired
cookies, Chromium's encryption (incl. the v24 domain-hash prefix), the newest
profile winning, and cookies sent to the signed-in site only."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, ClassVar

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cookies, feeds, signin, siteindex_store, sites

PASSWORD = "peanuts"
NOW_US = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US
HOUR_US = 3_600 * 1_000_000


def encrypt(value: str, host: str, version: int) -> bytes:
    plain = value.encode()
    if version >= 24:
        plain = hashlib.sha256(host.encode()).digest() + plain
    out = subprocess.run(
        ["/usr/bin/openssl", "enc", "-e", "-aes-128-cbc", "-K",
         cookies.aes_key(PASSWORD).hex(), "-iv", (b" " * 16).hex()],
        input=plain, capture_output=True, check=True,
    )  # fmt: skip
    return b"v10" + out.stdout


def store(
    path: Path, rows: list[tuple[str, str, bytes, str, int, int]], version: int
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE meta (key TEXT, value TEXT)")
    con.execute("INSERT INTO meta VALUES ('version', ?)", (str(version),))
    con.execute(
        "CREATE TABLE cookies (host_key TEXT, name TEXT, encrypted_value BLOB, "
        "value TEXT, expires_utc INTEGER, last_access_utc INTEGER)"
    )
    con.executemany("INSERT INTO cookies VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def chrome(home: Path) -> Path:
    root = home / signin.BROWSERS["Chrome"]
    root.mkdir(parents=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {
            "Default": {"user_name": "me@x.dev"},
            "Profile 1": {"user_name": "work@x.dev"},
        }}}),
        encoding="utf-8",
    )  # fmt: skip
    return root


needs_openssl = pytest.mark.skipif(
    not Path("/usr/bin/openssl").exists(), reason="macOS openssl"
)


def test_domain_matching() -> None:
    assert cookies.applies(".ex.com", "ex.com")
    assert cookies.applies(".ex.com", "learn.ex.com")
    assert cookies.applies("ex.com", "ex.com")
    assert not cookies.applies("ex.com", "notex.com")
    assert not cookies.applies(".other.com", "ex.com")


@needs_openssl
@pytest.mark.parametrize("version", [23, 24])
def test_decrypt_round_trip(version: int) -> None:
    enc = encrypt("s3ss10n", ".ex.com", version)
    assert cookies.decrypt(enc, cookies.aes_key(PASSWORD), version) == "s3ss10n"
    assert cookies.decrypt(b"xyz" + enc[3:], cookies.aes_key(PASSWORD), version) == ""
    assert cookies.decrypt(enc, cookies.aes_key("wrong"), version) == ""


@needs_openssl
def test_for_host_reads_the_newest_profile_and_skips_expired(tmp_path: Path) -> None:
    root = chrome(tmp_path)
    store(root / "Default" / "Cookies", [
        (".ex.com", "sid", encrypt("old-session", ".ex.com", 24), "",
         NOW_US + HOUR_US, NOW_US - 9 * HOUR_US),
    ], 24)  # fmt: skip
    store(root / "Profile 1" / "Network" / "Cookies", [
        (".ex.com", "sid", encrypt("new-session", ".ex.com", 24), "",
         NOW_US + HOUR_US, NOW_US - HOUR_US),
        ("ex.com", "theme", b"", "dark", 0, NOW_US - HOUR_US),  # session cookie, plain
        (".ex.com", "gone", b"", "x", NOW_US - HOUR_US, NOW_US - HOUR_US),  # expired
        (".notex.com", "other", b"", "y", 0, NOW_US),
    ], 24)  # fmt: skip
    asked: list[str] = []

    def pw(browser: str) -> str:
        asked.append(browser)
        return PASSWORD

    jar = cookies.for_host(tmp_path, "ex.com", password=pw)
    assert jar == {"sid": "new-session", "theme": "dark"}  # you signed in again
    assert asked == ["Chrome"]
    only = cookies.for_host(tmp_path, "ex.com", profile="me@x.dev", password=pw)
    assert only == {"sid": "old-session"}
    assert cookies.header(jar) == "sid=new-session; theme=dark"


@needs_openssl
def test_newest_store_under_another_key_falls_back_to_a_readable_one(
    tmp_path: Path,
) -> None:
    """The study Chrome keeps its own key: its newer cookies cannot be read
    with the Keychain one, so the older signed-in Chrome profile is used."""
    root = chrome(tmp_path)
    store(root / "Default" / "Cookies", [
        (".ex.com", "sid", encrypt("real-session", ".ex.com", 24), "",
         NOW_US + HOUR_US, NOW_US - 9 * HOUR_US),
    ], 24)  # fmt: skip
    study = siteindex_store.root(HubPaths(tmp_path)) / "browser" / "Default"
    store(study / "Cookies", [
        (".ex.com", "sid", b"v11" + b"\x00" * 32, "", NOW_US + HOUR_US, NOW_US),
        ("ex.com", "consent", b"", "yes", 0, NOW_US),  # plain leftover only
    ], 24)  # fmt: skip
    jar = cookies.for_host(tmp_path, "ex.com", password=lambda b: PASSWORD)
    assert jar == {"sid": "real-session"}


@needs_openssl
def test_keychain_refusal_and_no_cookies_give_nothing(tmp_path: Path) -> None:
    root = chrome(tmp_path)
    store(root / "Default" / "Cookies", [
        (".ex.com", "sid", encrypt("s", ".ex.com", 24), "", 0, NOW_US),
    ], 24)  # fmt: skip
    logs: list[str] = []
    assert (
        cookies.for_host(tmp_path, "ex.com", log=logs.append, password=lambda b: "")
        == {}
    )
    assert "Always Allow" in logs[0]
    assert cookies.for_host(tmp_path, "nothere.com", password=lambda b: PASSWORD) == {}


# ------------------------------------------------------------- signed fetch
def test_cookies_go_to_the_site_only(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    site = sites.add(paths, "learn.ex.com", [], "expert", signin="cookies")
    assert sites.load(paths)[0]["signin"] == "cookies"
    with pytest.raises(ValueError):
        sites.add(paths, "ex.com", [], "expert", signin="password")
    sent: list[tuple[str, dict[str, str] | None]] = []

    def base(url: str, private: dict[str, str] | None = None) -> bytes:
        sent.append((url, private))
        return b""

    get = sites.signed_fetch(site, lambda m: None, lambda *a: {"sid": "abc"}, base)
    get("https://learn.ex.com/a")
    get("https://cdn.other.com/b")
    get("http://learn.ex.com/c")  # cleartext: never
    get("https://www.learn.ex.com/d")  # another host, even if www.
    assert sent == [
        ("https://learn.ex.com/a", {"Cookie": "sid=abc"}),
        ("https://cdn.other.com/b", None),
        ("http://learn.ex.com/c", None),
        ("https://www.learn.ex.com/d", None),
    ]
    with pytest.raises(ValueError, match="https"):
        sites.add(paths, "http://plain.ex.com/", [], "expert", signin="cookies")
    logs: list[str] = []
    assert sites.signed_fetch(site, logs.append, lambda *a: {}, base) is base
    assert "sign in there again" in logs[0]


def _sent_cookie(jar: dict[str, str], live: dict[str, str] | None) -> str | None:
    sent: list[dict[str, str] | None] = []

    def base(url: str, private: dict[str, str] | None = None) -> bytes:
        sent.append(private)
        return b""

    asked: list[str] = []

    def live_fn(host: str) -> dict[str, str]:
        asked.append(host)
        return live or {}

    get = sites.signed_fetch(
        {"url": "https://learn.ex.com/"},
        lambda m: None,
        lambda *a: dict(jar),
        base,
        live=None if live is None else live_fn,
    )
    get("https://learn.ex.com/a")
    if live is not None and not any(k in jar for k in ("sid", "app_session")):
        assert asked == ["learn.ex.com"]
    return (sent[0] or {}).get("Cookie")


def test_tracking_only_jar_takes_the_study_browser_session() -> None:
    # bytebytego (2026-12-19): your everyday profile kept only _ga/_fbp, the
    # study Chrome the session: course pages read 401 with the tracking jar
    assert (
        _sent_cookie({"_ga": "1", "_fbp": "2"}, {"app_session": "s", "_ga": "1"})
        == "_ga=1; app_session=s"
    )


def test_tracking_only_jar_is_kept_when_the_study_browser_has_no_session() -> None:
    assert _sent_cookie({"_ga": "1"}, {"_gid": "x"}) == "_ga=1"
    assert _sent_cookie({"_ga": "1"}, {}) == "_ga=1"


def test_a_jar_with_a_session_never_asks_the_study_browser() -> None:
    def boom(host: str) -> dict[str, str]:
        raise AssertionError("live cookies read although the jar is signed in")

    sent: list[dict[str, str] | None] = []
    get = sites.signed_fetch(
        {"url": "https://learn.ex.com/"},
        lambda m: None,
        lambda *a: {"sid": "abc", "_ga": "1"},
        lambda url, private=None: sent.append(private) or b"",
        live=boom,
    )
    get("https://learn.ex.com/a")
    assert sent == [{"Cookie": "_ga=1; sid=abc"}]


def test_injected_reader_without_live_keeps_the_old_jar() -> None:
    # unchanged: a caller that gives its own reader and no live source
    assert _sent_cookie({"_ga": "1"}, None) == "_ga=1"


def test_private_headers_never_follow_a_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class Resp:
        headers: ClassVar[dict[str, str]] = {}

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self, n: int) -> bytes:
            return b"ok"

    def open_(req: urllib.request.Request, timeout: float) -> Resp:
        seen["unredirected"] = dict(req.unredirected_hdrs)
        seen["headers"] = dict(req.headers)
        return Resp()

    monkeypatch.setattr(feeds, "public_url", lambda u: u)
    monkeypatch.setattr(feeds._OPENER, "open", open_)
    assert feeds.fetch("https://ex.com/", {"Cookie": "sid=abc"}) == b"ok"
    assert seen["unredirected"] == {"Cookie": "sid=abc"}
    assert "Cookie" not in seen["headers"]
