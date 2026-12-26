# SPDX-License-Identifier: Apache-2.0
"""Daily site doctor: status report, failures that do not heal, junk and
off-goal indexed pages out of search, undo (ADR-0077 §39)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_run as srun
from workgraph.agents.study import siteindex_store as store

H = "blog.example.com"
B = f"https://{H}"
DAY = dt.date(2026, 12, 14)


def _page(con: Any, path: str, title: str, text: str, **kw: Any) -> str:
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": title, "text": text, "status": "ok",
         "fetched": "2026-12-01", "kind": "post"} | kw,
    )  # fmt: skip
    return url


def _fake_embed(texts: list[str]) -> list[list[float]]:
    """Two meanings: clocks/consensus (the goal) and anything else."""
    return [
        (
            [1.0, 0.0]
            if any(w in t.lower() for w in ("consensu", "lamport"))
            else [0.0, 1.0]
        )
        for t in texts
    ]


def _count(con: Any, sql: str, *a: Any) -> int:
    return int(con.execute(sql, a).fetchone()[0])


# ------------------------------------------------------------------ shapes
def test_shape_rules_hit_junk_and_spare_articles() -> None:
    junk = [
        "https://engineering.fb.com/2018/12/21/security/dns-over-tls/attachment/dot6/",
        "https://igotanoffer.com/en/coach/nupur-2",
        "https://pytorch.org/event/open-source-ai-reception-2025/",
        "https://www.codinginterview.com/privacy-policy/",
        "https://www.codinginterview.com/suggest-a-company/",
        "https://newsletter.example.com/sitemap",
        "https://pytorch.org/community-hub/",
    ]
    for u in junk:
        assert doctor.shape_why(u), u
    keep = [
        "https://martinfowler.com/articles/patterns-of-distributed-systems/hybrid-clock.html",
        "https://example.com/blog/event-driven-architecture",
        "https://example.com/blog/events-in-kafka-explained",
        "https://example.com/blog/coaching-engineers",
        "https://example.com/events",  # a listing of events: kept (may lead)
        "https://engineering.fb.com/2020/10/21/networking/quic-at-scale/",
    ]
    for u in keep:
        assert not doctor.shape_why(u), u


def test_tidy_shape_drops_junk_but_never_a_bookmark(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        a = _page(con, "/2018/x/attachment/dot6/", "DoT6", "image")
        b = _page(con, "/coach/robert", "Robert - Coach", "bio", bookmarked=1)
        c = _page(con, "/blog/raft", "Raft", "consensus " * 50)
        store.enqueue(con, f"{B}/event/meetup-2026", 1, 1.0, "")
        got = doctor.tidy_shape(con, H, "2026-12-14")
        assert [r["url"] for r in got] == [a]
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
        assert st[a] == "offscope" and st[b] == "ok" and st[c] == "ok"
        assert _count(con, "SELECT COUNT(*) FROM fts WHERE url=?", a) == 0
        assert _count(con, "SELECT COUNT(*) FROM queue") == 0
        # a kept page (undo) is never taken again
        d = _page(con, "/legal", "Legal", "terms")
        assert doctor.tidy_shape(con, H, "2026-12-14", frozenset({d})) == []


# ----------------------------------------------------------------- meaning
def _meaning_site(paths: HubPaths) -> dict[str, str]:
    with store.connect(paths, H) as con:
        u = {
            # words miss the goal ("consensus"), the meaning hits it
            "clock": _page(con, "/hybrid-clock", "Hybrid Clock",
                           "lamport timestamps and physical time " * 20),
            "off": _page(con, "/my-wife", "My wife is super", "family " * 50),
            "mark": _page(con, "/fish", "Fish shell", "shell " * 50, bookmarked=1),
            "hub": _page(con, "/archive", "All posts", "post " * 50),
            "goal": _page(con, "/raft", "Raft consensus", "consensus raft " * 40),
        }  # fmt: skip
        # a listing that still leads to goal pages; a goal page
        con.execute("UPDATE pages SET hub=0.6 WHERE url=?", (u["hub"],))
        con.execute("UPDATE pages SET content=0.9 WHERE url=?", (u["goal"],))
    return u


def test_tidy_meaning_measures_low_pages_and_never_removes(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_semantic as semantic

    paths = HubPaths(home=tmp_path)
    u = _meaning_site(paths)
    g = gm.from_text("sd", "consensus")
    sem = semantic.Semantic("fake", cal=(0.2, 0.9))
    sem.ensure_topics([g], _fake_embed)
    with store.connect(paths, H) as con:
        got = doctor.tidy_meaning(con, [g], sem, _fake_embed, 100)
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
        vecs = {r[0] for r in con.execute("SELECT url FROM page_vec")}
        clock = con.execute(
            "SELECT MAX(content), why FROM page_goal WHERE url=?", (u["clock"],)
        ).fetchone()
        assert doctor.tidy_meaning(con, [g], sem, _fake_embed, 100)["embedded"] == 0
        assert doctor.tidy_meaning(con, [g], sem, _fake_embed, 0)["embedded"] == 0
    # only low pages that are not bookmarks get a meaning
    assert got["embedded"] == 2 and vecs == {u["clock"], u["off"]}
    assert set(st.values()) == {"ok"}  # nothing removed, ever
    # the goal page the words missed is lifted by its meaning
    assert clock[0] > 0.2 and "meaning" in clock[1]


# ------------------------------------------------------------------- stuck
def test_stuck_needs_three_days_of_failures_that_never_drop() -> None:
    today = {
        "a": {"failed": 5, "healed": 0},
        "b": {"failed": 5, "healed": 2},  # healing
        "c": {"failed": 3, "healed": 0},  # went down
        "d": {"failed": 4, "healed": 0},  # 0 two days ago
    }
    past = [{"a": {"failed": 5}, "c": {"failed": 6}, "d": {"failed": 0}},
            {"a": {"failed": 5}, "c": {"failed": 4}, "d": {"failed": 4}}]  # fmt: skip
    assert doctor.stuck(today, past) == ["a"]
    assert doctor.stuck(today, past[:1]) == []  # not enough history yet


def test_push_stuck_queues_failed_pages_once_a_week(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        store.mark(con, f"{B}/a", "short", "2026-12-10")
    state: dict[str, Any] = {}
    assert doctor.push_stuck(paths, [H], state, DAY) == {H: 1}
    with store.connect(paths, H) as con:
        store.done(con, f"{B}/a")
    assert doctor.push_stuck(paths, [H], state, DAY + dt.timedelta(days=3)) == {}
    assert doctor.push_stuck(paths, [H], state, DAY + dt.timedelta(days=7)) == {H: 1}


# --------------------------------------------------------------------- run
def _cfg(**kw: Any) -> Any:
    return SimpleNamespace(site_goal_semantic=True, models={}, **kw)


def test_run_once_a_day_report_and_meaning_each_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    u = _meaning_site(paths)
    with store.connect(paths, H) as con:
        junk = _page(con, "/x/attachment/img1/", "img1", "image")
        store.mark(con, f"{B}/gone-short", "short", "2026-12-01")
    g = gm.from_text("sd", "consensus")
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [g])
    logs: list[str] = []
    no_model = lambda paths, m: (None, "", "outside the model hours")  # noqa: E731
    state = doctor.run(paths, _cfg(), DAY, logs.append, embedder=no_model)
    assert state["day"] == DAY.isoformat() and state["shape"] == {H: 1}
    report = (doctor.folder(paths) / "latest.md").read_text()
    assert "failed pages: 1" in report and "junk pages out of search today: 1" in report
    assert (doctor.folder(paths) / "days" / f"{DAY}.json").is_file()
    removed = (doctor.folder(paths) / "removed.jsonl").read_text().splitlines()
    assert [json.loads(x)["url"] for x in removed] == [junk]
    # later the same day, the model hours open: only the meaning part runs
    model = lambda paths, m: (_fake_embed, "fake", "")  # noqa: E731
    state = doctor.run(paths, _cfg(), DAY, logs.append, embedder=model)
    assert state["shape"] == {H: 1}  # the daily part did not run again
    assert state["meaning"] == {"embedded": 2, "lifted": 0}
    with store.connect(paths, H) as con:
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
    assert st[u["off"]] == "ok" and st[u["clock"]] == "ok"  # never removed
    report = (doctor.folder(paths) / "latest.md").read_text()
    assert "low pages scored by meaning today: 2" in report
    assert "(+" not in report  # no change column without a day before
    # outside the model hours nothing is measured
    state = doctor.run(paths, _cfg(), DAY, logs.append, embedder=no_model)
    assert state["meaning"] == {"embedded": 2, "lifted": 0}


def test_job_runs_the_doctor_unless_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(srun, "run", lambda paths, **kw: {})
    monkeypatch.setattr(srun, "review_step", lambda paths, log: {})
    monkeypatch.setattr(srun, "remind", lambda *a, **k: 0)
    monkeypatch.setattr(
        doctor, "run", lambda paths, cfg, today, log: calls.append("d") or {"day": "x"}
    )
    cfg = SimpleNamespace(
        site_pages_per_day=0, site_doctor=True, site_signin_advice=False
    )
    out = srun.job(paths, True, cfg=cfg, today=DAY, signin_step=lambda *a: {})
    assert out["doctor"] == {"day": "x", "stuck": 0} and calls == ["d"]
    cfg.site_doctor = False
    out = srun.job(paths, True, cfg=cfg, today=DAY, signin_step=lambda *a: {})
    assert "doctor" not in out and calls == ["d"]

    def boom(*a: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(doctor, "run", boom)
    cfg.site_doctor = True
    out = srun.job(paths, True, cfg=cfg, today=DAY, signin_step=lambda *a: {})
    assert "disk full" in out["doctor"]["error"]  # never fails the job


def test_config_default_on_and_saved(tmp_path: Path) -> None:
    from workgraph.agents.study import config as cfgmod

    assert cfgmod.StudyConfig().site_doctor is True
    cfg = cfgmod.StudyConfig()
    cfg.site_doctor = False
    assert cfg.to_json()["site_doctor"] is False


# -------------------------------------------------------------------- undo
def test_undo_restores_from_stored_text_and_keeps_for_good(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        a = _page(con, "/x/attachment/diagram/", "Raft diagram", "consensus diagram")
    state = doctor.run(paths, _cfg(), DAY, embedder=lambda p, m: (None, "", ""))
    assert state["shape"] == {H: 1}
    assert doctor.undo(paths, "2026-01-01") == 0  # another day: nothing
    assert doctor.undo(paths, DAY.isoformat()) == 1
    with store.connect(paths, H) as con:
        assert store.page(con, a)["status"] == "ok"
        assert _count(con, "SELECT COUNT(*) FROM fts WHERE fts MATCH 'consensus'") == 1
    assert a in doctor.kept(paths)
    doctor.run(paths, _cfg(), DAY, force=True, embedder=lambda p, m: (None, "", ""))
    with store.connect(paths, H) as con:
        assert store.page(con, a)["status"] == "ok"  # not taken again


def test_a_second_run_the_same_day_keeps_the_days_counts(tmp_path: Path) -> None:
    # ``site doctor`` forced after the job's run read "junk pages out of
    # search today: 0" although 211 were removed that morning (2026-12-13)
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        _page(con, "/x/attachment/diagram/", "Raft diagram", "consensus diagram")
    none = lambda p, m: (None, "", "")  # noqa: E731
    assert doctor.run(paths, _cfg(), DAY, embedder=none)["shape"] == {H: 1}
    again = doctor.run(paths, _cfg(), DAY, force=True, embedder=none)
    assert again["shape"] == {H: 1}  # nothing new removed, the day's 1 stays
    assert "junk pages out of search today: 1" in (
        doctor.folder(paths) / "latest.md"
    ).read_text(encoding="utf-8")
    nxt = doctor.run(paths, _cfg(), DAY + dt.timedelta(days=1), embedder=none)
    assert nxt["shape"] == {}  # a new day starts from zero


def test_site_doctor_command_stops_at_the_scheduled_steps_time_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`study site doctor` run by the scheduler gets the step's deadline (it
    stops and resumes next run instead of being killed at the limit); typed
    by hand it has none, as before."""
    import time

    from workgraph.agents.schedule import deadline as dl
    from workgraph.agents.study import cli_site_doctor

    got: list[Any] = []
    monkeypatch.setattr(
        doctor, "run", lambda *a, **k: got.append(k.get("deadline")) or {}
    )
    args = SimpleNamespace(undo="", host="", show=False)
    paths = HubPaths(tmp_path)
    monkeypatch.delenv(dl.DEADLINE_ENV, raising=False)
    cli_site_doctor.run(args, paths, SimpleNamespace())
    assert got == [None]  # by hand: no limit
    monkeypatch.setenv(dl.DEADLINE_ENV, f"{time.time() + 900:.0f}")
    cli_site_doctor.run(args, paths, SimpleNamespace())
    left = got[1] - time.monotonic()
    assert 900 - srun.STOP_MARGIN - 5 < left <= 900 - srun.STOP_MARGIN + 1


