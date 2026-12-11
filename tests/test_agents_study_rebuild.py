# SPDX-License-Identifier: Apache-2.0
"""``study rebuild`` (rebuild.py): every earlier pack written again from
scratch with today's pipeline; the office queue runs it on the next office
day and keeps it pending while days are left. No real model or browser."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import officequeue as oq
from workgraph.agents.localmodels import hours, wfh
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import curriculum, models, rebuild, runner, srs
from workgraph.agents.study.curriculum import Pick

TODAY = dt.date(2026, 12, 8)  # the office day the rebuild runs
ROLES = models.Roles("w", "r", "e")


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _old(paths: HubPaths, day: str, concept: str, **extra: Any) -> Path:
    d = runner.packs_dir(paths) / f"{day}-{runner.slug(concept)}"
    d.mkdir(parents=True)
    pack = {
        "concept": concept,
        "title": concept,
        "role": "backend-senior",
        "source": "curriculum",
        "questions": [{"q": "old?", "answer_md": "old"}],
        **extra,
    }
    (d / "pack.json").write_text(json.dumps(pack))
    (d / "card-09.png").write_bytes(b"stale")  # must not survive a rebuild
    return d


def _writer(paths: HubPaths, calls: list[tuple[str, Pick | None]]) -> rebuild.Write:
    """A fake ``write(day, pick)``: a new pack folder like runner.generate."""

    def write(day: dt.date, pick: Pick | None) -> runner.Generated:
        calls.append((day.isoformat(), pick))
        concept = pick.concept if pick else "Raft log replication"
        d = runner.packs_dir(paths) / f"{day.isoformat()}-{runner.slug(concept)}"
        d.mkdir(parents=True)
        (d / "pack.json").write_text(json.dumps({"concept": concept, "new": True}))
        return runner.Generated(d, True, concept)

    return write


def _roles() -> dict[str, curriculum.Role]:
    role = curriculum.Role("backend-senior", "Senior backend", "", ())
    return {"backend-senior": role}


# ------------------------------------------------------------------ choose
def test_same_concept_role_and_course_sources_are_kept() -> None:
    src = {"title": "Ch 3", "url": "https://x.example/3", "abstract": "a"}
    old = {"concept": "Raft", "role": "backend-senior", "source": "course",
           "sources": [src]}  # fmt: skip
    pick = rebuild.choose(old, _roles(), {}, print)
    assert pick is not None
    assert (pick.concept, pick.source, pick.sources) == ("Raft", "course", (src,))


@pytest.mark.parametrize(
    "concept",
    [
        "Go programming: Hello World, Packages, and Modules",
        "Machine learning: Generative AI Deep Dive",
    ],
)
def test_beginner_or_survey_concept_gets_a_new_pick(concept: str) -> None:
    logs: list[str] = []
    old = {"concept": concept, "role": "backend-senior"}
    assert rebuild.choose(old, _roles(), {}, logs.append) is None
    assert "new on-goal pick" in logs[0]


def test_repeated_concept_becomes_a_revisit_of_the_first_day() -> None:
    old = {"concept": "Incident command", "role": "backend-senior",
           "source": "revisit"}  # fmt: skip
    first = "2026-12-01-incident-command"
    pick = rebuild.choose(old, _roles(), {"incident command": first}, print)
    assert pick is not None and (pick.source, pick.of) == ("revisit", first)


def test_a_repeat_the_next_day_gets_a_new_pick_not_a_revisit() -> None:
    """12-01 and 12-02 had the same concept: a revisit one day later fails
    the gate's ``fresh`` check, so the normal picker chooses instead."""
    logs: list[str] = []
    old = {"concept": "Incident command", "role": "backend-senior",
           "source": "revisit"}  # fmt: skip
    first = "2026-12-01-incident-command"
    written = {"incident command": first}
    assert rebuild.choose(old, _roles(), written, logs.append,
                          dt.date(2026, 12, 2)) is None  # fmt: skip
    assert "a new pick" in logs[-1]
    later = rebuild.choose(old, _roles(), written, print, dt.date(2026, 12, 4))
    assert later is not None and (later.source, later.of) == ("revisit", first)


def test_a_revisit_without_its_first_day_is_written_in_full() -> None:
    old = {"concept": "Raft", "role": "backend-senior", "source": "revisit"}
    pick = rebuild.choose(old, _roles(), {}, print)
    assert pick is not None and pick.source == "curriculum" and not pick.of


def test_unknown_role_gets_a_new_pick() -> None:
    old = {"concept": "Raft", "role": "gone"}
    assert rebuild.choose(old, _roles(), {}, print) is None


