# SPDX-License-Identifier: Apache-2.0
"""The scheduled sign-in step opens only sites where signing in unlocks
something seen in the index (siteindex_signin_job.step, signin.worth_opening).

Before: every `signin.todo` row was added, so a public site that only offers
a login and showed no page behind a wall (fly.io, techiedelight.com,
vladmihalcea.com, 2026-12-16) was opened for a sign-in it never needs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex import DAY
from test_agents_study_siteindex_online import Calls, _cfg
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_signin_job as sjob
from workgraph.agents.study import siteindex_store as store

PUBLIC = "public.example.com"  # offers a login, every page readable
WALLED = "walled.example.com"  # one page behind a sign-in wall
OTHER = "other.example.com"  # signed in with another account
SITES = [{"host": h, "url": f"https://{h}/"} for h in (PUBLIC, WALLED, OTHER)]


def _index(paths: HubPaths, host: str, walls: int, account: str = "") -> None:
    with store.connect(paths, host) as con:
        for i in range(10):
            status = "signin" if i < walls else "ok"
            con.execute(
                "INSERT INTO pages (url, status) VALUES (?, ?)",
                (f"https://{host}/p{i}", status),
            )
        store.set_meta(
            con, "signin", {"state": "public", "login": True, "checked": "2026-12-16"}
        )
        if account:
            store.set_meta(con, "account", account)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    p = HubPaths(tmp_path)
    _index(p, PUBLIC, walls=0)
    _index(p, WALLED, walls=1)
    _index(p, OTHER, walls=0, account="other")
    monkeypatch.setattr(crawl, "candidates", lambda paths, **k: list(SITES))
    # "another account" needs a session there (signin.todo, 2026-12-25)
    monkeypatch.setattr(signin, "signed_in", lambda home, host: host == OTHER)
    monkeypatch.setattr(signin, "storage_signed_in", lambda home, host: False)
    return p


def _step(paths: HubPaths, c: Calls) -> dict[str, Any]:
    return sjob.step(
        paths,
        _cfg(),
        DAY,
        quiet=False,
        auto_run=c.run_all,
        opener=c.open,
        tabs=lambda: set(),
        home_page=lambda url: "",
        window_open=lambda: True,
    )


def test_public_site_with_no_wall_is_never_opened_or_auto_signed_in(
    paths: HubPaths,
) -> None:
    assert PUBLIC in [r["host"] for r in signin.todo(paths, SITES, Path.home())]
    c = Calls()
    out = _step(paths, c)
    assert PUBLIC not in out["opened"]
    assert all(PUBLIC not in run for run in c.auto)
    # a wall or another account is still a reason, as before
    assert sorted(out["opened"]) == [OTHER, WALLED]


def test_only_no_wall_sites_left_means_nothing_to_do(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(crawl, "candidates", lambda paths, **k: [SITES[0]])
    c = Calls()
    assert _step(paths, c) == {} and c.opened == [] and c.auto == []


def test_a_queued_site_opens_even_without_a_wall(paths: HubPaths) -> None:
    """A site that waits for you (state needs, or you chose signin) is queued:
    the filter never drops it."""
    signin.choose(paths, PUBLIC, "signin")
    with store.connect(paths, PUBLIC) as con:
        store.set_meta(con, "signin", {"state": "needs", "login": True})
    c = Calls()
    out = _step(paths, c)
    assert PUBLIC in out["opened"]
