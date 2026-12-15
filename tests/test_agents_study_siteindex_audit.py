# SPDX-License-Identifier: Apache-2.0
"""Random per-site audit of the website index (siteindex_audit)."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_site_audit as cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_audit as audit
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_gold as gold
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 13)
GOOD = (
    "Consistent hashing spreads keys over a ring. Sharding, replication and "
    "caching in distributed systems; load balancing under the CAP theorem. "
) * 5
BAD = "Photos from our summer picnic and the team football match. " * 10


def _goals() -> list[gm.Goal]:
    return [gm.from_text("offer/system-design", "", preset="system-design")]


def _site(paths: HubPaths, host: str, good: int, bad: int) -> list[str]:
    urls = []
    with store.connect(paths, host) as con:
        for i in range(good + bad):
            ok = i < good
            url = f"https://{host}/{'design' if ok else 'picnic'}-{i}"
            store.save_page(
                con,
                {
                    "url": url,
                    "title": (
                        "Consistent hashing and sharding" if ok else "Summer picnic"
                    ),
                    "headings": ["Consistent hashing"] if ok else ["Picnic"],
                    "text": GOOD if ok else BAD,
                    "kind": "post",
                    "status": "ok",
                },
            )
            urls.append(url)
    return urls


def _paths(tmp_path: Path) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    _site(paths, "big.example", 20, 20)
    _site(paths, "mid.example", 15, 10)
    _site(paths, "tiny.example", 3, 2)  # below MIN_PAGES
    return paths


def test_pick_is_random_per_site_fixed_for_the_day_and_kept(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    a = audit.pick(paths, _goals(), DAY, sites=5, per_site=4)
    hosts = [p["host"] for p in a["pages"]]
    assert sorted(set(hosts)) == ["big.example", "mid.example"]  # tiny left out
    assert hosts.count("big.example") == 4 and hosts.count("mid.example") == 4
    assert hosts[0] == "big.example"  # none audited yet: biggest first
    assert audit.day_path(paths, DAY).is_file()
    assert audit.pick(paths, _goals(), DAY, sites=5, per_site=4) == a
    other = audit.pick(paths, _goals(), DAY + dt.timedelta(days=1), sites=5, per_site=4)
    assert [p["url"] for p in other["pages"]] != [p["url"] for p in a["pages"]]
    p = a["pages"][0]
    assert set(p) >= {"host", "url", "title", "score", "goal", "why", "text"}


def test_marked_pages_are_never_picked_and_least_audited_site_goes_first(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    for u in [f"https://big.example/design-{i}" for i in range(3)]:
        audit.record(paths, {"url": u, "title": "x"}, True)
    gm.mark(paths, "https://mid.example/design-0", "useful")  # by hand
    a = audit.pick(paths, _goals(), DAY, sites=1, per_site=40)
    assert {p["host"] for p in a["pages"]} == {"mid.example"}
    assert "https://mid.example/design-0" not in {p["url"] for p in a["pages"]}
    assert len(a["pages"]) == 24


def test_pending_drops_what_was_marked(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    a = audit.pick(paths, _goals(), DAY, sites=2, per_site=3)
    audit.record(paths, a["pages"][0], False)
    assert [p["url"] for p in audit.pending(paths, a)] == [
        p["url"] for p in a["pages"][1:]
    ]


def test_audit_marks_are_normal_marks_with_via(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    audit.record(paths, {"url": "https://big.example/picnic-30", "title": "P"}, False)
    m = audit.marks(paths)["https://big.example/picnic-30"]
    assert m == {"mark": "not-useful", "goal": "*", "title": "P", "via": "audit"}
    gm.mark(paths, "https://big.example/design-1", "useful")
    assert "via" not in audit.marks(paths)["https://big.example/design-1"]
    # site eval counts them like any mark
    assert gold.evaluate(paths, _goals())["labels"] == 2


def test_report_scores_without_the_mark_per_site_with_a_range(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    for i in range(4):  # good pages, marked good
        audit.record(paths, {"url": f"https://big.example/design-{i}"}, True)
    # the index calls this on-goal page relevant, but the person says no
    audit.record(paths, {"url": "https://big.example/design-5"}, False)
    for i in range(20, 23):  # off pages, marked bad
        audit.record(paths, {"url": f"https://big.example/picnic-{i}"}, False)
    # a picnic page marked useful: the scorer, blind to the mark, misses it
    audit.record(paths, {"url": "https://mid.example/picnic-20"}, True)
    gm.mark(paths, "https://mid.example/design-1", "not-useful")  # by hand: left out
    r = audit.report(paths, _goals())
    big = next(s for s in r["sites"] if s["host"] == "big.example")
    assert (big["tp"], big["fp"], big["fn"], big["tn"]) == (4, 1, 0, 3)
    assert big["precision"]["value"] == 0.8 and big["precision"]["n"] == 5
    assert 0 < big["precision"]["low"] < 0.8 < big["precision"]["high"] <= 1
    mid = next(s for s in r["sites"] if s["host"] == "mid.example")
    assert (mid["audited"], mid["fn"]) == (1, 1)
    assert mid["precision"]["value"] is None and mid["recall"]["value"] == 0
    assert r["all"]["audited"] == 9
    assert {w["url"] for w in r["wrong"]} == {
        "https://big.example/design-5",
        "https://mid.example/picnic-20",
    }


def test_wilson_range() -> None:
    assert audit.wilson(0, 0) is None
    lo, hi = audit.wilson(8, 10)
    assert 0.44 < lo < 0.5 and 0.94 < hi < 0.97
    lo, hi = audit.wilson(800, 1000)
    assert hi - lo < 0.06


def _args(**kw: object) -> argparse.Namespace:
    base = {
        "report": False,
        "list": False,
        "host": "",
        "sites": 2,
        "per_site": 2,
        "mark": None,
        "json": False,
    }
    return argparse.Namespace(**{**base, **kw})


def _cfg(paths: HubPaths) -> cfgmod.StudyConfig:
    cfg = cfgmod.load(paths)
    cfg.site_goal_semantic = False
    return cfg


def test_cli_asks_then_reports(tmp_path: Path, monkeypatch, capsys) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr(cli, "_goals", lambda p, c: _goals())
    answers = iter(["y", "n", "s", "q"])
    assert (
        cli.run(_args(), paths, _cfg(paths), ask=lambda _: next(answers), today=DAY)
        == 0
    )
    got = [m for m in audit.marks(paths).values() if m.get("via") == "audit"]
    assert sorted(m["mark"] for m in got) == ["not-useful", "useful"]
    assert "2 marked" in capsys.readouterr().out
    assert cli.run(_args(report=True), paths, _cfg(paths)) == 0
    out = capsys.readouterr().out
    assert "all audited pages (2)" in out and "precision" in out


def test_cli_mark_and_list(tmp_path: Path, monkeypatch, capsys) -> None:
    paths = _paths(tmp_path)
    monkeypatch.setattr(cli, "_goals", lambda p, c: _goals())
    u = "https://big.example/design-2"
    assert cli.run(_args(mark=[u, "useful"]), paths, _cfg(paths)) == 0
    assert audit.marks(paths)[u]["via"] == "audit"
    assert cli.run(_args(mark=[u, "maybe"]), paths, _cfg(paths)) == 2
    assert cli.run(_args(list=True), paths, _cfg(paths), today=DAY) == 0
    out = capsys.readouterr().out
    assert "index says" in out and "--mark URL" in out


def test_cli_without_goals(tmp_path: Path, monkeypatch, capsys) -> None:
    paths = HubPaths(home=tmp_path)
    monkeypatch.setattr(cli, "_goals", lambda p, c: [])
    assert cli.run(_args(), paths, _cfg(paths)) == 1
    assert "no goal" in capsys.readouterr().out
