# SPDX-License-Identifier: Apache-2.0
"""A site that keeps your sign-in in the browser, not in a lasting cookie.

bytebytego.com (2026-12-13): signing in stores a Firebase Auth user in the
site's IndexedDB; its server cookie ``token`` lives only while Chrome is open.
`study site signin` read cookie names only, so after Chrome closed it listed
the site as "not signed in" forever."""

from __future__ import annotations

import struct
from pathlib import Path

from leveldb_fixtures import varint, write_log
from test_agents_study_siteindex_account_recheck import HOST, _indexed
from workgraph.agents.context import HubPaths
from workgraph.agents.study import leveldb
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store

KEY = b"\x00\x02\x01\x01\x01C" + "firebase:authUser:AIzaKEY:[DEFAULT]".encode(
    "utf-16-be"
)
USER = b"\x0b\xff\x15" + b"{uid}" * 20


def _idb(home: Path, host: str) -> Path:
    d = (
        store.root(HubPaths(home))
        / "browser"
        / "Default"
        / "IndexedDB"
        / f"https_{host}_0.indexeddb.leveldb"
    )
    d.mkdir(parents=True)
    return d


def _delete_log(path: Path, seq: int, key: bytes) -> None:
    batch = struct.pack("<QI", seq, 1) + b"\x00" + varint(len(key)) + key
    path.write_bytes(b"\0\0\0\0" + struct.pack("<H", len(batch)) + b"\x01" + batch)


def test_ops_report_deletions_and_entries_still_do_not(tmp_path: Path) -> None:
    write_log(tmp_path / "000001.log", 5, [(KEY, USER)])
    _delete_log(tmp_path / "000002.log", 9, KEY)
    assert [(k, v) for k, v, _ in leveldb.entries(tmp_path)] == [(KEY, USER)]
    assert [(v, s) for _, v, s in leveldb.ops(tmp_path)] == [(USER, 5), (None, 9)]


def test_firebase_user_in_the_study_profile_is_signed_in(tmp_path: Path) -> None:
    assert not signin.storage_signed_in(tmp_path, HOST)  # no storage at all
    d = _idb(tmp_path, HOST)
    write_log(d / "000003.log", 7, [(b"other-key", USER)])
    assert not signin.storage_signed_in(tmp_path, HOST)  # not a sign-in record
    write_log(d / "000004.log", 8, [(KEY, USER)])
    assert signin.storage_signed_in(tmp_path, HOST)
    assert signin.storage_signed_in(tmp_path, f"www.{HOST}")  # same site
    assert not signin.storage_signed_in(tmp_path, "other.example.org")


def test_signing_out_deletes_the_record(tmp_path: Path) -> None:
    d = _idb(tmp_path, HOST)
    write_log(d / "000004.log", 8, [(KEY, USER)])
    _delete_log(d / "000005.log", 12, KEY)
    assert not signin.storage_signed_in(tmp_path, HOST)


def test_todo_leaves_out_a_site_signed_in_by_browser_storage(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "")
    listed = [r["host"] for r in signin.todo(paths, sites, tmp_path)]
    assert listed == [HOST]  # no session cookie, no storage: listed as before
    write_log(_idb(tmp_path, HOST) / "000004.log", 8, [(KEY, USER)])
    assert signin.todo(paths, sites, tmp_path) == []
    # a caller's own check still decides alone (`--no-signin`, tests)
    no = lambda h, host: False  # noqa: E731
    assert [r["host"] for r in signin.todo(paths, sites, tmp_path, is_signed=no)] == [
        HOST
    ]


def test_todo_leaves_out_a_site_with_no_sign_in_and_no_wall(tmp_path: Path) -> None:
    """Auto sign-in hunted a missing login button on public sites every run
    (huyenchip.com, ocw.mit.edu, 2026-12-15)."""
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "")
    no = lambda h, host: False  # noqa: E731
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "signin", {"login": False, "state": "public"})
        walls = con.execute(
            "SELECT url FROM pages WHERE status IN ('signin','premium')"
        ).fetchall()
        con.execute("UPDATE pages SET status='ok' WHERE status IN ('signin','premium')")
    assert walls  # the fixture site has a wall: cleared to test the rule
    assert signin.todo(paths, sites, tmp_path, is_signed=no) == []
    with store.connect(paths, HOST) as con:  # login unknown or offered: listed
        store.set_meta(con, "signin", {"login": True, "state": "public"})
    assert [r["host"] for r in signin.todo(paths, sites, tmp_path, is_signed=no)] == [
        HOST
    ]
    with store.connect(paths, HOST) as con:  # one stray wall: still left out
        store.set_meta(con, "signin", {"login": False})
        con.execute(
            "INSERT OR REPLACE INTO pages(url, status) VALUES (?, 'signin')",
            (f"https://{HOST}/locked",),
        )
    assert signin.todo(paths, sites, tmp_path, is_signed=no) == []  # eugeneyan.com
    with store.connect(paths, HOST) as con:  # walls at the gate's bar: listed
        for i in range(signin.WALL_MIN):
            con.execute(
                "INSERT OR REPLACE INTO pages(url, status) VALUES (?, 'signin')",
                (f"https://{HOST}/locked{i}",),
            )
    assert [r["host"] for r in signin.todo(paths, sites, tmp_path, is_signed=no)] == [
        HOST
    ]
