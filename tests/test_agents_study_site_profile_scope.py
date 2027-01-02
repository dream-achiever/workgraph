# SPDX-License-Identifier: Apache-2.0
"""Website indexing reads the sessions of one browser profile only: the one
chosen with ``study site profile NAME`` (ADR-0077 §39.1)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.core import cookies
from workgraph.agents.study.learnsites import sites
from workgraph.agents.study.siteindex import run, signin, signin_advice, store

REAL_NAMES = signin.cookie_names  # conftest replaces it per test, after import
CHROME = "Library/Application Support/Google/Chrome"


def _profile(root: Path, folder: str, name: str, host: str) -> None:
    (root / folder).mkdir(parents=True)
    con = sqlite3.connect(root / folder / "Cookies")
    con.execute(
        "CREATE TABLE cookies(host_key, name, encrypted_value, value, expires_utc, "
        "last_access_utc)"
    )
    con.execute(
        "INSERT INTO cookies VALUES (?, 'user_session', x'', 'v', 0, 1)", [host]
    )
    con.commit()
    con.close()
    (root / folder / "IndexedDB" / f"https_{host}_0.indexeddb.leveldb").mkdir(
        parents=True
    )
    state = root / "Local State"
    data = json.loads(state.read_text()) if state.is_file() else {}
    cache = data.setdefault("profile", {}).setdefault("info_cache", {})
    cache[folder] = {"name": name, "user_name": ""}
    state.write_text(json.dumps(data))


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    p = HubPaths(tmp_path)
    _profile(tmp_path / CHROME, "Default", "Me", "me.example.org")
    _profile(tmp_path / CHROME, "Profile 3", "Work", "work.example.org")
    _profile(store.root(p) / "browser", "Default", "Study", "study.example.org")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(signin, "cookie_names", REAL_NAMES)
    monkeypatch.setattr(signin_advice, "visited", lambda db: {"example.org"})
    return p


def _choose(paths: HubPaths, name: str) -> None:
    cfg = cfgmod.load(paths)
    cfg.site_profile = name
    cfgmod.save(paths, cfg)


@pytest.mark.parametrize(
    ("chosen", "seen"),
    [
        ("", {"me", "work", "study"}),  # none chosen: as before
        ("Study", {"study"}),
        ("Work", {"work"}),
        ("Gone", set()),  # never somebody else's session
    ],
)
def test_only_the_chosen_profile_is_read(
    paths: HubPaths, chosen: str, seen: set[str]
) -> None:
    _choose(paths, chosen)
    hosts = {n: f"{n}.example.org" for n in ("me", "work", "study")}
    home = paths.home
    assert {n for n, h in hosts.items() if signin.signed_in(home, h)} == seen
    assert {n for n, h in hosts.items() if signin.idb_dirs(home, h)} == seen
    advised = signin_advice.signed_hosts(home)
    assert bool(advised) == bool(seen)
    asked: list[str] = []
    sites.signed_fetch(
        {"url": "https://me.example.org/"},
        lambda m: None,
        read=lambda home, host, profile, log: asked.append(profile) or {},
    )
    got = {db for _, db in cookies.stores(home, asked[0])}
    assert len(got) == len(seen)


def test_a_site_with_its_own_profile_keeps_it(paths: HubPaths) -> None:
    _choose(paths, "Study")
    asked: list[str] = []
    sites.signed_fetch(
        {"url": "https://me.example.org/", "browser_profile": "Profile 3"},
        lambda m: None,
        read=lambda home, host, profile, log: asked.append(profile) or {},
    )
    assert asked == ["Profile 3"]


def test_a_session_that_cannot_be_read_now_is_not_expired(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Your sign-in window holds the profile: public pages, no false queue."""
    host = "a.example.org"
    with store.connect(paths, host) as con:
        store.set_meta(con, "signin", {"state": "signed", "signed": True})
    site = {"host": host, "url": f"https://{host}/", "seeds": [], "bookmarks": 1}
    monkeypatch.setattr(run.crawl, "candidates", lambda p, **k: [dict(site)])
    monkeypatch.setattr(
        run, "_fetch", lambda url, *a, **k: b"<a href='/login'>Sign in</a>"
    )
    monkeypatch.setattr(sites, "signed_fetch", lambda s, log, base, live: base)
    monkeypatch.setattr(signin, "gate", lambda *a, **k: pytest.fail("judged"))
    seen: list[Any] = []
    monkeypatch.setattr(
        run.crawl,
        "crawl",
        lambda p, s, **k: seen.append(k["signed"]) or {"read": 0, "pages": 0},
    )
    logs: list[str] = []
    run.run(
        paths, minutes=0.1, log=logs.append, is_signed=lambda h, x: True,
        online=lambda: True, home=paths.home,
    )  # fmt: skip
    assert seen == [False], logs
    with store.connect(paths, host) as con:
        assert "expired" not in store.get_meta(con, "signin")
