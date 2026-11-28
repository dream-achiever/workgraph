# SPDX-License-Identifier: Apache-2.0
"""``sites-to-index.txt`` is rewritten from the live list: gone sites leave,
moved ones show under the new name, skipped ones are not listed."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_alive as alive
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_list as sl
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store

NOW = dt.datetime(2026, 11, 28, 17, 0)


def _site(host: str, bkm: int, whole: bool = True) -> dict[str, Any]:
    return {
        "host": host,
        "url": f"https://{host}/",
        "bookmarks": bkm,
        "home": False,
        "priority": 0,
        "seeds": [],
        "whole": whole,
        "budget": 100,
        "score": bkm,
    }


def _hosts(text: str) -> list[str]:
    return [ln.split()[5] for ln in text.splitlines() if not ln.startswith("#")]


def test_write_follows_alive_check_and_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    raw = [
        _site("old.dev", 5),
        _site("dead.dev", 9),
        _site("mine.dev", 3, whole=False),
        _site("noisy.dev", 2),
    ]
    monkeypatch.setattr(
        crawl,
        "candidates",
        lambda p, alive=True: alive_apply(p, raw) if alive else raw,
    )
    alive.save(
        paths,
        {
            "dead.dev": {"state": "dead"},
            "old.dev": {"state": "moved", "final": "new.dev"},
        },
    )
    signin.choose(paths, "noisy.dev", "skip")
    with store.connect(paths, "mine.dev") as con:
        store.save_page(
            con, {"url": "https://mine.dev/a", "status": "ok", "fetched": "2026-11-28"}
        )

    p = sl.write(paths, NOW)

    text = p.read_text(encoding="utf-8")
    assert p == store.root(paths) / "sites-to-index.txt"
    assert _hosts(text) == ["new.dev", "mine.dev"]
    assert "(was old.dev)" in text
    assert "# 2 websites; updated 2026-11-28 17:00" in text
    assert "Left out: 1 gone or parked" in text and "1 you skipped" in text
    assert "0 career sites" in text
    mine = next(ln for ln in text.splitlines() if ln.endswith("mine.dev"))
    # rank, bookmarks, scope, pages read, choice
    assert mine.split()[:5] == ["2", "3", "pages", "1", "-"]


def alive_apply(paths: HubPaths, raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return alive.apply(paths, [dict(s) for s in raw])


def test_refresh_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise OSError("bookmarks unreadable")

    monkeypatch.setattr(crawl, "candidates", boom)
    assert sl.refresh(HubPaths(home=tmp_path)) is None
