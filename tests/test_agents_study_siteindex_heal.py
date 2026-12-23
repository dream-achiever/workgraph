# SPDX-License-Identifier: Apache-2.0
"""Hourly self-repair of the website index (``siteindex_heal``), page
families a site's server always fails (``siteindex_broken``) and the STAR
scan that reads only new pages. Built from the failures of 2026-12-17."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from health_hub import row
from workgraph.agents.context import HubPaths
from workgraph.agents.health import evidence
from workgraph.agents.study import siteindex_broken as broken
from workgraph.agents.study import siteindex_heal as heal
from workgraph.agents.study import siteindex_run
from workgraph.agents.study import siteindex_star as star
from workgraph.agents.study import siteindex_store as store

NOW = dt.datetime(2026, 12, 17, 17, 30)
TODAY = NOW.date()
KILL_TAIL = (
    "site interviewing.io: read 20, skipped 0, failed 0\n"
    "Current thread 0x00000001fc872180 (most recent call first):\n"
    '  File "/x/site-packages/workgraph/agents/study/siteindex_star.py", '
    "line 228 in is_story\n"
    '  File "/x/site-packages/workgraph/agents/study/siteindex_run.py", '
    "line 440 in run\n\n[timed out after 900s]"
)
NO_PY = "cannot start /a/bin/python"
NO_NET = "network: no default route"
SOL = "https://www.bugfree.ai/practice/{}/{}/solutions"


def _history(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    p = evidence.history_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _at(minutes_ago: int) -> str:
    return (NOW - dt.timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def _killed(minutes_ago: int) -> dict[str, Any]:
    return row("study-sites", _at(minutes_ago), 902, "failed", exit=124, tail=KILL_TAIL)


def _ok(minutes_ago: int) -> dict[str, Any]:
    return row("study-sites", _at(minutes_ago), 450)


# ---------------------------------------------------------------- broken


def test_shape_and_label() -> None:
    assert broken.shape(SOL.format("ml", "news-feed")) == "practice/4/solutions"
    assert broken.label("practice/4/solutions") == "/practice/*/*/solutions"
    lc = "https://www.bugfree.ai/practice/leetcode/lc_{}"
    assert broken.shape(lc.format(359)) == broken.shape(lc.format(2286))
    assert broken.label(broken.shape(lc.format(1))) == "/practice/*/lc_#"
    assert broken.shape("https://x.org/blog/2024/a-post") != broken.shape(
        "https://x.org/blog/2024/b-post"
    )  # a blog's posts never form one family
    assert broken.shape("https://x.org/blog/post") == ""  # too broad
    assert broken.shape("https://x.org/") == ""
    assert broken.blocks({"practice/4/solutions"}, SOL.format("a", "b"))
    assert not broken.blocks(set(), SOL.format("a", "b"))
    assert not broken.blocks({"practice/4/solutions"}, "https://x.org/practice/a/b")


def _bugfree(paths: HubPaths, days: list[str], n: int = 6) -> None:
    with store.connect(paths, "bugfree.ai") as con:
        con.execute(
            "INSERT INTO pages(url, status, fetched) VALUES (?, 'ok', ?)",
            ("https://www.bugfree.ai/practice/ml/news-feed", days[0]),
        )
        for i in range(n):
            con.execute(
                "INSERT INTO pages(url, status, fetched) VALUES (?, 'network', ?)",
                (SOL.format("ml", f"p{i}"), days[i % len(days)]),
            )
        store.enqueue(con, SOL.format("data", "q9"), 1, 1.0, "link", "", "")
        store.enqueue(
            con, "https://www.bugfree.ai/practice/ml/other", 1, 1.0, "", "", ""
        )


def test_learn_gives_up_a_family_the_server_always_fails(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _bugfree(paths, ["2026-12-15", "2026-12-17"])
    with store.connect(paths, "bugfree.ai", create=False) as con:
        got = broken.learn(con, TODAY)
        assert got == {
            "shapes": {"practice/4/solutions": 6},
            "gaveup": 6,
            "dequeued": 1,
        }
        left = [r[0] for r in con.execute("SELECT url FROM queue")]
        assert left == ["https://www.bugfree.ai/practice/ml/other"]
        assert broken.kept(con, TODAY) == {"practice/4/solutions"}
        assert broken.kept(con, TODAY + dt.timedelta(days=broken.KEEP_DAYS)) == set()
        # learned once: a second pass reports nothing new
        assert broken.learn(con, TODAY)["shapes"] == {}


@pytest.mark.parametrize(
    "days, n",
    [
        (["2026-12-17"], 6),  # one day: could be one outage
        (["2026-12-15", "2026-12-17"], broken.MIN_PAGES - 1),  # too few pages
    ],
)
def test_learn_leaves_an_outage_or_a_few_pages_alone(
    tmp_path: Path, days: list[str], n: int
) -> None:
    paths = HubPaths(tmp_path)
    _bugfree(paths, days, n)
    with store.connect(paths, "bugfree.ai", create=False) as con:
        assert broken.learn(con, TODAY)["shapes"] == {}
        assert (
            con.execute("SELECT count(*) FROM pages WHERE status='gaveup'").fetchone()[
                0
            ]
            == 0
        )


def test_learn_needs_the_server_to_answer_and_no_good_page_of_the_shape(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _bugfree(paths, ["2026-12-15", "2026-12-16"])
    with store.connect(paths, "bugfree.ai", create=False) as con:
        # the only good page was read on 12-15: the server answered that day
        con.execute("UPDATE pages SET fetched='2026-12-01' WHERE status='ok'")
        assert broken.learn(con, TODAY)["shapes"] == {}  # never answered then
        con.execute(
            "INSERT INTO pages(url, status, fetched) VALUES (?, 'ok', '2026-12-16')",
            (SOL.format("ml", "works"),),
        )
        assert broken.learn(con, TODAY)["shapes"] == {}  # the shape can be read


# ------------------------------------------------------------------ heal


def test_kind_and_where_name_each_failure() -> None:
    r = evidence.Run(
        job="study-sites", status="failed", start=NOW, seconds=902,
        reason="", deferred=[], exit=124, tail=KILL_TAIL, remedy="",
    )  # fmt: skip
    assert heal.kind(r) == "killed"
    assert heal.where(r.tail) == "siteindex_star:is_story"
    assert heal.where("no stack") == ""
    r.exit, r.tail = 127, "cannot start /u/tools/workgraph/bin/python: [Errno 2]"
    assert heal.kind(r) == "reinstall"
    r.exit, r.tail = (
        1,
        "ImportError: cannot import name 'siteindex_list' from 'workgraph",
    )
    assert heal.kind(r) == "reinstall"
    r.tail = "ValueError: bad"
    assert heal.kind(r) == "crash"
    r.status, r.deferred = "deferred", ["network: no default route"]
    assert heal.kind(r) == "offline"
    r.status = "ok"
    assert heal.kind(r) == "ok"


def test_two_kills_shrink_the_crawl_and_clean_runs_grow_it_back(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _history(paths, [_killed(200), _ok(150), _killed(60)])
    out = heal.run(paths, now=NOW)
    assert out["crawl_minutes"] == siteindex_run.JOB_MINUTES - heal.STEP
    assert heal.crawl_minutes(paths, siteindex_run.JOB_MINUTES) == 5.0
    assert out["failures"]["killed"] == 2
    assert out["killed_in"] == {"siteindex_star:is_story": 2}
    assert any("crawl share 6 -> 5 min" in a for a in out["actions"])
    # the next hour, no new kill: no second cut for the same kills
    later = NOW + dt.timedelta(hours=1)
    assert heal.run(paths, now=later)["crawl_minutes"] == 5.0
    # six clean runs after the change: one minute back, then the default
    rows = [_killed(200), _killed(60)] + [
        row("study-sites", (NOW + dt.timedelta(minutes=10 * i)).isoformat(), 450)
        for i in range(1, 7)
    ]
    _history(paths, rows)
    out = heal.run(paths, now=NOW + dt.timedelta(hours=2))
    assert out["crawl_minutes"] == siteindex_run.JOB_MINUTES
    assert "crawl_minutes" not in heal.load(paths)  # back to the code's value


def test_a_kill_at_the_floor_delays_growth_by_six_runs_not_a_day(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    store.root(paths).mkdir(parents=True, exist_ok=True)
    state = {
        "crawl_minutes": heal.MIN_CRAWL,
        "crawl_changed": (NOW - dt.timedelta(minutes=400)).isoformat(),
    }
    (store.root(paths) / "heal.json").write_text(json.dumps(state))
    kills = [_killed(350), _killed(300)]
    _history(paths, kills + [_ok(60 - 10 * i) for i in range(5)])
    assert heal.run(paths, now=NOW)["crawl_minutes"] == heal.MIN_CRAWL
    _history(paths, kills + [_ok(60 - 10 * i) for i in range(6)])
    out = heal.run(paths, now=NOW)
    assert out["crawl_minutes"] == heal.MIN_CRAWL + heal.STEP
    # the old kills do not shrink it again an hour later
    later = NOW + dt.timedelta(hours=1)
    assert heal.run(paths, now=later)["crawl_minutes"] == heal.MIN_CRAWL + heal.STEP


def test_crawl_never_shrinks_under_the_floor(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    (store.root(paths)).mkdir(parents=True, exist_ok=True)
    (store.root(paths) / "heal.json").write_text('{"crawl_minutes": 1}')
    assert heal.crawl_minutes(paths, 6.0) == heal.MIN_CRAWL
    (store.root(paths) / "heal.json").write_text('{"crawl_minutes": "x"}')
    assert heal.crawl_minutes(paths, 6.0) == 6.0
    (store.root(paths) / "heal.json").write_text("not json")
    assert heal.crawl_minutes(paths, 6.0) == 6.0


def test_heal_learns_broken_families_of_sites_that_failed_in_the_log(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _bugfree(paths, ["2026-12-15", "2026-12-17"])
    log = evidence.job_log_dir(paths) / "study-sites.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        f"=== {_at(30)} $ workgraph agents study site index --scheduled\n"
        "site bugfree.ai: read 20, skipped 36, failed 35, sign-in walls 0\n"
        "site gone.org: read 1, skipped 0, failed 9, sign-in walls 0\n"
        "=== exit 0\n\n"
        f"=== {_at(60 * 30)} $ workgraph agents study site index --scheduled\n"
        "site old.org: read 1, skipped 0, failed 50, sign-in walls 0\n"
        "=== exit 0\n"
    )
    _history(paths, [_ok(30)])
    out = heal.run(paths, now=NOW)
    assert out["actions"] == [
        "bugfree.ai: /practice/*/*/solutions fails on the site's server "
        "(6 pages): given up 6, out of the queue 1; not queued for 30 days"
    ]
    text = (store.root(paths) / "heal.md").read_text()
    assert "fixed: bugfree.ai: /practice/*/*/solutions" in text
    assert "no failures" in text


def test_heal_reports_crashes_and_reinstalls_without_a_good_run_since(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _history(
        paths,
        [
            _ok(90),
            row("study-sites", _at(60), 1, "failed", tail="Traceback\nKeyError: 'x'"),
            row("study-sites", _at(40), 0, "failed", exit=127, tail=NO_PY),
            row("study-sites-status", _at(20), 0, "deferred", deferred=[NO_NET]),
            row("other-job", _at(10), 1, "failed"),
        ],
    )  # fmt: skip
    out = heal.run(paths, now=NOW)
    assert out["failures"] == {"crash": 1, "reinstall": 1, "offline": 1}
    assert len(out["needs_you"]) == 2
    assert "KeyError: 'x'" in out["needs_you"][0]
    assert "reinstalled mid-run" in out["needs_you"][1]
    shown = "\n".join(heal.lines(out))
    assert "needs a code change or you" in shown
    # a good run after the reinstall: nothing left for you there
    _history(paths, [row("study-sites", _at(40), 0, "failed", exit=127), _ok(5)])
    assert heal.run(paths, now=NOW)["needs_you"] == []


def test_alive_job_heals_first_within_its_hour() -> None:
    job = siteindex_run.alive_job()
    assert [s.argv[4] for s in job.steps] == ["heal", "alive"]
    assert job.steps[0].timeout_s == siteindex_run.HEAL_SECONDS
    assert job.every_minutes == 60 and job.requires == ["network"]


def test_job_uses_the_healed_crawl_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(siteindex_run, "run", lambda p, **kw: seen.update(kw) or {})
    monkeypatch.setattr(siteindex_run, "review_step", lambda p, log: {})
    monkeypatch.setattr(siteindex_run, "remind", lambda *a: {})
    logs: list[str] = []
    siteindex_run.job(paths, online=True, log=logs.append, today=TODAY)
    assert seen["minutes"] == siteindex_run.JOB_MINUTES
    store.root(paths).mkdir(parents=True, exist_ok=True)
    (store.root(paths) / "heal.json").write_text('{"crawl_minutes": 4}')
    siteindex_run.job(paths, online=True, log=logs.append, today=TODAY)
    assert seen["minutes"] == 4.0
    assert "crawl share 4 min (runs were killed lately)" in logs[-1]


def test_cli_heal_and_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import argparse

    from workgraph.agents.study import cli_site_heal

    paths = HubPaths(tmp_path)
    args = argparse.Namespace(show=True, scheduled=False)
    assert cli_site_heal.run(args, paths, None) == 1  # type: ignore[arg-type]
    args.show = False
    assert cli_site_heal.run(args, paths, None) == 0  # type: ignore[arg-type]
    assert "nothing to repair" in capsys.readouterr().out
    args.show = True
    assert cli_site_heal.run(args, paths, None) == 0  # type: ignore[arg-type]
    assert "# Site index heal" in capsys.readouterr().out


def test_cli_heal_never_fails_the_hourly_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from workgraph.agents.study import cli_site_heal

    def boom(paths: HubPaths) -> Any:
        raise RuntimeError("history unreadable")

    monkeypatch.setattr(heal, "run", boom)
    args = argparse.Namespace(show=False, scheduled=True)
    assert cli_site_heal.run(args, HubPaths(tmp_path), None) == 0  # type: ignore[arg-type]
    args.scheduled = False
    assert cli_site_heal.run(args, HubPaths(tmp_path), None) == 1  # type: ignore[arg-type]


# ------------------------------------------------------------------ STAR


def _outage(paths: HubPaths, url: str, day: str) -> None:
    from test_agents_study_siteindex_star import POSTMORTEM

    heads = ["Database outage on 3 March", "Timeline", "Root cause", "Lessons learned"]
    with store.connect(paths, "blog.example.com") as con:
        con.execute(
            "INSERT INTO pages(url, title, kind, headings, text, status, fetched) "
            "VALUES (?, ?, 'post', ?, ?, 'ok', ?)",
            (url, "Database outage | Example", json.dumps(heads), POSTMORTEM, day),
        )  # fmt: skip


def test_star_cards_read_only_pages_since_the_last_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    _outage(paths, "https://blog.example.com/a", "2026-12-16")
    assert star.cards(paths, day=TODAY) == 1
    checked: list[str] = []
    real = star.is_incident

    def spy(title: str, heads: list[str], text: str, host: str = "") -> bool:
        checked.append(title)
        return real(title, heads, text, host)

    monkeypatch.setattr(star, "is_incident", spy)
    _outage(paths, "https://blog.example.com/b", "2026-12-17")
    assert star.cards(paths, day=TODAY) == 1  # the new page carded
    # pages of the watermark day (12-16) are looked at once more: a page read
    # later that day would otherwise be missed
    assert len(checked) == 2
    checked.clear()
    assert star.cards(paths, day=TODAY) == 0
    assert len(checked) == 1  # only 12-17 now; the 12-16 page is not read
    # the full list (site incidents, pairs) still sees every page
    assert len(star.incidents(paths)) == 2


def test_star_cards_keep_the_watermark_when_the_limit_stops_them(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_practice as practice

    paths = HubPaths(tmp_path)
    _outage(paths, "https://blog.example.com/a", "2026-12-16")
    _outage(paths, "https://blog.example.com/b", "2026-12-17")
    assert star.cards(paths, limit=1, day=TODAY) == 1
    assert "star_seen" not in practice.progress(paths)  # the rest waits
    assert star.cards(paths, limit=1, day=TODAY) == 1
    assert practice.progress(paths)["star_seen"] == {"blog.example.com": "2026-12-17"}
