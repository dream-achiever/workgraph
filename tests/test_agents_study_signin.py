# SPDX-License-Identifier: Apache-2.0
"""Sign-in tokens: JWT expiry, reading one origin's key from a Chromium
profile's local storage (newest first), and refreshing the Keychain copy.
No real browser and no real Keychain."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from leveldb_fixtures import write_log, write_table
from workgraph.agents.study import signin

ORIGIN = "https://learn.example"


def jwt(exp: float) -> str:
    def b64(d: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'HS256'})}.{b64({'exp': exp, 'sub': 'u1'})}.c2lnbmF0dXJl"


def key(origin: str, name: str) -> bytes:
    return b"_" + origin.encode() + b"\x00\x01" + name.encode()


def profile(home: Path, folder: str, email: str) -> Path:
    root = home / signin.BROWSERS["Chrome"]
    d = root / folder / "Local Storage" / "leveldb"
    d.mkdir(parents=True)
    state = root / "Local State"
    data = (
        json.loads(state.read_text())
        if state.exists()
        else {"profile": {"info_cache": {}}}
    )
    data["profile"]["info_cache"][folder] = {"user_name": email}
    state.write_text(json.dumps(data))
    return d


OLD, NEW, GONE = jwt(4e9), jwt(4.1e9), jwt(1.0)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = profile(tmp_path, "Default", "me@example.com")
    k = key(ORIGIN, "token")
    # compacted, compressed table: the oldest writes
    write_table(
        d / "000005.ldb",
        [(k, b"\x01" + GONE.encode(), 10), (key(ORIGIN, "user"), b"\x01{}", 11)],
        True,
    )
    write_table(d / "000006.ldb", [(k, b"\x01" + OLD.encode(), 20)], False)
    write_log(
        d / "000007.log",
        30,
        [
            (key("https://other.example", "token"), b"\x01" + jwt(4.2e9).encode()),
            (k, b"\x01" + NEW.encode()),
        ],
    )
    return tmp_path


def test_leveldb_reader_formats(tmp_path: Path) -> None:
    from workgraph.agents.study import leveldb

    assert leveldb.snappy(bytes([12, 8]) + b"abc" + bytes([21, 3])) == b"abc" * 4
    with pytest.raises(ValueError):
        leveldb.snappy(bytes([5, 1, 9]))  # a copy before any output
    write_table(tmp_path / "1.ldb", [(b"ka", b"v1", 1), (b"kb", b"v2", 2)], True)
    assert list(leveldb.table(tmp_path / "1.ldb")) == [
        (b"ka", b"v1", 1),
        (b"kb", b"v2", 2),
    ]
    (tmp_path / "2.ldb").write_bytes(b"not a table")
    assert list(leveldb.entries(tmp_path)) == [(b"ka", b"v1", 1), (b"kb", b"v2", 2)]


def test_jwt_expired() -> None:
    assert signin.jwt_expired(GONE) and not signin.jwt_expired(NEW)
    assert not signin.jwt_expired("not-a-jwt")


def test_candidates_newest_first_one_origin_only(home: Path) -> None:
    dirs = signin.storage_dirs(home)
    assert list(signin.candidates(dirs, ORIGIN, "token")) == [NEW, OLD, GONE]
    assert signin.storage_dirs(home, "me@example.com") == dirs
    assert signin.storage_dirs(home, "someone@else.com") == []


def test_refresh_skips_expired_and_refused(home: Path) -> None:
    assert signin.refresh(home, ORIGIN, "token", lambda t: t == OLD) == OLD
    assert signin.refresh(home, ORIGIN, "token", lambda t: False) == ""


def test_get_token_keeps_a_working_keychain_token(home: Path, monkeypatch: Any) -> None:
    saved: list[str] = []
    monkeypatch.setattr(signin, "keychain_get", lambda s, account="token": OLD)
    monkeypatch.setattr(
        signin, "keychain_set", lambda s, v, account="token": saved.append(v) or True
    )
    assert signin.get_token(home, "svc", ORIGIN, "token", lambda t: True) == OLD
    assert saved == []


def test_get_token_refreshes_an_expired_one(home: Path, monkeypatch: Any) -> None:
    saved: list[str] = []
    logs: list[str] = []
    monkeypatch.setattr(signin, "keychain_get", lambda s, account="token": GONE)
    monkeypatch.setattr(
        signin, "keychain_set", lambda s, v, account="token": saved.append(v) or True
    )
    tok = signin.get_token(
        home, "svc", ORIGIN, "token", lambda t: True, log=logs.append
    )
    assert tok == NEW and saved == [NEW]
    assert any("expired or refused" in m for m in logs)
    assert not any(NEW in m for m in logs)  # the token never reaches a log
