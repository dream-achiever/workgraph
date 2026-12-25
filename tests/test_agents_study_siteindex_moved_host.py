# SPDX-License-Identifier: Apache-2.0
"""A host proven moved by hand (``study site alive --move``) stays moved.

2026-12-25: github.blog answers every post with a redirect to the same path
on blog.github.com (canonical links there too), yet both were crawled: the
alive check reads two hosts of one brand as a country version and never
records the move, and the built-in company blog URL pointed at github.blog.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import alive, dedup, xdup

DAY = dt.date(2026, 12, 25)


def _site(host: str, seeds: list[str], bkm: int = 1) -> dict[str, Any]:
    return {
        "host": host,
        "url": f"https://{host}/",
        "bookmarks": bkm,
        "home": False,
        "priority": 0,
        "seeds": seeds,
        "whole": False,
        "budget": 100,
        "score": bkm,
    }


def test_move_is_pinned_against_later_checks_and_undone(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.move_to(paths, "github.blog", "blog.github.com")

    # the daily check would say "ok" (a same-brand redirect): it keeps the move
    def web(url: str, timeout: float) -> tuple[int, str, bytes]:
        return 200, "https://blog.github.com/", b"<html>blog</html>"

    alive.check(paths, [_site("github.blog", [])], web, today=DAY)
    st = alive.load(paths)["github.blog"]
    assert st["state"] == "moved" and st["final"] == "blog.github.com" and st["pinned"]
    alive.move_to(paths, "github.blog", "")  # --unmove: the check decides again
    assert "github.blog" not in alive.load(paths)


def test_pinned_pass_renames_only_recorded_moves(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(
        paths,
        {
            "auto.dev": {"state": "moved", "final": "auto.io"},  # from a check
            "dead.dev": {"state": "dead"},
        },
    )
    alive.move_to(paths, "github.blog", "blog.github.com")
    sites = [
        _site("github.blog", ["https://github.blog/engineering/"], 3),
        _site("blog.github.com", ["https://blog.github.com/ai-and-ml/"], 2),
        _site("auto.dev", []),
        _site("dead.dev", []),
    ]
    out = {s["host"]: s for s in alive.apply(paths, sites, pinned_only=True)}
    # only the recorded move: other states are the first pass's business
    assert set(out) == {"blog.github.com", "auto.dev", "dead.dev"}
    merged = out["blog.github.com"]
    assert merged["bookmarks"] == 5
    assert merged["seeds"] == [
        "https://github.blog/engineering/",
        "https://blog.github.com/ai-and-ml/",
    ]


def test_copy_on_a_moved_host_gives_way_to_the_live_one(
    tmp_path: Path, monkeypatch: Any
) -> None:
    paths = HubPaths(home=tmp_path)
    alive.move_to(paths, "github.blog", "blog.github.com")
    h = "0123456789abcdef"
    old = {"host": "github.blog", "url": "https://github.blog/x/", "hash": h}
    new = {"host": "blog.github.com", "url": "https://blog.github.com/x/", "hash": h}
    # the old copy is bookmarked: before, it was kept and the live one marked
    monkeypatch.setattr(
        xdup, "_pages", lambda p: [old | {"keep": (1, 0.9)}, new | {"keep": (0, 0.5)}]
    )
    assert dedup.distance(h, h) <= dedup.NEAR
    marked: dict[str, str] = {}

    class Con:
        def execute(self, *a: Any) -> None: ...

    class Ctx:
        def __init__(self, host: str) -> None:
            self.host = host

        def __enter__(self) -> Con:
            return Con()

        def __exit__(self, *a: Any) -> None: ...

    monkeypatch.setattr(
        xdup.store, "hosts", lambda p: ["github.blog", "blog.github.com"]
    )
    monkeypatch.setattr(xdup.store, "connect", lambda p, host, create=True: Ctx(host))
    monkeypatch.setattr(
        xdup.store, "update_page", lambda con, url, xcanon: marked.update({url: xcanon})
    )
    assert xdup.mark(paths) == {"pairs": 1, "marked": 1}
    assert marked == {"https://github.blog/x/": "https://blog.github.com/x/"}
