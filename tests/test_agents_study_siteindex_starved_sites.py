# SPDX-License-Identifier: Apache-2.0
"""Sites the scheduled index never reached (2026-12-26).

1. The first-pass slot went to sites you skipped (1,300 of 2,148 never-indexed
   candidates), so the crawl passed over all three tries and no new site was
   read: vllm.ai, together.ai, fireworks.ai, modal.com waited.
2. A finished site (nothing queued) was never stale, sank to the end of the
   plan and never ran again, so its weekly refresh and the re-read of a
   company blog listing for its posts never happened.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import planner, refresh, run, store

DAY = dt.date(2026, 12, 26)


def _site(host: str, **extra: Any) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", **extra}


def _indexed(paths: HubPaths, *hosts: str) -> None:
    for h in hosts:
        with store.connect(paths, h):
            pass


def test_skipped_sites_never_take_the_first_pass_slot(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _indexed(paths, "old.org")
    chosen = [
        _site("old.org"),
        _site("stackoverflow.com"),
        _site("atoz.amazon"),
        _site("crio.do"),
        _site("new.org"),
    ]
    skipped = frozenset({"stackoverflow.com", "atoz.amazon", "crio.do"})
    got = run._first_pass_slot(paths, chosen, lambda m: None, skipped)
    assert got[0]["host"] == "new.org" and got[0]["slot"]
    assert not any(s.get("slot") for s in got if s["host"] in skipped)


def test_a_skipped_site_leading_the_plan_does_not_keep_the_slot(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _indexed(paths, "old.org")
    chosen = [_site("stackoverflow.com"), _site("old.org"), _site("new.org")]
    got = run._first_pass_slot(
        paths, chosen, lambda m: None, frozenset({"stackoverflow.com"})
    )
    assert got[0]["host"] == "new.org" and got[0]["slot"]


def test_goal_chosen_new_sites_take_the_tries_first(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _indexed(paths, "old.org")
    chosen = [
        _site("old.org"),
        _site("bookmark1.org"),
        _site("bookmark2.org"),
        _site("together.ai", company_posts=True),
        _site("vllm.ai", packs=["inference"]),
    ]
    got = run._first_pass_slot(paths, chosen, lambda m: None)
    assert [s["host"] for s in got[:3]] == ["together.ai", "vllm.ai", "bookmark1.org"]


def test_without_skips_or_goal_sites_the_order_is_as_before(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _indexed(paths, "old.org")
    chosen = [_site("old.org"), _site("a.org"), _site("b.org")]
    got = run._first_pass_slot(paths, chosen, lambda m: None)
    assert [s["host"] for s in got] == ["a.org", "b.org", "old.org"]


def test_skipped_reads_skip_choices_only(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        run.signin, "choices", lambda p: {"a.org": "skip", "b.org": "public"}
    )
    assert run._skipped(HubPaths(tmp_path)) == frozenset({"a.org"})

    def broken(p: HubPaths) -> dict[str, str]:
        raise OSError("unreadable")

    monkeypatch.setattr(run.signin, "choices", broken)
    assert run._skipped(HubPaths(tmp_path)) == frozenset()


def _last_run(paths: HubPaths, host: str, day: dt.date, queued: bool) -> Any:
    with store.connect(paths, host) as con:
        store.set_meta(con, "last_run", {"day": day.isoformat()})
        if queued:
            store.enqueue(con, f"https://{host}/a", 1, 1.0, "link")
    return store.connect(paths, host, create=False)


def test_finished_site_is_stale_after_a_week_without_a_run(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    week = DAY - dt.timedelta(days=refresh.EVERY)
    with _last_run(paths, "heroku.com", week, queued=False) as con:
        assert planner._stale(con, DAY) is True
    with _last_run(paths, "recent.org", DAY - dt.timedelta(days=2), False) as con:
        assert planner._stale(con, DAY) is False


def test_site_with_unread_pages_keeps_the_old_stale_rule(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = DAY - dt.timedelta(days=planner.STALE_DAYS)
    with _last_run(paths, "q.org", old, queued=True) as con:
        assert planner._stale(con, DAY) is True
    young = DAY - dt.timedelta(days=planner.STALE_DAYS - 1)
    with _last_run(paths, "y.org", young, queued=True) as con:
        assert planner._stale(con, DAY) is False


def test_never_run_site_is_not_stale(tmp_path: Path) -> None:
    with store.connect(HubPaths(tmp_path), "n.org") as con:
        assert planner._stale(con, DAY) is False
