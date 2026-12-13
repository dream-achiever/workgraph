# SPDX-License-Identifier: Apache-2.0
"""`study site status`: a company site left out names the blog it is read
through with that blog's progress, or says only job pages were bookmarked."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_left_out as lo


def _setup(monkeypatch: pytest.MonkeyPatch, sites: list[dict[str, object]]) -> None:
    from workgraph.agents.study import siteindex_alive as alive
    from workgraph.agents.study import siteindex_blog_status as bs
    from workgraph.agents.study import siteindex_crawl as crawl

    monkeypatch.setattr(crawl, "candidates", lambda *a, **k: sites)
    monkeypatch.setattr(alive, "load", lambda p: {})
    monkeypatch.setattr(lo, "_skipped", lambda p: {})
    monkeypatch.setattr(
        bs,
        "publications",
        lambda p: [{"host": "medium.com/walmartglobaltech", "ok": 9, "progress": 0.5}],
    )


def test_company_site_shows_its_blog_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(
        monkeypatch,
        [
            {"host": "shopify.com", "seeds": ["https://shopify.com/careers"]},
            {"host": "lyft.com", "seeds": []},
            {"host": "walmart.cluster3.openings.co", "seeds": []},
        ],
    )
    rows = [{"host": "shopify.engineering", "ok": 81, "progress": 0.85}]
    got = dict(lo.left_out(HubPaths(tmp_path), set(), rows))
    assert got["shopify.com"] == (
        "company site: read through its blog shopify.engineering, 85% done, "
        "81 pages read"
    )
    assert got["lyft.com"].endswith("eng.lyft.com, not indexed yet")
    assert got["walmart.cluster3.openings.co"].endswith(
        "medium.com/walmartglobaltech, 50% done, 9 pages read"
    )


def test_job_pages_only_site_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(
        monkeypatch,
        [
            {"host": "airbus.com", "seeds": ["https://airbus.com/en/careers"]},
            {"host": "careers-here.icims.com", "seeds": []},
        ],
    )
    got = dict(lo.left_out(HubPaths(tmp_path), set(), []))
    assert got["airbus.com"] == lo.JOBS_ONLY
    assert got["careers-here.icims.com"] == lo.JOBS_ONLY


def test_without_rows_still_works_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old callers pass no rows: the blog is named, not indexed yet."""
    _setup(monkeypatch, [{"host": "shopify.com", "seeds": []}])
    got = dict(lo.left_out(HubPaths(tmp_path), set()))
    assert got["shopify.com"].endswith("shopify.engineering, not indexed yet")
