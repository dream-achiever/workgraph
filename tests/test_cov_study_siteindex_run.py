# SPDX-License-Identifier: Apache-2.0
"""The website index run (ADR-0077 §39): site order, skips, per-site
failures, upkeep errors, the job's steps and the helper fallbacks. The crawl
itself and every collaborator are faked; nothing reaches the web."""

from __future__ import annotations

import datetime as dt
import types
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import (
    siteindex_blocklist,
    siteindex_discard,
    siteindex_list,
    siteindex_star,
)
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_practice as practice
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_run_goal as run_goal
from workgraph.agents.study import siteindex_score_model as score_model
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_signin_queue as squeue
from workgraph.agents.study import siteindex_store as store

DAY = dt.date(2026, 12, 10)


def _site(host: str, **extra: Any) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", **extra}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Every collaborator of ``run.run`` as a recorded fake."""
    w: dict[str, Any] = {
        "sites": [],
        "crawled": [],
        "results": {},
        "after_crawl": set(),
    }

    def fake_crawl(paths: HubPaths, s: dict[str, Any], **kw: Any) -> dict[str, Any]:
        w["crawled"].append(s["host"])
        got = w["results"].get(s["host"], {"read": 1})
        if isinstance(got, Exception):
            raise got
        return dict(got)

    monkeypatch.setattr(run, "_goals", lambda p, t, log: (["goal"], True))
    monkeypatch.setattr(run, "_plan", lambda p, g, c, log: (c, run_goal.Ctx()))
    monkeypatch.setattr(run, "_new_bookmarks_first", lambda p, c, t, log: c)
    monkeypatch.setattr(siteindex_blocklist, "refresh", lambda p, log: None)
    monkeypatch.setattr(siteindex_discard, "sweep", lambda p: ["x"])
    monkeypatch.setattr(siteindex_discard, "company_leftovers", lambda p, e: ["y"])
    monkeypatch.setattr(siteindex_discard, "summary", lambda rows: "a.org (dead)")
    monkeypatch.setattr(crawl, "candidates", lambda p: list(w["sites"]))
    monkeypatch.setattr(crawl, "crawl", fake_crawl)
    monkeypatch.setattr(signin, "choices", lambda p: {})
    monkeypatch.setattr(planner, "pages_for", lambda s, pages: pages - 1)
    monkeypatch.setattr(run_goal, "after_site", lambda *a: None)

    def finish(*a: Any) -> Any:
        raise RuntimeError("goal store locked")

    monkeypatch.setattr(run_goal, "finish", finish)
    monkeypatch.setattr(practice, "cards", lambda p, day: 2)

    def star(p: HubPaths, day: dt.date, stop: Any = None) -> int:
        raise OSError("postmortems unreadable")

    monkeypatch.setattr(siteindex_star, "cards", star)
    monkeypatch.setattr(siteindex_list, "refresh", lambda p, stop=None: None)
    monkeypatch.setattr(
        squeue, "after_crawl", lambda p, host, got, day: host in w["after_crawl"]
    )
    monkeypatch.setattr(
        score_model, "rerank", lambda p, host, goals, border: (len(border), "slow")
    )
    return w


def _go(paths: HubPaths, **kw: Any) -> tuple[dict[str, Any], list[str]]:
    logs: list[str] = []
    args: dict[str, Any] = {
        "get": lambda url, private=None: b"",
        "pause": 0,
        "today": DAY,
        "is_signed": lambda h, host: False,
        "signin_first": False,
        "log": logs.append,
        "home": paths.home,
    }
    args.update(kw)
    return run.run(paths, **args), logs