# ------------------------------------------------------------------ run
def test_every_earlier_day_is_rebuilt_oldest_first_and_old_packs_kept(
    paths: HubPaths,
) -> None:
    a = _old(paths, "2026-12-01", "Incident command")
    _old(paths, "2026-12-02", "Incident command", source="revisit")
    _old(paths, "2026-12-04", "Incident command", source="revisit")
    _old(paths, TODAY.isoformat(), "Today's pack")  # written by the daily job
    data = rebuild.begin(paths, TODAY)
    assert data["days"] == ["2026-12-01", "2026-12-02", "2026-12-04"]
    calls: list[tuple[str, Pick | None]] = []
    res = rebuild.run(paths, cfgmod.StudyConfig(), data, _writer(paths, calls), print)
    assert res.rebuilt == ["2026-12-01", "2026-12-02", "2026-12-04"] and not res.left
    assert [c[0] for c in calls] == ["2026-12-01", "2026-12-02", "2026-12-04"]
    assert calls[1][1] is None  # the next day: a new pick, never the same concept
    third = calls[2][1]  # REVISIT_MIN_AGE days later: spaced recall of the first
    assert third is not None and (third.source, third.of) == ("revisit", a.name)
    new = json.loads((a / "pack.json").read_text())
    assert new["new"] and not (a / "card-09.png").exists()  # from scratch
    kept = rebuild.backup_dir(paths, data) / a.name
    assert json.loads((kept / "pack.json").read_text())["concept"] == "Incident command"
    assert rebuild.remaining(rebuild.load(paths)) == []


def test_finished_rebuild_is_not_started_again_unless_asked(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)
    rebuild.run(paths, cfgmod.StudyConfig(), data, _writer(paths, []), print)
    assert rebuild.begin(paths, TODAY)["run"] == data["run"]
    again = rebuild.begin(paths, TODAY, again=True, now=dt.datetime(2026, 12, 9, 9))
    assert again["run"] != data["run"] and again["days"] == ["2026-12-01"]


def test_failed_day_gets_its_old_pack_back_then_is_kept_after_two_tries(
    paths: HubPaths,
) -> None:
    old = _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)

    def boom(day: dt.date, pick: Pick | None) -> runner.Generated:
        raise RuntimeError("model said no")

    res = rebuild.run(paths, cfgmod.StudyConfig(), data, boom, print)
    assert res.left == ["2026-12-01"] and res.stopped == "2026-12-01 failed"
    assert json.loads((old / "pack.json").read_text())["concept"] == "Raft"
    assert (old / "card-09.png").exists()  # restored as it was
    res = rebuild.run(paths, cfgmod.StudyConfig(), rebuild.load(paths), boom, print)
    assert res.kept == ["2026-12-01"] and not res.left
    assert (old / "pack.json").is_file()


def test_stops_when_the_office_closes_and_continues_next_run(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    _old(paths, "2026-12-02", "Paxos")
    data = rebuild.begin(paths, TODAY)
    calls: list[tuple[str, Pick | None]] = []
    states = iter(["", "outside model hours (09:00-17:30)"])
    res = rebuild.run(paths, cfgmod.StudyConfig(), data, _writer(paths, calls), print,
                      open_reason=lambda: next(states))  # fmt: skip
    assert res.rebuilt == ["2026-12-01"] and res.left == ["2026-12-02"]
    assert res.stopped.startswith("outside model hours")
    res = rebuild.run(paths, cfgmod.StudyConfig(), rebuild.load(paths),
                      _writer(paths, calls), print)  # fmt: skip
    assert res.rebuilt == ["2026-12-02"] and not res.left


def test_time_budget_stops_before_a_new_day(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)
    res = rebuild.run(paths, cfgmod.StudyConfig(), data, _writer(paths, []), print,
                      deadline=10.0, clock=lambda: 11.0)  # fmt: skip
    assert res.left == ["2026-12-01"] and res.stopped == "time budget used"


def test_waits_while_todays_pack_holds_the_writer_lock(paths: HubPaths) -> None:
    old = _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)
    inner = _writer(paths, [])
    tries = iter([True, False])
    slept: list[float] = []

    def busy_once(day: dt.date, pick: Pick | None) -> runner.Generated:
        if next(tries):
            assert not old.exists()  # moved aside while writing
            raise runner.GenerationBusy("busy")
        return inner(day, pick)

    res = rebuild.run(paths, cfgmod.StudyConfig(), data, busy_once, print,
                      sleep=slept.append)  # fmt: skip
    assert slept == [rebuild.BUSY_WAIT_S] and res.rebuilt == ["2026-12-01"]


def test_on_battery_stops_with_the_old_pack_in_place(paths: HubPaths) -> None:
    old = _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)

    def paused(day: dt.date, pick: Pick | None) -> runner.Generated:
        raise runner.PausedOnBattery("Raft: paused on battery")

    res = rebuild.run(paths, cfgmod.StudyConfig(), data, paused, print)
    assert res.left == ["2026-12-01"] and "battery" in res.stopped
    assert (old / "pack.json").is_file()


