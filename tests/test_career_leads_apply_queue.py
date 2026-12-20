# SPDX-License-Identifier: Apache-2.0
"""ADR-0106: the prepared apply queue.

Each piece of preparation, no model call outside the model hours (fake
clock), no repeat model work for a drafted lead, no model work for a lead
first found on an earlier day, queue order = board order, queue off = the
board's HTML exactly as before (snapshot written by the code before the
queue), the buttons write the pipeline as before, and the number check
flags an invented number.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from career_queue_seed import NOW, TODAY, render_page, seed
from workgraph.agents import HubPaths
from workgraph.agents.career import pipeline
from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import board, formfill, serve
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import queue as queuemod
from workgraph.agents.hub import model_hours as hours

SNAPSHOT = Path(__file__).parent / "snapshots" / "career_board_queue_off.html"
WHY = "Why do you want to work here?"
GH = {
    "questions": [
        {"label": "First Name", "required": True,
         "fields": [{"name": "first_name", "type": "input_text"}]},
        {"label": "Email", "required": True,
         "fields": [{"name": "email", "type": "input_text"}]},
        {"label": "Resume/CV", "required": True,
         "fields": [{"name": "resume", "type": "input_file"}]},
        {"label": WHY, "required": True,
         "fields": [{"name": "q1", "type": "textarea"}]},
    ]
}  # fmt: skip


def fake_fetch(url: str) -> str:
    """Only the Greenhouse form of lead "a" answers; every other request
    fails, so nothing reaches the network."""
    if "boards-api.greenhouse.io/v1/boards/coa/jobs/11" in url:
        return json.dumps(GH)
    raise OSError(f"offline test: {url}")


def no_redirect(url: str) -> str:
    return url


class Chat:
    """A local model stand-in: counts calls, answers with ``reply``."""

    def __init__(self, reply: str = "I cut payment latency by 40% with Kafka.") -> None:
        self.calls = 0
        self.reply = reply

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.calls += 1
        return self.reply


@pytest.fixture
def hub(tmp_path: Path) -> tuple[HubPaths, lcfg.LeadsConfig]:
    paths, cfg = seed(
        tmp_path, queue_size=10, tailor=True, tailor_dir=str(tmp_path / "cv")
    )
    profmod.save(paths, {"name": "Asha Rao", "email": "asha@example.com"})
    return paths, cfg


def prep(
    paths: HubPaths, cfg: lcfg.LeadsConfig, chat: Chat | None = None, **kw: Any
) -> queuemod.Result:
    getter = (lambda: (chat, "fake-model")) if chat else None
    kw.setdefault("now", NOW)
    return queuemod.prepare(
        paths, cfg, fetch=fake_fetch, resolve=no_redirect, get_model=getter, **kw
    )


def board_order(paths: HubPaths, cfg: lcfg.LeadsConfig) -> list[str]:
    b = board.build(paths, cfg, NOW)
    return [c.lead.id for c in (*b.just_posted, *b.new, *b.earlier, *b.board_only)]


# ------------------------------------------------------------- setting / off


def test_queue_size_is_off_by_default_and_round_trips(tmp_path: Path) -> None:
    assert lcfg.LeadsConfig().queue_size == 0
    paths = HubPaths(tmp_path / "h")
    paths.agents_dir.mkdir(parents=True)
    lcfg.save(paths, lcfg.LeadsConfig(queue_size=7))
    assert lcfg.load(paths).queue_size == 7
    for bad in (-1, lcfg.QUEUE_MAX + 1):
        with pytest.raises(ValueError, match="queue_size"):
            lcfg.LeadsConfig(queue_size=bad).validate()


def test_queue_off_renders_exactly_the_board_of_before(tmp_path: Path) -> None:
    """Snapshot written by the board code before the queue existed."""
    assert render_page(tmp_path) == SNAPSHOT.read_text(encoding="utf-8")


def test_queue_off_prepares_nothing_and_shows_no_section(tmp_path: Path) -> None:
    paths, cfg = seed(tmp_path)
    res = queuemod.prepare(paths, cfg, fetch=fake_fetch, resolve=no_redirect)
    assert res.prepared == [] and not queuemod.path(paths).exists()
    page = board.render(board.build(paths, cfg, NOW), cfg, "tok")
    assert "Today's" not in page and "qcard" not in page


# ------------------------------------------------------------------ pieces


def test_each_piece_is_prepared(hub: tuple[HubPaths, lcfg.LeadsConfig]) -> None:
    paths, cfg = hub
    res = prep(paths, cfg)  # model hours closed: cheap pieces only
    assert res.model_calls == 0 and "closed" in res.no_model
    state = queuemod.load(paths)
    a = state["a"]
    # 1. the employer form was looked up (a: known; d: looked up now)
    assert a["link"]["kind"] == "greenhouse" and a["link"]["direct"]
    assert state["d"]["link"]["kind"] == "board" and state["d"]["board_only"]
    # 2. the tailored résumé PDF exists
    assert a["resume"]["tailored"] and a["resume"]["file"].endswith(".pdf")
    assert Path(a["resume"]["file"]).read_bytes().startswith(b"%PDF")
    # 3. the form's fields are known (exact Greenhouse form) ...
    assert a["exact"] and [f["label"] for f in a["fields"]] == [
        "First Name", "Email", "Resume/CV", WHY,
    ]  # fmt: skip
    # ... and the rule answers come from the profile
    got = {f["label"]: f["answer"] for f in a["fields"]}
    assert got["First Name"] == "Asha" and got["Email"] == "asha@example.com"
    pdf = Path(a["resume"]["file"])
    assert got["Resume/CV"] == f"Upload {pdf.name}"  # the tailored file
    # 4. the free-text question is known and waits for a draft
    assert a["needed"] == [WHY]
    assert queuemod.status(paths, a) == queuemod.BY_HAND  # first found 11-24
    assert queuemod.status(paths, state["f"]) == queuemod.WAITING  # today's


def test_tailoring_off_gives_the_suggested_resume(tmp_path: Path) -> None:
    paths, cfg = seed(tmp_path, queue_size=3)
    prep(paths, cfg)
    entry = queuemod.load(paths)["a"]
    assert not entry["resume"]["tailored"]
    assert entry["resume"]["file"] == str(tmp_path / "general.md")


def test_a_tailored_pdf_already_written_is_used_as_it_is(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    prep(paths, cfg)
    pdf = Path(queuemod.load(paths)["a"]["resume"]["file"])
    before = pdf.stat().st_mtime_ns
    prep(paths, cfg)
    assert pdf.stat().st_mtime_ns == before  # not written again


# ------------------------------------------------------------- model hours


def closed_hours(paths: HubPaths) -> None:
    """Model hours only Monday 09:00-09:01: closed at any Sunday hour, in
    any laptop time zone."""
    hours.save(paths, hours.Hours("09:00", "09:01", ("mon",), "all"))


SUNDAY = dt.datetime(2026, 11, 29, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_no_model_call_outside_model_hours(
    hub: tuple[HubPaths, lcfg.LeadsConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.career import cli_leads

    paths, cfg = hub
    closed_hours(paths)
    asked: list[int] = []
    chat = Chat()

    def try_models(*_a: Any) -> tuple[Any, str, list[Any]]:
        asked.append(1)
        return chat, "fake-model", []

    monkeypatch.setattr(career_cli, "try_models", try_models)
    monkeypatch.setattr(cli_leads.fetch, "cached", lambda *_a, **_k: fake_fetch)
    monkeypatch.setattr(queuemod.applylink, "final_url", no_redirect)
    # NOW (Tue 24 Nov 20:00 UTC) is no Monday in any time zone: closed
    res = cli_leads.prepare_queue(paths, cfg, models=True, now=NOW)
    assert asked == [] and chat.calls == 0
    assert res.prepared and res.no_model == "model hours closed"
    # control: the same call with the hours open does ask the model
    hours.save(paths, hours.Hours())  # any time
    res = cli_leads.prepare_queue(paths, cfg, models=True, now=NOW)
    assert asked == [1] and chat.calls > 0 and res.drafted == chat.calls


def test_model_work_only_for_leads_found_the_day_they_queued(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    chat = Chat()
    prep(paths, cfg, chat, models_open=True)
    state = queuemod.load(paths)
    today = [k for k, v in state.items() if v["day"] == TODAY]
    assert sorted(today) == ["f", "g"]
    assert all(state[k]["model_ok"] for k in today)
    assert not any(v["model_ok"] for k, v in state.items() if k not in today)
    drafted = {k for k in state if formfill.saved_drafts(paths, k)}
    assert drafted == {"f", "g"}  # never a, e, old (first found earlier)
    assert queuemod.status(paths, state["f"]) == queuemod.READY
    assert queuemod.status(paths, state["a"]) == queuemod.BY_HAND


def test_a_queued_lead_is_finished_on_a_later_day(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    """The one exception: a lead that entered the queue on its first day
    (hours closed then) gets its drafts on the next open day."""
    paths, cfg = hub
    prep(paths, cfg)  # 25 Nov, closed: f queued, no drafts
    assert queuemod.load(paths)["f"]["model_ok"]
    chat = Chat()
    later = NOW + dt.timedelta(days=1)  # f was first found the day before
    prep(paths, cfg, chat, models_open=True, now=later)
    assert formfill.saved_drafts(paths, "f") and chat.calls > 0


def test_no_repeat_model_work_for_a_drafted_lead(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    first = Chat()
    prep(paths, cfg, first, models_open=True)
    assert first.calls > 0
    again = Chat()
    res = prep(paths, cfg, again, models_open=True)
    assert again.calls == 0 and res.model_calls == 0 and res.drafted == 0
    # a draft made with the board's button is never redone either
    formfill.save_draft(paths, "f", "Hourly rate (USD)", "x", "mine")
    assert prep(paths, cfg, Chat(), models_open=True).model_calls == 0


def test_a_failing_model_is_tried_at_most_max_tries(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    empty = Chat(reply="")
    for _ in range(queuemod.MAX_TRIES + 2):
        prep(paths, cfg, empty, models_open=True)
    labels = len(queuemod.load(paths)["f"]["needed"]) + len(
        queuemod.load(paths)["g"]["needed"]
    )
    assert empty.calls == labels * queuemod.MAX_TRIES


def test_drafting_stops_when_the_step_time_is_nearly_up(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    chat = Chat()
    res = prep(paths, cfg, chat, models_open=True, seconds_left=lambda: 30.0)
    assert chat.calls == 0 and "time" in res.no_model


# ------------------------------------------------------------------- order


def test_queue_order_equals_board_order(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    res = prep(paths, cfg)
    order = board_order(paths, cfg)  # after the lookups the board shows
    b = board.build(paths, cfg, NOW)
    shown = [it.card.lead.id for it in b.queue]
    direct = [x for x in order if not queuemod.load(paths)[x]["board_only"]]
    only = [x for x in order if queuemod.load(paths)[x]["board_only"]]
    assert shown == direct + only == ["f", "a", "e", "old", "g", "b", "d"]
    # "d" was looked up in this run: it moved behind "b", to "Board page only"
    assert sorted(res.prepared) == sorted(shown)


def test_queue_order_follows_the_sort_setting(tmp_path: Path) -> None:
    """With sort = pay the board's run lists are in pay order; the queue
    takes the board's order, it never ranks on its own."""
    paths, cfg = seed(tmp_path, queue_size=10, sort="pay")
    prep(paths, cfg)
    b = board.build(paths, cfg, NOW)
    board_ids = [c.lead.id for c in (*b.just_posted, *b.new, *b.earlier)]
    shown = [it.card.lead.id for it in b.queue if not it.entry["board_only"]]
    assert shown == [x for x in board_ids if x in shown]


