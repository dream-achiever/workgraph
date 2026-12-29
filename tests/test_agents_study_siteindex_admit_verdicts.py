# SPDX-License-Identifier: Apache-2.0
"""A discovered site joins on its own pages (``admit``), and every site gets a
verdict, a reason, a day and titles from the pages read (``verdicts``)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import types
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import cli_site_triage as cli
from workgraph.agents.study.siteindex import (
    admit,
    job,
    review,
    run,
    signin,
    sources,
    store,
    triage,
    verdicts,
)
from workgraph.agents.study.siteindex import goal as gm

DAY = dt.date(2026, 12, 28)
GOAL = gm.from_text("offer/system-design", "", preset="system-design")
LESSON = (
    "<html><head><title>How consistent hashing works {n}</title></head><body><h1>"
    "How consistent hashing works {n}</h1><h2>Consistent hashing and sharding</h2><p>"
    + "Consistent hashing spreads keys over shards, so load balancing and "
    "replication keep working when a cache node leaves the ring. " * 12
    + "</p></body></html>"
)
OTHER = (
    "<html><head><title>Our garden {n}</title></head><body><h1>Our garden {n}</h1><p>"
    + "We plant tomatoes in spring and water them each evening in summer. " * 14
    + "</p></body></html>"
)


class Site:
    """Pages of one kind under ``/learn/``, nothing elsewhere."""

    def __init__(self, html: str) -> None:
        self.html, self.asked = html, 0

    def __call__(self, url: str, *a: Any, **k: Any) -> bytes:
        self.asked += 1
        if "/learn/" not in url:
            return b""  # no robots.txt, sitemap or guessed page
        return self.html.format(n=url.rsplit("/", 1)[-1]).encode()


def _row(host: str, n: int = 5) -> dict[str, Any]:
    return {
        "host": host,
        "value": 9,
        "status": "suggested",
        "anchors": ["consistent hashing"],
        "seeds": [f"https://{host}/learn/consistent-hashing/{i}" for i in range(n)],
    }


def _suggest(paths: HubPaths, *rows: dict[str, Any]) -> None:
    data = sources.load(paths)
    data["discovered"].update({r["host"]: r for r in rows})
    sources._save(paths, data)


# ------------------------------------------------------------------- admit
def test_sample_scores_the_sites_own_pages() -> None:
    own = admit.sample(_row("a.example"), [GOAL], DAY, get=Site(LESSON), pause=0)
    assert own is not None and own["day"] == "2026-12-28"
    assert own["read"] == own["good"] == 5 and admit.enough(own)
    assert len(own["titles"]) == 3 and "consistent hashing" in own["titles"][0]


def test_good_link_texts_do_not_let_a_site_in() -> None:
    own = admit.sample(_row("b.example"), [GOAL], DAY, get=Site(OTHER), pause=0)
    assert own is not None and own["good"] == 0 and not admit.enough(own)


def test_copies_of_one_page_count_once() -> None:
    """2026-12-29: one front page, read at three addresses, let a site in."""
    same = LESSON.replace("{n}", "")
    own = admit.sample(_row("c.example"), [GOAL], DAY, get=Site(same), pause=0)
    assert own["read"] == 5 and own["good"] == 1 and not admit.enough(own)
    assert own["titles"] == ["How consistent hashing works"]


def test_a_dead_host_reads_nothing_and_is_tried_again() -> None:
    def dead(url: str, *a: Any, **k: Any) -> bytes:
        raise urllib.error.URLError("nodename nor servname provided")

    own = admit.sample(_row("a.example"), [GOAL], DAY, get=dead, pause=0)
    assert own == {"day": "2026-12-28", "read": 0, "good": 0, "titles": []}
    assert not admit.fresh({"own": own}, DAY + dt.timedelta(days=8))


def test_fresh() -> None:
    def row(day: str, read: int) -> dict[str, Any]:
        return {"own": {"day": day, "read": read}}

    assert admit.fresh(row("2026-12-01", 10), DAY)
    assert not admit.fresh(row("2026-09-01", 10), DAY)  # long ago
    assert admit.fresh(row("2026-12-27", 0), DAY)
    assert not admit.fresh(row("2026-12-20", 0), DAY)  # it could not be read
    assert not admit.fresh({}, DAY) and not admit.fresh({"own": {"day": "x"}}, DAY)


def test_auto_decide_on_own_pages(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, _row("good.example"), _row("weak.example"), _row("threads.net"))
    asked: list[str] = []

    def own(row: dict[str, Any]) -> dict[str, Any]:
        asked.append(row["host"])
        good = 6 if row["host"] == "good.example" else 2
        return {"day": DAY.isoformat(), "read": 10, "good": good, "titles": ["t"]}

    got = sources.auto_decide(paths, None, DAY, own=own)
    assert got == {"approved": 1, "rejected": 1, "waiting": 1}
    d = sources.load(paths)["discovered"]
    assert d["good.example"]["status"] == "approved"
    assert d["good.example"]["own"]["good"] == 6  # the evidence is kept
    # ten pages never turn a site away, and are not read again tomorrow
    assert d["weak.example"]["status"] == "suggested"
    assert d["weak.example"]["own"]["good"] == 2
    assert asked == ["good.example", "weak.example"]
    sources.auto_decide(paths, None, DAY + dt.timedelta(days=1), own=own)
    assert len(asked) == 2


def test_your_decision_while_pages_are_read_wins(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, _row("a.example"))

    def own(row: dict[str, Any]) -> dict[str, Any]:
        sources.decide(paths, "a.example", "rejected")
        return {"day": DAY.isoformat(), "read": 10, "good": 9, "titles": []}

    assert sources.auto_decide(paths, None, DAY, own=own)["approved"] == 0
    assert sources.load(paths)["discovered"]["a.example"]["status"] == "rejected"


def test_a_dead_site_does_not_hold_the_others_back(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _suggest(paths, _row("a.example"), _row("b.example"))

    def own(row: dict[str, Any]) -> dict[str, Any]:
        n = 0 if row["host"] == "a.example" else 10
        return {"day": DAY.isoformat(), "read": n, "good": n, "titles": []}

    got = sources.auto_decide(paths, None, DAY, own=own)
    assert got == {"approved": 1, "rejected": 0, "waiting": 1}


def test_a_new_scan_keeps_what_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    own = {"day": "2026-12-20", "read": 10, "good": 1, "titles": ["t"]}
    _suggest(paths, _row("a.example") | {"own": own})
    link = {"https://a.example/learn/x": "consistent hashing"}
    cited = {"a.example": {"pages": {1, 2, 3}, "sites": {"x", "y"}, "links": link}}
    monkeypatch.setattr(sources, "_cited", lambda p: cited)
    sources.discover(paths, [GOAL], DAY)
    assert sources.load(paths)["discovered"]["a.example"]["own"] == own


def test_job_step_reads_pages_when_a_goal_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study.siteindex import frontier

    paths = HubPaths(home=tmp_path)
    _suggest(paths, *(_row(f"s{i}.example") for i in range(admit.PER_RUN + 2)))
    asked: list[str] = []

    def sample(row: Any, goals: Any, today: Any) -> dict[str, Any]:
        asked.append(row["host"])
        return {"day": DAY.isoformat(), "read": 10, "good": 5, "titles": []}

    keep = run.DOCTOR_SECONDS + run.SIGNIN_SECONDS + run.STOP_MARGIN
    monkeypatch.setattr(frontier, "for_run", lambda *a: [GOAL])
    monkeypatch.setattr(admit, "sample", sample)
    # less than one sample's full time left: a half-read site would be judged
    monkeypatch.setattr(run, "_left", lambda: keep + admit.MINUTES * 60 - 5)
    assert job.sources_step(paths, types.SimpleNamespace(), DAY)["approved"] == 0
    assert asked == []
    monkeypatch.setattr(run, "_left", lambda: 5000.0)
    got = job.sources_step(paths, types.SimpleNamespace(), DAY)
    assert got["approved"] == admit.PER_RUN == len(asked)


# ---------------------------------------------------------------- verdicts
def _index(paths: HubPaths, host: str, pages: list[tuple[str, float]]) -> None:
    with store.connect(paths, host) as con:
        for i, (path, s) in enumerate(pages):
            con.execute(
                "INSERT INTO pages (url, title, status, content, dormant) "
                "VALUES (?, ?, 'ok', ?, 0)",
                (f"https://{host}{path}{i}", f"Title {i} {s}", s),
            )


def _approve(paths: HubPaths, *hosts: str) -> None:
    _suggest(paths, *(_row(h) | {"status": "approved"} for h in hosts))


def _pages(
    n: int, good: int, root: str = "/a/", rest: str = "/b/"
) -> list[tuple[str, float]]:
    return [(root, 0.9)] * good + [(rest, 0.1)] * (n - good)


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    paths = HubPaths(home=tmp_path)
    from workgraph.agents.study.siteindex import crawl

    def plan(p: HubPaths) -> list[dict[str, Any]]:
        return sources.extra_sites(p)

    monkeypatch.setattr(crawl, "candidates", plan)
    return paths


def _by(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["host"]: r for r in rows}


def test_every_site_has_a_verdict_and_a_reason(hub: HubPaths) -> None:
    hosts = ["poor.example", "few.example", "part.example", "good.example"]
    _approve(hub, *hosts, "unread.example", "kept.example", "mine.example")
    _index(hub, "poor.example", _pages(60, 1, "/x/", "/x/"))
    _index(hub, "few.example", _pages(20, 0))
    _index(hub, "part.example", _pages(60, 20))
    _index(hub, "good.example", _pages(60, 30, "/a/", "/a/"))
    _index(hub, "kept.example", _pages(60, 0))
    _index(hub, "mine.example", _pages(60, 0))
    _index(hub, "stray.example", _pages(60, 0))  # an index no plan names
    review.remember_kept(hub, ["kept.example"])
    triage.set_manual(hub, "mine.example", "keep", "I read it")
    rows = verdicts.build(hub)
    got = _by(rows)
    assert {h: r["verdict"] for h, r in got.items()} == {
        "poor.example": "remove",
        "few.example": "keep",
        "part.example": "keep only this section",
        "good.example": "keep",
        "unread.example": "keep",
        "kept.example": "keep",
        "mine.example": "keep",
        "stray.example": "keep",
    }
    assert all(r["why"] and r["day"] and r["titles"] for r in rows)
    assert got["poor.example"]["why"] == "1 of 60 pages read fit a goal"
    assert got["part.example"]["roots"] == ["/a/"]
    assert "too few read" in got["few.example"]["why"]
    assert "not read yet" in got["unread.example"]["why"]
    assert rows[0]["host"] == "poor.example"  # removals first
    saved = json.loads(verdicts.write(hub, rows).read_text())
    assert saved["poor.example"]["verdict"] == "remove"
    assert "remove: poor.example" in verdicts.render(rows)


def test_sampled_pages_are_the_evidence_of_an_unread_site(hub: HubPaths) -> None:
    own = {"day": "2026-12-28", "read": 10, "good": 4, "titles": ["Paxos made live"]}
    _suggest(hub, _row("a.example") | {"status": "approved", "own": own})
    row = verdicts.build(hub)[0]
    assert row["why"] == "not read yet: 4 of 10 sampled pages fit"
    assert row["titles"] == ["Paxos made live"]


def _args(**kw: Any) -> argparse.Namespace:
    base = dict.fromkeys(("undo", "drop", "path", "keep", "forget"), None)
    more = {"json": False, "apply": False, "every": True, "only": []}
    return argparse.Namespace(**{**base, **more, **kw})


def test_apply_only_the_named_hosts_and_undo(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = cfgmod.StudyConfig()
    _approve(hub, "poor.example", "bad.example", "part.example", "good.example")
    _index(hub, "poor.example", _pages(60, 1, "/x/", "/x/"))
    _index(hub, "bad.example", _pages(60, 0))
    _index(hub, "part.example", _pages(60, 20))
    _index(hub, "good.example", _pages(60, 30, "/a/", "/a/"))
    assert cli.run(_args(), hub, cfg) == 0  # a dry run changes no site
    assert signin.choices(hub) == {} and triage.kept_paths(hub) == {}
    assert cli.run(_args(apply=True), hub, cfg) == 2  # no hosts named
    only = ["poor.example", "part.example", "good.example"]
    assert cli.run(_args(apply=True, only=only), hub, cfg) == 0
    assert signin.choices(hub) == {"poor.example": "skip"}
    assert triage.kept_paths(hub) == {"part.example": ("/a/",)}
    assert "bad.example" in store.hosts(hub)  # not named: untouched
    assert "unchanged (verdict keep, or unknown): good.example" in (
        capsys.readouterr().out
    )
    day = next(iter(triage.load(hub)["applied"]))
    assert cli.run(_args(undo=day), hub, cfg) == 0
    assert signin.choices(hub) == {} and triage.kept_paths(hub) == {}


# ------------------------------------------------------- verdicts in the job
@pytest.fixture
def goal_set(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.study.siteindex import frontier

    monkeypatch.setattr(frontier, "for_run", lambda *a: [GOAL])
    monkeypatch.setattr(run, "_left", lambda: 5000.0)


def _saved(paths: HubPaths) -> dict[str, Any]:
    got: dict[str, Any] = json.loads((store.root(paths) / verdicts.NAME).read_text())
    return got


def _age(paths: HubPaths, day: str) -> None:
    old = {h: r | {"day": day} for h, r in _saved(paths).items()}
    (store.root(paths) / verdicts.NAME).write_text(json.dumps(old))


@pytest.mark.usefixtures("goal_set")
def test_the_job_saves_a_verdict_for_a_site_that_joined(hub: HubPaths) -> None:
    today = verdicts.clock.local().date()
    cfg = types.SimpleNamespace()
    _approve(hub, "a.example")
    assert job.verdicts_step(hub, cfg, today) == 1
    _approve(hub, "b.example")
    assert job.verdicts_step(hub, cfg, today) == 0  # saved today already
    assert job.verdicts_step(hub, cfg, today, again=True) == 2  # b just joined
    assert set(_saved(hub)) == {"a.example", "b.example"}
    _age(hub, "2026-01-01")
    assert job.verdicts_step(hub, cfg, today) == 2  # a new day
    assert signin.choices(hub) == {} and triage.kept_paths(hub) == {}


@pytest.mark.usefixtures("goal_set")
@pytest.mark.parametrize("text", ["{broken", "[]", '{"a.example": 1}', "{}"])
def test_a_broken_verdict_file_is_written_again(hub: HubPaths, text: str) -> None:
    _approve(hub, "a.example")
    store.root(hub).mkdir(parents=True, exist_ok=True)
    (store.root(hub) / verdicts.NAME).write_text(text)
    assert verdicts.daily(hub, DAY.isoformat()) == 1
    assert _saved(hub)["a.example"]["verdict"] == "keep"


@pytest.mark.usefixtures("goal_set")
def test_verdicts_wait_without_time_or_goal_and_never_fail_the_job(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study.siteindex import frontier

    cfg, logs = types.SimpleNamespace(), list[str]()
    _approve(hub, "a.example")
    monkeypatch.setattr(run, "_left", lambda: job.VERDICTS_SECONDS)
    assert job.verdicts_step(hub, cfg, DAY) == 0  # no time to spare
    monkeypatch.setattr(run, "_left", lambda: None)  # by hand: no limit
    monkeypatch.setattr(frontier, "for_run", lambda *a: [])
    assert job.verdicts_step(hub, cfg, DAY) == 0  # no goal: nothing to judge by
    monkeypatch.setattr(frontier, "for_run", lambda *a: [GOAL])

    def broken(p: HubPaths) -> list[dict[str, Any]]:
        raise OSError("disk full")

    monkeypatch.setattr(verdicts, "build", broken)
    assert job.verdicts_step(hub, cfg, DAY, log=logs.append) == 0
    assert logs == ["site verdicts skipped: OSError: disk full"]
    assert not (store.root(hub) / verdicts.NAME).exists()