def test_replaced_concept_moves_its_old_note_and_pdf_out_of_the_notes(
    paths: HubPaths, tmp_path: Path
) -> None:
    notes = tmp_path / "notes"
    go = "Go programming: Hello World, Packages, and Modules"
    old = _old(paths, "2026-11-26", go)
    out = notes / "daily-study"
    out.mkdir(parents=True)
    (out / f"{old.name}.md").write_text("# old")
    (out / f"{old.name}.pdf").write_bytes(b"%PDF")
    cfg = cfgmod.StudyConfig(notes_paths=[str(notes)], notes_commit=False)
    data = rebuild.begin(paths, TODAY)
    calls: list[tuple[str, Pick | None]] = []
    res = rebuild.run(paths, cfg, data, _writer(paths, calls), print)
    assert res.rebuilt == ["2026-11-26"] and calls[0][1] is None  # a new pick
    assert not (out / f"{old.name}.md").exists()
    assert (rebuild.backup_dir(paths, data) / "notes" / f"{old.name}.md").is_file()
    assert rebuild.load(paths)["done"]["2026-11-26"]["was"] == old.name


# ------------------------------------------------------------------ runner
def test_rebuild_through_generate_leaves_todays_partial_and_reviews_alone(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import generate as gen

    today = {"concept": "Today's KV cache", "role": "ai-engineer"}
    runner.save_partial(paths, TODAY, today)
    data = srs.load(paths)
    srs.add_pack(data, "2026-11-30-raft", 1, dt.date(2026, 11, 30))
    srs.save(paths, data)
    before = json.dumps(srs.load(paths)["items"], sort_keys=True)
    saved: list[dict[str, Any]] = []

    def fake_build(chat, w, r, pick, n, log, notes, saved_=None, save=None, **kw):  # type: ignore[no-untyped-def]
        save({"outline": {"questions": []}})  # would write a partial normally
        return {"title": pick.concept, "questions": [{"q": "Q", "answer_md": "A"}]}

    monkeypatch.setattr(gen, "build_pack", fake_build)
    monkeypatch.setattr(runner, "related_notes", lambda *a, **k: [])
    monkeypatch.setattr(runner, "reference_passages", lambda *a: [])
    monkeypatch.setattr(runner, "render_pack", lambda *a: [])
    monkeypatch.setattr(runner, "save_partial", lambda p, d, x: saved.append(x))
    role = curriculum.load_roles(paths)["backend-senior"]
    day = dt.date(2026, 12, 1)
    res = runner.generate(
        paths, cfgmod.StudyConfig(roles=["backend-senior"], ladder=False), ROLES,
        lambda *a: "", None, dt.datetime(2026, 12, 8, 10), print, force=True,
        day=day, rebuild=True, pick=Pick(role, "Raft", "curriculum"),
    )  # fmt: skip
    assert res.created and res.pack_dir.name == "2026-12-01-raft"
    assert saved == []  # no partial for the old day
    assert runner.load_partial(paths, TODAY) == {**today, "source": "curriculum"}
    pack = json.loads((res.pack_dir / "pack.json").read_text())
    assert pack["reviews"] == [] and pack["rebuilt_at"]
    items = srs.load(paths)["items"]
    assert (
        json.dumps(
            {k: v for k, v in items.items() if k.startswith("2026-11-30")},
            sort_keys=True,
        )
        == before
    )  # no older card marked seen on the old day
    assert any(k.startswith("2026-12-01-raft") for k in items)
    history = runner.load_state(paths)["history"]
    assert [h["day"] for h in history] == ["2026-12-01"]


# ------------------------------------------------------------------ office queue
@pytest.fixture
def office(paths: HubPaths) -> HubPaths:
    hours.save(paths, hours.Hours(start="09:00", end="17:30"))
    wfh.save(paths, wfh.Wfh(), today=TODAY)
    return paths


REBUILD = ["workgraph", "agents", "study", "rebuild"]
PDFS = ["workgraph", "agents", "study", "notes", "pdfs"]
GATE = ["workgraph", "agents", "study", "gate"]


def test_rebuild_may_wait_in_the_office_queue() -> None:
    assert oq.refused(REBUILD) == ""


def test_retry_later_keeps_rebuild_pending_and_the_rest_waits(office: HubPaths) -> None:
    oq.add(office, REBUILD, "rebuild every pack")
    oq.add(office, GATE, "gate the packs")
    oq.add(office, PDFS, "publish")
    ran: list[list[str]] = []

    def runner_(argv: list[str], timeout: int) -> tuple[int, str]:
        ran.append(argv)
        return (oq.RETRY_LATER, "left 3") if argv == REBUILD else (0, "")

    at = dt.datetime(2026, 12, 8, 10, 0)
    report = oq.run_due(office, at, runner_)
    # the gate needs the rebuilt packs: it waits; publishing PDFs does not
    assert ran == [REBUILD, PDFS]
    assert report["ran"][0] == {
        "id": oq.items(office)[0]["id"],
        "exit": 75,
        "status": "pending",
    }
    item = oq.items(office)[0]
    assert item["status"] == "pending" and item["tries"] == 0
    assert [i["argv"] for i in oq.items(office)] == [REBUILD, GATE]
    oq.run_due(office, at, lambda argv, t: ran.append(argv) or (0, ""))  # type: ignore[func-returns-value]
    assert ran[2:] == [REBUILD, GATE] and oq.items(office) == []


def test_a_killed_run_gets_its_old_pack_back_on_the_next_run(paths: HubPaths) -> None:
    old = _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)

    def killed(day: dt.date, pick: Pick | None) -> runner.Generated:
        raise SystemExit(75)  # SIGTERM in cli_rebuild, Ctrl-C, ...

    with pytest.raises(SystemExit):
        rebuild.run(paths, cfgmod.StudyConfig(), data, killed, print)
    assert (old / "card-09.png").exists()  # put back before the exit
    assert "2026-12-01" not in (rebuild.load(paths).get("done") or {})  # no try used

    # SIGKILL: nothing could run; the old pack sits in the backup only
    backup = rebuild.backup_dir(paths, data)
    backup.mkdir(parents=True, exist_ok=True)
    old.rename(backup / old.name)
    assert runner.pack_for(paths, dt.date(2026, 12, 1)) is None
    assert rebuild.recover(paths, rebuild.load(paths)) == ["2026-12-01"]
    assert (old / "card-09.png").exists()