def test_run_skips_reruns_fails_and_upkeep_errors(
    tmp_path: Path, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    world["sites"] = [
        _site("fresh.org", fresh=True),
        _site("rest.org"),
        _site("bad.org"),
        _site("signed.org"),
        _site("ok.org"),
    ]
    world["results"] = {
        "bad.org": OSError("Bad file descriptor"),
        "ok.org": {"read": 3, "border": [{"url": "u"}]},
    }
    world["after_crawl"] = {"signed.org"}
    monkeypatch.setattr(
        run, "_unreachable_today", lambda p, s, t: s["host"] == "fresh.org"
    )
    monkeypatch.setattr(run, "_resting", lambda p, s, t: s["host"] == "rest.org")
    out, logs = _go(
        paths,
        skip_done=True,
        max_sites=10,
        is_signed=lambda h, host: host == "signed.org",
    )
    assert world["crawled"] == ["bad.org", "signed.org", "ok.org"]
    assert "Bad file descriptor" in out["sites"]["bad.org"]["error"]
    assert out["sites"]["ok.org"] == {"read": 3}  # border pages went to the model
    assert out["cards"] == 2
    text = "\n".join(logs)
    assert "skipped or left-out sites: a.org (dead)" in text
    assert "company sites without posts: a.org (dead)" in text
    assert "site bad.org: failed (OSError: Bad file descriptor at" in text
    assert "site signed.org: session expired; now in the sign-in queue" in text
    assert "site ok.org: model rated 1 borderline pages (slow)" in text
    assert "pages this run (yield" in text
    assert "site goal upkeep skipped: RuntimeError: goal store locked" in text
    assert "site STAR cards skipped: postmortems unreadable" in text
    assert "2 new recall cards" in text
    # the failed site is remembered as unreachable today
    with store.connect(paths, "bad.org", create=False) as con:
        assert store.get_meta(con, "unreachable") == DAY.isoformat()
    with store.connect(paths, "signed.org", create=False) as con:
        assert store.get_meta(con, "signin")["signed"] is True


def test_run_stops_with_too_little_time_left(
    tmp_path: Path, world: dict[str, Any]
) -> None:
    world["sites"] = [_site("a.org"), _site("b.org")]
    _, logs = _go(HubPaths(tmp_path), minutes=0.5)
    assert world["crawled"] == ["a.org"]
    assert any("under 60 s left" in m for m in logs)


def test_run_stops_at_max_sites(tmp_path: Path, world: dict[str, Any]) -> None:
    world["sites"] = [_site("a.org"), _site("b.org")]
    out, _ = _go(HubPaths(tmp_path), max_sites=1)
    assert list(out["sites"]) == ["a.org"]


def _slot_world(
    paths: HubPaths, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, float]]:
    """Two indexed sites first in the plan, four never indexed after them;
    the crawl records each site's minutes."""
    for h in ("old1.org", "old2.org"):
        with store.connect(paths, h):
            pass
    world["sites"] = [
        _site(h)
        for h in [
            "old1.org",
            "old2.org",
            "new1.org",
            "new2.org",
            "new3.org",
            "new4.org",
        ]
    ]
    seen: list[tuple[str, float]] = []

    def fake(p: HubPaths, s: dict[str, Any], **kw: Any) -> dict[str, Any]:
        seen.append((s["host"], kw["minutes"]))
        return {"read": 1}

    monkeypatch.setattr(crawl, "crawl", fake)
    return seen


