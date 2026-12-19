# SPDX-License-Identifier: Apache-2.0
"""Tier B fixes: bounded, logged with undo, checked again; notify once."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import health_hub
from health_hub import NOW
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.health import fixes
from workgraph.agents.health import run as health_run
from workgraph.agents.study import site_pause, sites


def _run(paths, **kw):  # type: ignore[no-untyped-def]
    kw.setdefault("resolves", lambda h: False)
    kw.setdefault("online", lambda: True)
    kw.setdefault("notify", False)
    return health_run.run(paths, now=NOW, **kw)


def test_dead_domain_is_paused_7_days_logged_with_undo_and_held(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    res = _run(paths)
    [fix] = res.fixes
    assert (fix.kind, fix.target, fix.held) == ("pause-domain", "javatpoint.com", True)
    assert fix.undo == f"workgraph agents health undo {fix.id}"
    assert site_pause.paused(paths, NOW.date()) == {"javatpoint.com"}
    assert "javatpoint.com" in site_pause.paused(paths, dt.date(2026, 12, 16))
    assert "javatpoint.com" not in site_pause.paused(paths, dt.date(2026, 12, 17))
    assert "Undo: `workgraph agents health undo" in res.path.read_text()
    # a second run does not pause it again
    assert _run(paths).fixes[0].id == fix.id and len(fixes.load(paths)) == 1
    assert "lwn.net" not in site_pause.paused(paths, NOW.date())  # 429, not dead
    fixes.undo(paths, fix.id)
    assert site_pause.paused(paths, NOW.date()) == set()


def test_no_pause_while_offline_or_when_the_domain_resolves(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    assert _run(paths, online=lambda: False).fixes == []
    assert _run(paths, resolves=lambda h: True).fixes == []
    assert _run(paths, fix=False).fixes == []
    assert not site_pause.pause_file(paths).exists()


def test_sites_sync_skips_a_paused_domain(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    site_pause.pause(paths, "javatpoint.com", 7, "dead", NOW)
    asked: list[str] = []
    lines: list[str] = []
    sites.sync(
        paths,
        resolves=lambda h: asked.append(h) or False,
        log=lines.append,
        online=lambda: True,
        today=NOW.date(),
    )
    assert "javatpoint.com" not in asked and "lwn.net" in asked
    assert "sites: 1 paused domain(s) skipped" in lines


def test_sites_sync_without_a_day_uses_today(tmp_path: Path) -> None:
    # default unchanged: a pause made now is honoured by a sync with no day
    paths = health_hub.make(tmp_path)
    site_pause.pause(paths, "javatpoint.com", 7, "dead")
    asked: list[str] = []
    sites.sync(paths, resolves=lambda h: asked.append(h) or False, online=lambda: True)
    assert "javatpoint.com" not in asked and "lwn.net" in asked


def test_recheck_judges_a_pause_on_the_run_day_not_the_clock(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    at = dt.datetime(2026, 12, 9, 8, 0)
    fix = fixes.Fix("f1", at.isoformat(), "pause-domain", "x.com", "dead", "u", True)
    site_pause.pause(paths, "x.com", 7, "dead", at)  # paused 12-09 .. 12-15
    tried = {"x.com": {dt.date(2026, 12, 10)}}
    fixes.recheck(paths, [fix], tried, dt.date(2026, 12, 10))
    assert fix.held is False  # still paused on the run day, yet tried
    over = fixes.Fix("f2", at.isoformat(), "pause-domain", "x.com", "dead", "u", True)
    fixes.recheck(paths, [over], tried, dt.date(2026, 12, 20))
    assert over.held is True  # pause over by then: keep what was recorded


def test_leads_source_failing_5_days_running_is_never_turned_off(
    tmp_path: Path,
) -> None:
    """Whether to fetch a job board is the developer's call (ADR-0103)."""
    days = [f"2026-12-0{d}" for d in range(4, 10)]
    paths = health_hub.make(tmp_path, leads_days=tuple(days))
    folder = paths.agents_dir / "career" / "leads"
    for day in days:
        status = {"remoteok": "100 leads", "hn": "error: HTTP 503"}
        (folder / f"{day}.json").write_text(json.dumps({"status": status}))
    res = _run(paths, resolves=lambda h: True)
    assert [f for f in res.fixes if f.kind == "source-off"] == []
    assert "hn" not in lcfg.load(paths).sources  # still on, untouched
    assert fixes.failing_sources(paths) == ["hn"]  # still reported


def test_undo_of_an_older_source_off_fix_still_works(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    cfg = lcfg.load(paths)
    cfg.sources["hn"] = False
    lcfg.save(paths, cfg)
    old = fixes.Fix(
        "old12345",
        "2026-12-10T08:00:00",
        "source-off",
        "hn",
        "failed 5 lists",
        "workgraph agents career leads sources --on hn",
        True,
    )
    fixes._append(paths, old)
    fixes.undo(paths, "old12345")
    assert lcfg.load(paths).sources["hn"] is True


def test_a_pause_that_did_not_hold_needs_you(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    earlier = dt.datetime(2026, 12, 9, 8, 0)
    fixes._append(
        paths,
        fixes.Fix(
            "abcd1234",
            earlier.isoformat(),
            "pause-domain",
            "javatpoint.com",
            "dead",
            "undo",
            True,
        ),
    )
    site_pause.pause(paths, "javatpoint.com", 7, "dead", earlier)
    # the domain was still tried on 12-10: the pause did not stop it
    res = _run(paths)
    old = next(f for f in res.fixes if f.id == "abcd1234")
    assert old.held is False
    assert any(n.startswith("fix did not hold") for n in res.needs_you)
    assert "NOT HELD" in res.path.read_text()


def test_needs_you_notifies_once(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    posts: list[tuple[str, str]] = []

    def post(t: str, m: str) -> bool:
        posts.append((t, m))
        return True

    first = _run(paths, notify=True, post=post)
    assert (
        first.told and len(posts) == 1 and posts[0][0] == "workgraph health: needs you"
    )
    second = _run(paths, notify=True, post=post)
    assert second.told == [] and len(posts) == 1