def test_recover_leaves_rebuilt_days_and_their_backups_alone(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)
    rebuild.run(paths, cfgmod.StudyConfig(), data, _writer(paths, []), print)
    assert rebuild.recover(paths, rebuild.load(paths)) == []
    assert len(rebuild._day_dirs(paths, dt.date(2026, 12, 1))) == 1


def test_a_closed_output_pipe_does_not_end_the_run(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)

    def gone(msg: str) -> None:
        raise BrokenPipeError(32, "Broken pipe")

    res = rebuild.run(paths, cfgmod.StudyConfig(), data, _writer(paths, []), gone)
    assert res.rebuilt == ["2026-12-01"] and not res.left


def test_no_day_starts_that_cannot_finish_in_time(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)
    calls: list[tuple[str, Pick | None]] = []
    t = [0.0]
    res = rebuild.run(
        paths,
        cfgmod.StudyConfig(),
        data,
        _writer(paths, calls),
        print,
        clock=lambda: t[0],
        finish_by=rebuild.DAY_GUESS_S - 60,  # a minute short of one day
    )
    assert calls == [] and res.left == ["2026-12-01"]
    assert res.stopped.startswith("no time for one more day")


def test_a_timed_day_sets_the_estimate_for_the_next(paths: HubPaths) -> None:
    _old(paths, "2026-12-01", "Raft")
    _old(paths, "2026-12-02", "Paxos")
    data = rebuild.begin(paths, TODAY)
    t = [0.0]
    write = _writer(paths, [])

    def slow(day: dt.date, pick: Pick | None) -> runner.Generated:
        t[0] += 40 * 60  # this machine: 40 min a day
        return write(day, pick)

    res = rebuild.run(
        paths,
        cfgmod.StudyConfig(),
        data,
        slow,
        print,
        clock=lambda: t[0],
        finish_by=120 * 60,  # day 1: 110 min guess fits; day 2: 40 + 50 = 90 fits
    )
    assert res.rebuilt == ["2026-12-01", "2026-12-02"]
    assert rebuild.load(paths)["done"]["2026-12-01"]["seconds"] == 40 * 60
    assert rebuild.day_estimate(rebuild.load(paths)) == 40 * 60 * rebuild.DAY_MARGIN


def test_hours_closing_mid_day_uses_no_try_and_keeps_the_old_pack(
    paths: HubPaths,
) -> None:
    from workgraph.agents.localmodels.backend import OutsideModelHours

    old = _old(paths, "2026-12-01", "Raft")
    data = rebuild.begin(paths, TODAY)

    def closed(day: dt.date, pick: Pick | None) -> runner.Generated:
        try:
            raise OutsideModelHours("outside model hours (09:00-17:30)")
        except OutsideModelHours as exc:
            raise RuntimeError("writer call failed") from exc  # wrapped

    res = rebuild.run(paths, cfgmod.StudyConfig(), data, closed, print)
    assert res.stopped.startswith("model hours closed") and res.left == ["2026-12-01"]
    assert "2026-12-01" not in (rebuild.load(paths).get("done") or {})
    assert (old / "card-09.png").exists()