def test_queue_size_caps_the_queue(tmp_path: Path) -> None:
    paths, cfg = seed(tmp_path, queue_size=2)
    assert prep(paths, cfg).prepared == ["f", "a"]
    assert [i.card.lead.id for i in board.build(paths, cfg, NOW).queue] == ["f", "a"]


# ------------------------------------------------------------------- board


def test_board_opens_with_todays_n_and_keeps_every_card(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    prep(paths, cfg)
    off = board.build(paths, lcfg.LeadsConfig(**{**cfg.__dict__, "queue_size": 0}), NOW)
    b = board.build(paths, cfg, NOW)
    page = board.render(b, cfg, "tok")
    assert page.index("<h2>Today's 7") < page.index("Just posted")
    assert "apply queue: 0 ready, 2 waiting for model hours, 5 found on an " in page
    assert "next drafting run: not scheduled" in page
    # one card at a time: the first shown, the others hidden until Next
    cards = re.findall(r'<div class="card qcard" data-id="(\w+)"( hidden)?>', page)
    assert [c[0] for c in cards] == ["f", "a", "e", "old", "g", "b", "d"]
    assert cards[0][1] == "" and all(c[1] for c in cards[1:])
    assert "data-qnext" in page and "Job-board link only" in page
    # nothing dropped: the full board below is the same as with the queue off
    for name in ("just_posted", "new", "earlier", "board_only", "skipped"):
        got = [c.lead.id for c in getattr(b, name)]
        assert got == [c.lead.id for c in getattr(off, name)], name


def test_a_queue_card_has_everything_to_apply(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    prep(paths, cfg, Chat(), models_open=True)
    page = board.render(board.build(paths, cfg, NOW), cfg, "tok")
    card = page.split('data-id="a"', 1)[1].split('<div class="card', 1)[0]
    assert "$60-80/h" in card  # pay and the other facts
    assert "Apply on Greenhouse" in card and 'data-open="1"' in card
    assert ".pdf</code>" in card and "Copy path" in card  # the résumé file
    assert "asha@example.com" in card and 'data-copy="1">Copy' in card
    assert "write it yourself" in card  # a, first found earlier: no draft
    assert "(button)" not in card  # the queue card has no draft button
    f = page.split('data-id="f"', 1)[1].split('<div class="card', 1)[0]
    assert "Ready: everything below is filled in." in f
    assert "I cut payment latency by 40% with Kafka." in f  # the draft


def test_queue_buttons_write_the_pipeline_as_before(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    prep(paths, cfg)
    page = board.render(board.build(paths, cfg, NOW), cfg, "tok")
    card = page.split('data-id="f"', 1)[1].split('<div class="card', 1)[0]
    assert 'data-act="applied"' in card and 'data-act="skip"' in card
    serve.act(paths, "applied", {"id": "f", "resume": "general"})
    job = pipeline.load(paths)["jobs"][0]
    assert job["stage"] == "applied" and job["resume"] == "general"
    serve.act(paths, "skip", {"id": "a"})
    b = board.build(paths, cfg, NOW)
    assert [it.card.lead.id for it in b.queue][:2] == ["e", "old"]
    assert [c.lead.id for c in b.applied] == ["f"]
    assert "a" in [c.lead.id for c in b.skipped]


def test_board_stamp_changes_when_a_lead_is_prepared(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    before = board.build(paths, cfg, NOW).stamp()
    prep(paths, cfg)
    assert board.build(paths, cfg, NOW).stamp() != before


# ------------------------------------------------------------ number check


def test_the_number_check_rejects_an_invented_number(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    prep(
        paths, cfg, Chat("I cut latency by 40% and led 12 engineers."), models_open=True
    )
    entry = queuemod.load(paths)["f"]
    done, flagged = queuemod.drafts_state(paths, "f", entry["needed"])
    assert flagged == done and done  # 12 is in neither the résumé nor the post
    note = formfill.saved_drafts(paths, "f")[flagged[0]]["note"]
    assert note == "check: 12 is not in your résumé or the post"
    page = board.render(board.build(paths, cfg, NOW), cfg, "tok")
    f = page.split('data-id="f"', 1)[1].split('<div class="card', 1)[0]
    assert '<div class="n warn">check: 12 is not in your résumé or the post' in f


def test_a_draft_with_only_known_numbers_is_clean(
    hub: tuple[HubPaths, lcfg.LeadsConfig],
) -> None:
    paths, cfg = hub
    prep(paths, cfg, Chat("Led 5 engineers; cut latency by 40%."), models_open=True)
    entry = queuemod.load(paths)["f"]
    done, flagged = queuemod.drafts_state(paths, "f", entry["needed"])
    assert done and flagged == []


# ---------------------------------------------------------------- schedule


def test_prepare_job_is_a_model_job_added_only_with_the_queue_on(
    tmp_path: Path,
) -> None:
    import argparse

    from workgraph.agents.career import cli_leads
    from workgraph.agents.schedule.model import load_jobs

    paths, cfg = seed(tmp_path, queue_size=5)
    job = cli_leads.prepare_job(cfg)
    job.validate()
    assert job.models and not job.lane and job.every_minutes == 60
    assert job.steps[0].argv[-3:] == ["prepare", "--scheduled", "--quiet"]
    install = argparse.Namespace(action="install")
    cli_leads._schedule(install, paths, cfg, None)
    assert cli_leads.PREPARE_JOB in load_jobs(paths)
    cfg.queue_size = 0
    cli_leads._schedule(install, paths, cfg, None)
    assert cli_leads.PREPARE_JOB not in load_jobs(paths)
    assert cli_leads.JOB in load_jobs(paths)  # the daily job as before


def test_next_drafting_run_names_the_next_model_hours(tmp_path: Path) -> None:
    import argparse

    from workgraph.agents.career import cli_leads

    paths, cfg = seed(tmp_path, queue_size=5)
    assert queuemod.next_drafting(paths, SUNDAY).startswith("not scheduled")
    cli_leads._schedule(argparse.Namespace(action="install"), paths, cfg, None)
    closed_hours(paths)
    assert queuemod.next_drafting(paths, SUNDAY).startswith("Mon ")
    hours.save(paths, hours.Hours())
    assert queuemod.next_drafting(paths, SUNDAY) == "within 60 min (model hours open)"