def test_a_doctor_run_while_another_holds_the_lock_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G6 (2026-12-26): a scheduled doctor that started at 09:55 on the old
    release rewrote latest.md and state.json at 10:05, after a hand run had
    finished (day back to 2026-12-25). One doctor at a time: a run that
    finds the lock held logs one line, writes nothing and returns the saved
    state."""
    from workgraph.state import locked

    paths = HubPaths(home=tmp_path)
    _meaning_site(paths)
    g = gm.from_text("sd", "consensus")
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [g])
    no_model = lambda paths, m: (None, "", "outside the model hours")  # noqa: E731
    folder = doctor.folder(paths)
    folder.mkdir(parents=True)
    saved = {"day": "2026-12-25", "stuck": []}
    (folder / "state.json").write_text(json.dumps(saved))
    (folder / "latest.md").write_text("# the hand run's report\n")
    logs: list[str] = []
    with locked(folder / "run", timeout=0):
        state = doctor.run(
            paths, _cfg(), DAY, logs.append, embedder=no_model, force=True
        )
    assert json.loads((folder / "state.json").read_text()) == saved
    assert (folder / "latest.md").read_text() == "# the hand run's report\n"
    assert not (folder / "days").exists() and state == saved
    assert sum("another site doctor run" in m for m in logs) == 1
    # free again: the next run does its work
    state = doctor.run(paths, _cfg(), DAY, logs.append, embedder=no_model)
    assert state["day"] == DAY.isoformat()
    assert (folder / "latest.md").read_text() != "# the hand run's report\n"
