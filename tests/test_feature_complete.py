# SPDX-License-Identifier: Apache-2.0
"""Per-feature ``complete`` checks (ADR-0104): one passing and one failing
fixture each, plus the framework (discovery from feature.toml, a raising or
wrong check is incomplete, never a silent pass)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.brief import complete as brief_complete
from workgraph.agents.career import complete as career_complete
from workgraph.agents.context import HubPaths
from workgraph.agents.health import complete as health_complete
from workgraph.agents.improve import complete
from workgraph.agents.localmodels import hours
from workgraph.agents.schedule.model import Job, Step, save_jobs
from workgraph.agents.study import complete as study_complete

FRI_EVENING = dt.datetime(2026, 12, 18, 19, 0)  # an office day, model hours closed
FRI_MORNING = dt.datetime(2026, 12, 18, 8, 0)
SAT = dt.datetime(2026, 12, 19, 19, 0)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    paths = HubPaths(tmp_path)
    hours.save(paths, hours.Hours(start="09:00", end="17:30"))
    return paths


# ---- framework ----------------------------------------------------------------------
def ok_check(ctx: complete.Context) -> complete.Verdict:
    return complete.complete("demo")


def raising_check(ctx: complete.Context) -> complete.Verdict:
    raise RuntimeError("disk on fire")


def wrong_check(ctx: complete.Context) -> object:
    return "fine, probably"


def test_discover_reads_complete_sections_and_isolates_bad_checks(
    tmp_path: Path, paths: HubPaths
) -> None:
    root = tmp_path / "pkg"
    (root / "a").mkdir(parents=True)
    me = __name__
    (root / "a" / "feature.toml").write_text(
        'feature = "agents.demo"\n'
        f'[[complete]]\nname = "ok"\nentry = "{me}:ok_check"\n'
        f'[[complete]]\nname = "boom"\nentry = "{me}:raising_check"\n'
        f'[[complete]]\nname = "odd"\nentry = "{me}:wrong_check"\n'
    )
    got = complete.run_all(paths, FRI_EVENING, root=root)
    assert [(v.name, v.state) for v in got] == [
        ("ok", "complete"),
        ("boom", "incomplete"),
        ("odd", "incomplete"),
    ]
    assert "RuntimeError: disk on fire" in got[1].why
    assert "not a Verdict" in got[2].why
    assert got[0].to_json() == {"name": "ok", "state": "complete", "why": ""}
    (root / "a" / "feature.toml").write_text('[[complete]]\nname = "x"\n')
    with pytest.raises(ValueError, match="needs name and module:func"):
        complete.discover(root)


def test_the_package_declares_the_four_feature_checks() -> None:
    names = {c.name for c in complete.discover()}
    assert {"study", "career-leads", "brief", "health"} <= names


# ---- study --------------------------------------------------------------------------
CHECK = {
    "status": "verified",
    "grounded": True,
    "judge_proven": True,
    "claims": {"total": 4, "sourced": 4},
    "evidence": [{"url": "https://blog.example/ring"}],
}


def _pack(paths: HubPaths, day: dt.date, **over: Any) -> Path:
    d = paths.agents_dir / "study" / "packs" / f"{day.isoformat()}-ring"
    d.mkdir(parents=True)
    note = d / "note.md"
    note.write_text("# note\n")
    (d / "study.pdf").write_bytes(b"%PDF")
    pack = {
        "concept": "Consistent hashing",
        "source": "curriculum",
        "index_first": True,
        "one_liner": "Keys and nodes share a ring, so few keys move.",
        "why_it_matters": "Caches scale out without a stampede.",
        "key_points": ["Adding 1 node moves about 1/N of the keys."],
        "primer": {"answer_md": "With N nodes about 1/N of keys move.", "check": CHECK},
        "questions": [
            {"q": "a", "level": "basic", "answer_md": "A ring.", "check": CHECK},
            {"q": "b", "level": "senior", "answer_md": "Vnodes.", "check": CHECK},
        ],
        "understand": {
            "problem": "Adding a cache node remaps almost every key.",
            "naive": "Use the key's hash modulo the node count.",
            "breaks": "The modulus changes, so nearly every key moves.",
            "fix": "Place keys and nodes on one ring.",
            "analogy": "Seats around a round table.",
            "analogy_limit": "Real nodes have uneven capacity.",
        },
        "reading": [{"title": "Ring", "url": "https://blog.example/ring"}],
        "notes_write": {"file": str(note)},
    } | over
    (d / "pack.json").write_text(json.dumps(pack))
    return d


def test_study_complete_when_todays_pack_is_whole(paths: HubPaths) -> None:
    _pack(paths, FRI_EVENING.date())
    v = study_complete.verdict(paths, FRI_EVENING)
    assert v.state == "complete", v.why


def test_study_incomplete_names_every_gap(paths: HubPaths) -> None:
    bare = {k: v for k, v in CHECK.items() if k != "evidence"}
    _pack(
        paths,
        FRI_EVENING.date(),
        why_it_matters="",
        questions=[
            {"q": "a", "level": "basic", "answer_md": "", "check": bare},
            {"q": "b", "level": "senior", "answer_md": "x", "check": CHECK},
        ],
    )
    v = study_complete.verdict(paths, FRI_EVENING)
    assert v.state == "incomplete"
    assert "empty: why_it_matters, Q1 answer" in v.why
    assert "no page cited: Q1" in v.why


def test_study_without_a_pack_is_skipped_or_incomplete(paths: HubPaths) -> None:
    assert study_complete.verdict(paths, SAT).state == "skipped"
    early = study_complete.verdict(paths, FRI_MORNING)
    assert (early.state, early.why) == (
        "skipped",
        "not due yet: model hours close at 17:30",
    )
    late = study_complete.verdict(paths, FRI_EVENING)
    assert (late.state, late.why) == ("incomplete", "no pack for 2026-12-18")


def test_study_job_contract_checks_the_due_day(paths: HubPaths) -> None:
    study = paths.agents_dir / "study"
    study.mkdir()
    assert (
        study_complete.due_pack(study, FRI_EVENING)
        == "no pack for 2026-12-18 (packs/2026-12-18-*/pack.json)"
    )
    # before the hours close on Friday, Thursday is the day that must be done
    assert "2026-12-17" in study_complete.due_pack(study, FRI_MORNING)
    d = _pack(paths, FRI_EVENING.date())
    assert study_complete.due_pack(study, FRI_EVENING) == ""
    assert study_complete.due_pack(study, SAT) == ""  # Saturday: Friday's pack
    (d / "study.pdf").unlink()
    assert study_complete.due_pack(study, SAT).endswith("no study.pdf")


MOVED = {"state": "moved", "moved_at": "2026-12-15"}


# ---- career leads -------------------------------------------------------------------
def _leads(paths: HubPaths, day: dt.date, status: dict[str, str]) -> Path:
    from workgraph.agents.career.leads.runner import day_path

    f = day_path(paths, day)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"status": status, "leads": [], "new_ids": []}))
    return f


def _all_sources(paths: HubPaths) -> dict[str, str]:
    from workgraph.agents.career.leads import config, sources

    return {s.name: "ok 3" for s in sources.enabled(config.load(paths))}


def test_leads_complete_covers_every_source_and_moved_board(paths: HubPaths) -> None:
    from workgraph.agents.career.leads import boards

    boards.save(
        paths, {"greenhouse:gone": {"state": "moved", "moved_at": "2026-12-15"}}
    )
    status = _all_sources(paths) | {"greenhouse:gone": "moved: asked weekly"}
    f = _leads(paths, FRI_EVENING.date(), status)
    assert career_complete.leads_run(f, FRI_EVENING) == ""
    v = career_complete.verdict(paths, FRI_EVENING)
    assert v.state == "complete", v.why


def test_leads_incomplete_when_a_source_or_moved_board_is_left_out(
    paths: HubPaths,
) -> None:
    from workgraph.agents.career.leads import boards

    boards.save(
        paths, {"greenhouse:gone": {"state": "moved", "moved_at": "2026-12-15"}}
    )
    status = _all_sources(paths)
    _leads(paths, dt.date(2026, 12, 17), status | {"greenhouse:gone": "moved"})
    first = sorted(status)[0]
    del status[first]
    f = _leads(paths, FRI_EVENING.date(), status)
    why = career_complete.leads_run(f, FRI_EVENING)
    assert f"neither answered nor failed: {first}" in why
    assert "moved board(s) not shown: greenhouse:gone" in why
    assert career_complete.verdict(paths, FRI_EVENING).state == "incomplete"


def test_leads_without_a_list(paths: HubPaths) -> None:
    assert career_complete.verdict(paths, SAT).state == "skipped"
    assert career_complete.verdict(paths, FRI_MORNING).state == "skipped"
    v = career_complete.verdict(paths, FRI_EVENING)
    assert (v.state, v.why) == ("incomplete", "no leads list for 2026-12-18")


# ---- brief --------------------------------------------------------------------------
GOOD_BRIEF = (
    "# Pending work: morning (2026-12-18 05:13)\n\n| Type | hub |\n|---|---|\n"
    "_No summary: local model unavailable._\n\n# Facts\n\n## demo (branch `main`)\n"
)


def _brief(paths: HubPaths, text: str, done: str = "2026-12-18") -> None:
    from workgraph.agents.brief import runner, slots

    repo = paths.home / "demo"
    repo.mkdir()
    (paths.agents_dir / "brief.json").write_text(
        json.dumps({"repos": [{"path": str(repo)}]})
    )
    slots.save_state(paths, {"done": {"morning": done}})
    out = runner.output_path(paths)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)


def test_brief_complete_with_every_section(paths: HubPaths) -> None:
    _brief(paths, GOOD_BRIEF)
    v = brief_complete.verdict(paths, FRI_EVENING)
    assert v.state == "complete", v.why


def test_brief_incomplete_without_its_sections_or_its_slot(paths: HubPaths) -> None:
    _brief(paths, "# Pending work: morning\n")
    v = brief_complete.verdict(paths, FRI_EVENING)
    assert v.state == "incomplete"
    assert v.why == (
        "missing: count table, summary (or why there is none), facts, facts for demo"
    )
    from workgraph.agents.brief import slots

    slots.save_state(paths, {"done": {"morning": "2026-12-17"}})
    missed = brief_complete.verdict(paths, FRI_EVENING)
    assert missed.why.startswith("slot morning") and missed.state == "incomplete"
    slots.save_state(
        paths,
        {"last_skip": {"at": "2026-12-18T11:00:00", "reason": "nobody at the machine"}},
    )
    assert brief_complete.verdict(paths, FRI_EVENING).state == "skipped"
    assert brief_complete.verdict(paths, dt.datetime(2026, 12, 18, 4, 0)).state == (
        "skipped"
    )


# ---- health -------------------------------------------------------------------------
def _health(paths: HubPaths, seen: list[str]) -> None:
    jobs = {
        n: Job(n, [Step(["workgraph", "agents", n])], every_minutes=60)
        for n in ("health", "study")
    }
    save_jobs(paths, jobs)
    pending = paths.agents_dir / "pending"
    pending.mkdir()
    (pending / "health.md").write_text("# Daily health\n")
    h = paths.agents_dir / "health"
    h.mkdir()
    (h / "issues.json").write_text("{}")
    (h / "jobs-seen.json").write_text(json.dumps(dict.fromkeys(seen, "2026-12-18")))


def test_health_complete_when_it_wrote_and_saw_every_job(paths: HubPaths) -> None:
    _health(paths, ["health", "study"])
    v = health_complete.verdict(paths, dt.datetime.now().astimezone())
    assert v.state == "complete", v.why


def test_health_incomplete_names_a_job_without_a_verdict(paths: HubPaths) -> None:
    _health(paths, ["health"])
    (paths.agents_dir / "pending" / "health.md").unlink()
    v = health_complete.verdict(paths, dt.datetime.now().astimezone())
    assert v.state == "incomplete"
    assert v.why == "health.md missing; no liveness verdict for: study"
    later = dt.datetime.now().astimezone() + dt.timedelta(hours=30)
    stale = health_complete.verdict(paths, later)
    assert "issues.json last written" in stale.why
