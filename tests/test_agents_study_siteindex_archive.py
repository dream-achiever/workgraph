# SPDX-License-Identifier: Apache-2.0
"""Internet Archive fallback picks a readable copy (2026-12-13).

``WAYBACK`` (``web/2id_/``) is the oldest copy; for Medium posts that is
Medium's sign-in redirect, so blocked Netflix and Instacart articles failed
although the archive held a readable copy. ``_wayback`` now asks the
availability API for the closest HTTP 200 copy, skips the archive when it has
none, and falls back to ``WAYBACK`` only when the lookup itself fails.
Folders without a dot (the study browser profile, logs) are not sites."""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse
from pathlib import Path

import pytest

from test_agents_study_siteindex import LONG, _http, _page
from test_agents_study_siteindex_resilience import SITEMAP, Web, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 13)
H = "https://blog.example.org"
ART = f"{H}/raft-consensus-46fe225c35c9"
TS = "20221219005743"
COPY = f"https://web.archive.org/web/{TS}id_/{ART}"


def _avail(url: str, snap: dict[str, object]) -> tuple[str, bytes]:
    key = crawl.AVAILABLE + urllib.parse.quote(url, safe=":/")
    return key, json.dumps({"url": url, "archived_snapshots": snap}).encode()


def _closest(status: str = "200") -> dict[str, object]:
    return {
        "closest": {
            "status": status,
            "available": True,
            "url": f"http://web.archive.org/web/{TS}/{ART}",
            "timestamp": TS,
        }
    }


def test_the_closest_readable_copy_is_read_not_the_oldest() -> None:
    web = Web(
        dict(
            [_avail(ART, _closest())],
            **{COPY: _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>")},
        )
    )
    ex = crawl._wayback(ART, web)
    assert ex.title.startswith("Raft") and len(ex.text) >= 400
    assert not any(u.startswith(crawl.WAYBACK) for u, _ in web.calls)


def test_no_readable_copy_raises_without_asking_the_archive_again() -> None:
    web = Web(dict([_avail(ART, {})]))
    with pytest.raises(crawl.NoArchiveCopy):
        crawl._wayback(ART, web)
    # only the lookup: neither the oldest copy nor any other archive read
    assert [u for u, _ in web.calls] == [_avail(ART, {})[0]]


def test_a_redirect_copy_is_not_a_readable_copy() -> None:
    web = Web(dict([_avail(ART, _closest("302"))]))
    with pytest.raises(crawl.NoArchiveCopy):
        crawl._wayback(ART, web)


def test_a_failed_lookup_keeps_the_old_oldest_copy_read() -> None:
    old = f"{crawl.WAYBACK}{ART}"
    web = Web({old: _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>")})
    ex = crawl._wayback(ART, web)  # the lookup 404s in the fake web
    assert ex.title.startswith("Raft")


def test_a_blocked_article_heals_from_its_readable_copy(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    web = Web(
        dict(
            [_avail(ART, _closest())],
            **{
                f"{H}/robots.txt": b"User-agent: *\n",
                f"{H}/sitemap.xml": SITEMAP,
                ART: _http(ART, 403),
                # the oldest copy: a redirect page with no article
                f"{crawl.WAYBACK}{ART}": _page("Medium", "<p>Sign in</p>"),
                COPY: _page("Raft", f"<h1>Raft</h1><p>{LONG}</p>"),
            },
        )
    )
    got = crawl.crawl(paths, _site([ART]), max_pages=5, get=web, pause=0, today=DAY)
    assert got["archived"] == 1
    with store.connect(paths, "blog.example.org", create=False) as con:
        row = store.page(con, ART)
        assert row is not None and row["status"] == "ok" and row["archived"] == 1


def test_a_blocked_article_with_no_copy_stays_blocked(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    web = Web(
        dict(
            [_avail(ART, {})],
            **{
                f"{H}/robots.txt": b"User-agent: *\n",
                f"{H}/sitemap.xml": SITEMAP,
                ART: _http(ART, 403),
            },
        )
    )
    crawl.crawl(paths, _site([ART]), max_pages=5, get=web, pause=0, today=DAY)
    with store.connect(paths, "blog.example.org", create=False) as con:
        row = store.page(con, ART)
        assert row is not None and row["status"] == "blocked"
    assert not any(u.startswith("https://web.archive.org/") for u, _ in web.calls)


def test_folders_without_a_dot_are_not_sites(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "blog.example.org"):
        pass
    for stray in ("browser", "logs"):
        d = store.root(paths) / stray
        d.mkdir(parents=True)
        (d / "graph.db").write_bytes(b"")
    assert store.hosts(paths) == ["blog.example.org"]