def test_scheduled_run_gives_one_never_indexed_site_its_first_pass(
    tmp_path: Path, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    seen = _slot_world(paths, world, monkeypatch)
    _, logs = _go(paths, skip_done=True, max_sites=10, minutes=10)
    # the first never-indexed site leads with a bounded slot; the next two
    # wait (one first pass a run); indexed sites keep their order after it
    assert [h for h, _ in seen] == ["new1.org", "old1.org", "old2.org", "new4.org"]
    assert seen[0][1] == pytest.approx(run.NEW_SLOT_S / 60)
    assert seen[1][1] > run.NEW_SLOT_S / 60  # the rest of the run's time
    assert any("first pass for a site not indexed yet: new1.org" in m for m in logs)


def test_first_pass_slot_goes_to_the_next_site_when_the_first_is_skipped(
    tmp_path: Path, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    seen = _slot_world(paths, world, monkeypatch)
    monkeypatch.setattr(run, "_resting", lambda p, s, t: s["host"] == "new1.org")
    _go(paths, skip_done=True, max_sites=10, minutes=10)
    assert [h for h, _ in seen][:2] == ["new2.org", "old1.org"]
    assert seen[0][1] == pytest.approx(run.NEW_SLOT_S / 60)
    assert "new3.org" not in [h for h, _ in seen]  # the slot was used


def test_run_by_hand_keeps_the_plan_order_and_time(
    tmp_path: Path, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    seen = _slot_world(paths, world, monkeypatch)
    _go(paths, max_sites=10, minutes=10)  # not scheduled: no slot
    assert [h for h, _ in seen] == [
        "old1.org",
        "old2.org",
        "new1.org",
        "new2.org",
        "new3.org",
        "new4.org",
    ]
    assert seen[0][1] > run.NEW_SLOT_S / 60  # no slot cap by hand


def test_first_pass_slot_unchanged_without_a_new_site_or_when_one_leads(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "old.org"):
        pass
    old, new = _site("old.org"), _site("new.org")
    assert run._first_pass_slot(paths, [old], lambda m: None) == [old]
    assert run._first_pass_slot(paths, [new, old], lambda m: None) == [new, old]
    assert "slot" not in new
    got = run._first_pass_slot(paths, [old, new], lambda m: None)
    assert [s["host"] for s in got] == ["new.org", "old.org"] and new["slot"]


# ---------------------------------------------------------------- helpers


def test_unreachable_today_and_resting_survive_bad_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    s = _site("x.org")
    assert run._unreachable_today(paths, s, DAY) is False
    run._mark_unreachable(paths, s, DAY)
    assert run._unreachable_today(paths, s, DAY) is True

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("database is locked")

    monkeypatch.setattr(store, "connect", broken)
    assert run._unreachable_today(paths, s, DAY) is False
    assert run._resting(paths, s, DAY) is False


def test_site_error_without_traceback_and_broken_log(tmp_path: Path) -> None:
    def bad_log(msg: str) -> None:
        raise ValueError("log closed")

    msg = run._site_error(
        HubPaths(tmp_path), _site("x.org"), OSError("e"), DAY, bad_log
    )
    assert msg == "OSError: e at ?"


def test_new_bookmarks_first_fallback_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_newmarks

    chosen = [_site("a.org"), _site("b.org")]
    logs: list[str] = []

    def broken(*a: Any) -> Any:
        raise ValueError("bad bookmarks file")

    monkeypatch.setattr(siteindex_newmarks, "first", broken)
    assert run._new_bookmarks_first(HubPaths(tmp_path), chosen, DAY, logs.append) == (
        chosen
    )
    assert logs == ["site new bookmarks skipped: bad bookmarks file"]

    fresh = [_site("b.org", fresh=True), _site("a.org")]
    monkeypatch.setattr(siteindex_newmarks, "first", lambda p, c, t: fresh)
    assert run._new_bookmarks_first(HubPaths(tmp_path), chosen, DAY, logs.append) == (
        fresh
    )
    assert logs[-1] == "site index: new bookmarks first: b.org"


def test_plan_without_goals_and_when_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    chosen = [_site("a.org")]
    got, ctx = run._plan(paths, [], chosen, print)
    assert got is chosen and ctx == run_goal.Ctx()

    def broken(*a: Any) -> Any:
        raise KeyError("topics")

    monkeypatch.setattr(run_goal, "prepare", broken)
    logs: list[str] = []
    got, ctx = run._plan(paths, ["g"], chosen, logs.append)
    assert got is chosen and logs == ["site plan skipped: KeyError: 'topics'"]


def test_goals_logged_and_broken_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import siteindex_frontier as frontier

    paths = HubPaths(tmp_path)
    goal = types.SimpleNamespace(name="inference", topics=["kv cache", "batching"])
    monkeypatch.setattr(frontier, "for_run", lambda p, c, t: [goal])
    logs: list[str] = []
    goals, use_model = run._goals(paths, DAY, logs.append)
    assert goals == [goal] and logs == ["site goals: inference (2 topics)"]
    assert use_model == cfgmod.load(paths).site_goal_model

    def broken(p: HubPaths) -> Any:
        raise ValueError("bad config")

    monkeypatch.setattr(cfgmod, "load", broken)
    assert run._goals(paths, DAY, logs.append) == ([], False)
    assert logs[-1] == "site goals skipped: bad config"


def test_conditional_get_with_and_without_renderer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents.study import siteindex_http as http
    from workgraph.agents.study import siteindex_render as render

    site = _site("a.org")
    rendered: list[str] = []

    def g(url: str, private: Any = None) -> bytes:
        rendered.append(url)
        return b"<rendered>"

    renderer = types.SimpleNamespace(extra=["js.org"])
    monkeypatch.setattr(render, "known", lambda host, extra: host in extra)
    assert run._conditional(_site("js.org"), g, renderer) is None

    replies: list[Any] = []

    def get(url: str, etag: str, modified: str) -> Any:
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(http, "get", get)
    monkeypatch.setattr(http, "cert_error", lambda exc: "CERT" in str(exc))
    monkeypatch.setattr(render, "needs_render", lambda body: body == b"<app/>")

    cond = run._conditional(site, g, renderer)
    replies.append(OSError("CERT_VERIFY_FAILED"))
    assert cond("https://a.org/1", "", "").body == b"<rendered>"
    replies.append(OSError("timeout"))
    with pytest.raises(OSError, match="timeout"):
        cond("https://a.org/2", "", "")
    replies.append(http.Got(b"<app/>", "e", "m"))
    assert cond("https://a.org/3", "", "").body == b"<rendered>"
    replies.append(http.Got(None, "e", "m"))
    assert cond("https://a.org/4", "", "").body is None
    assert rendered == ["https://a.org/1", "https://a.org/3"]

    plain = run._conditional(site, g, None)
    replies.append(OSError("CERT_VERIFY_FAILED"))
    with pytest.raises(OSError):
        plain("https://a.org/5", "", "")


# -------------------------------------------------------------------- job


def test_job_steps_and_their_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import goal_fit
    from workgraph.agents.study import siteindex_doctor as doctor
    from workgraph.agents.study import siteindex_sources as sources

    paths = HubPaths(tmp_path)
    monkeypatch.setattr(run, "run", lambda p, **kw: {"sites": {}})
    monkeypatch.setattr(run, "review_step", lambda p, log: {"judged": 0})
    monkeypatch.setattr(run, "remind", lambda p, t, post, log, waiting: len(waiting))
    monkeypatch.setattr(goal_fit, "judge", lambda p, c, **kw: "JUDGE")

    def no_sources(p: HubPaths, judge: Any, today: dt.date, **kw: Any) -> Any:
        raise ValueError("no suggestions file")

    def no_doctor(p: HubPaths, cfg: Any, today: dt.date, log: Any) -> Any:
        raise OSError("report unwritable")

    monkeypatch.setattr(sources, "auto_decide", no_sources)
    monkeypatch.setattr(doctor, "run", no_doctor)

    def bad_signin(*a: Any) -> Any:
        raise OSError("browser gone")

    cfg = types.SimpleNamespace(
        site_pages_per_day=0,
        site_sources_auto=True,
        site_doctor=True,
        site_signin_advice=False,
    )
    logs: list[str] = []
    out = run.job(
        paths, True, log=logs.append, today=DAY, cfg=cfg, signin_step=bad_signin
    )
    assert out["sources"] == {"error": "no suggestions file"}
    assert out["doctor"] == {"error": "report unwritable"}
    assert "signin" not in out and out["remind"] == 0
    text = "\n".join(logs)
    assert "site sources skipped: ValueError: no suggestions file" in text
    assert "site doctor skipped: OSError: report unwritable" in text
    assert "site sign-in skipped: OSError: browser gone" in text

    monkeypatch.setattr(
        sources,
        "auto_decide",
        lambda p, judge, today, **kw: {"approved": 2, "rejected": 1},
    )
    assert run.sources_step(paths, cfg, DAY, logs.append) == {
        "approved": 2,
        "rejected": 1,
    }
    assert logs[-1] == "site sources: 2 approved, 1 rejected"
    monkeypatch.setattr(
        doctor, "run", lambda p, c, t, log: {"day": "d", "stuck": ["a", "b"]}
    )
    assert run.doctor_step(paths, cfg, DAY) == {"day": "d", "stuck": 2}

    out = run.job(
        paths,
        True,
        today=DAY,
        cfg=cfg,
        signin_step=lambda *a: {"waiting": ["w.org"]},
    )
    assert out["signin"] == {"waiting": ["w.org"]} and out["remind"] == 1


def test_review_step_logs_new_verdicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_review as review

    refreshed: list[bool] = []
    monkeypatch.setattr(siteindex_list, "refresh", lambda p: refreshed.append(True))
    monkeypatch.setattr(review, "judge", lambda p, limit: (5, ""))
    logs: list[str] = []
    assert run.review_step(HubPaths(tmp_path), logs.append) == {
        "judged": 5,
        "stopped": "",
    }
    assert logs == ["site review: a local model judged 5 websites"] and refreshed


def test_upkeep_and_cards_wait_when_the_run_is_out_of_time(
    tmp_path: Path, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-17 16:54: the crawl used the run's time, then goal upkeep and
    the STAR scan ran on with no time check and the job was killed at 900 s."""
    world["sites"] = [_site("a.org")]
    called: list[str] = []
    monkeypatch.setattr(run_goal, "finish", lambda *a: called.append("finish"))
    monkeypatch.setattr(practice, "cards", lambda p, day: called.append("c") or 0)
    left = run.UPKEEP_SECONDS + run.SIGNIN_SECONDS + run.STOP_MARGIN - 1
    monkeypatch.setattr(run, "_left", lambda: float(left))
    out, logs = _go(HubPaths(tmp_path))
    assert called == [] and out["upkeep"] == "next run" and out["cards"] == 0
    assert f"site upkeep and cards wait for the next run: {left}s left" in logs[-1]


def test_upkeep_runs_with_time_left_or_by_hand(
    tmp_path: Path, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    world["sites"] = [_site("a.org")]
    called: list[str] = []
    monkeypatch.setattr(run_goal, "finish", lambda *a: called.append("finish"))
    for left in (None, float(run.UPKEEP_SECONDS + run.SIGNIN_SECONDS + 60)):
        called.clear()
        monkeypatch.setattr(run, "_left", lambda v=left: v)
        out, _ = _go(HubPaths(tmp_path))
        assert called == ["finish"] and "upkeep" not in out and out["cards"] == 2
