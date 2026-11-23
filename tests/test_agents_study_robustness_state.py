# SPDX-License-Identifier: Apache-2.0
"""Study state robustness: hand-edited, half-written or odd hub files, a
failure after the pack is saved, and input that ends (Ctrl-D) mid-quiz."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import (
    basics,
    coverage,
    curriculum,
    evals,
    fresh,
    learn,
    models,
    packs,
    progress,
    quiz,
    runner,
    sources,
    srs,
)
from workgraph.agents.study import config as cfgmod

EVENING = dt.datetime(2026, 11, 19, 20, 0)
NEXT_EVENING = dt.datetime(2026, 11, 20, 20, 0)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_BROWSER", str(tmp_path / "no-browser"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _write(paths: HubPaths, name: str, text: str) -> Path:
    f = cfgmod.study_dir(paths) / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


# ------------------------------------------------------------ wrong shapes
@pytest.mark.parametrize("text", ["[1, 2]", "null", "7", '"x"'])
def test_state_files_of_the_wrong_shape_read_as_empty(
    paths: HubPaths, text: str
) -> None:
    for name in (
        "state.json",
        "srs.json",
        "basics.json",
        "eval.json",
        "coverage.json",
        "sources-state.json",
        "revisit.json",
    ):
        _write(paths, name, text)
    assert runner.load_state(paths)["history"] == []
    assert srs.load(paths) == {"items": {}}
    assert basics.load(paths) == {"items": {}}
    assert evals.load(paths) == {"models": {}}
    assert coverage._load(paths) == {}
    assert sources.load_state(paths)["health"] == {}
    assert learn._load_revisit(paths) == {"items": {}}


def test_history_null_and_odd_rows_are_dropped(paths: HubPaths) -> None:
    _write(paths, "state.json", json.dumps({"history": None, "rotation": []}))
    st = runner.load_state(paths)
    assert st["history"] == [] and st["rotation"] == {}
    _write(paths, "state.json", json.dumps({"history": [1, {"day": "2026-11-19"}]}))
    assert runner.load_state(paths)["history"] == [{"day": "2026-11-19"}]


def test_jsonl_rows_that_are_not_objects_are_skipped(paths: HubPaths) -> None:
    _write(paths, "quiz-log.jsonl", '[1]\n{"key": "2026-11-19-a#1", "score": 4}\n7\n')
    assert [r["key"] for r in learn.attempts(paths)] == ["2026-11-19-a#1"]
    assert cfgmod.read_rows(cfgmod.study_dir(paths) / "missing.jsonl") == []


# ------------------------------------------------------------------ config
@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        '{"quiet": "off"}',
        '{"models": ["qwen"]}',
        '{"questions": "five"}',
        '{"notify": "maybe"}',
        '{"roles": "lld"}',
        '{"roles": ["lld"], "questions": 5',  # half written
    ],
)
def test_bad_config_is_a_clear_error_naming_the_file(paths: HubPaths, raw: str) -> None:
    f = _write(paths, "config.json", raw)
    with pytest.raises(ValueError, match=re.escape(f.name)):
        cfgmod.load(paths)


def test_config_string_booleans_and_numbers(paths: HubPaths) -> None:
    _write(
        paths,
        "config.json",
        json.dumps(
            {
                "notify": "false",
                "questions": "6",
                "budget_minutes": 30.0,
                "notes": {"commit": "no", "push": "yes"},
            }
        ),
    )
    cfg = cfgmod.load(paths)
    assert cfg.notify is False and cfg.questions == 6 and cfg.budget_minutes == 30
    assert cfg.notes_commit is False and cfg.notes_push is True


def test_config_save_is_atomic(paths: HubPaths) -> None:
    path = cfgmod.save(paths, cfgmod.StudyConfig())
    assert cfgmod.load(paths) == cfgmod.StudyConfig()
    assert not list(path.parent.glob("*.tmp"))


def test_overnight_quiet_override_covers_the_whole_night() -> None:
    cfg = cfgmod.StudyConfig(
        quiet_from="22:00",
        quiet_to="07:00",
        quiet_days=list(cfgmod.WEEKDAYS),
        quiet_off_until="2026-11-19",
    )
    # 01:00 on the 20th is still the night that began on the 19th
    assert not cfg.in_quiet(dt.datetime(2026, 11, 20, 1, 0))
    # the next night is quiet again
    assert cfg.in_quiet(dt.datetime(2026, 11, 20, 23, 0))


# ---------------------------------------------------------------- partials
def test_partial_files_not_named_by_date_are_ignored(paths: HubPaths) -> None:
    d = cfgmod.study_dir(paths) / "partial"
    d.mkdir(parents=True)
    (d / "2026-11-18 copy.json").write_text("{}")
    good = {"concept": "Raft", "role": "backend-senior", "answers": []}
    (d / "2026-11-18.json").write_text(json.dumps(good))
    assert runner.partial_days(paths) == [dt.date(2026, 11, 18)]
    assert progress._latest_partial(paths) == (
        "2026-11-18",
        {**good, "source": "curriculum"},
    )
    adopted = runner.adopt_stale_partial(paths, dt.date(2026, 11, 19))
    assert adopted is not None and adopted["concept"] == "Raft"


def test_partial_with_a_non_string_concept_is_ignored(paths: HubPaths) -> None:
    runner.save_partial(paths, dt.date(2026, 11, 19), {"concept": 3, "role": "x"})
    assert runner.load_partial(paths, dt.date(2026, 11, 19)) is None


# -------------------------------------------------------------- pack order
def _pack(paths: HubPaths, name: str, at: str) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    (d / "pack.json").write_text(
        json.dumps(
            {"concept": name, "title": name, "questions": [], "generated_at": at}
        )
    )
    return d


def test_a_later_pack_on_the_same_day_wins(paths: HubPaths) -> None:
    _pack(paths, "2026-11-19-zookeeper", "2026-11-19T19:00:00")
    newer = _pack(paths, "2026-11-19-actor-model", "2026-11-19T21:00:00")
    assert runner.pack_for(paths, dt.date(2026, 11, 19)) == newer
    assert runner.latest_pack(paths, dt.date(2026, 11, 20)) == newer


# ------------------------------------------------- failure after pack saved
def test_render_failure_still_records_the_day(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_agents_study import FakeChat

    def boom(*_a: Any, **_k: Any) -> list[Path]:
        raise RuntimeError("Chrome hung")

    monkeypatch.setattr(runner, "render_pack", boom)
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3)
    roles = models.Roles("big", "small", "")
    logs: list[str] = []
    first = runner.generate(paths, cfg, roles, FakeChat(), None, EVENING, logs.append)
    assert first.created and (first.pack_dir / "pack.json").is_file()
    assert any("cards not rendered" in line for line in logs)
    hist = runner.load_state(paths)["history"]
    assert [h["pack"] for h in hist] == [first.pack_dir.name]
    assert runner.partial_days(paths) == []
    # the next day picks a new concept, not the same one again
    second = runner.generate(
        paths, cfg, roles, FakeChat(), None, NEXT_EVENING, logs.append
    )
    assert second.concept != first.concept


def test_existing_pack_missing_from_history_is_recorded(paths: HubPaths) -> None:
    d = _pack(paths, "2026-11-19-raft", "2026-11-19T20:00:00")
    cfg = cfgmod.StudyConfig(roles=["backend-senior"], questions=3)
    got = runner.generate(
        paths,
        cfg,
        models.Roles("big", "small", ""),
        None,
        None,
        EVENING,
        print,  # type: ignore[arg-type]
    )
    assert not got.created and got.pack_dir == d
    assert [h["pack"] for h in runner.load_state(paths)["history"]] == [d.name]


def test_unknown_role_with_a_manual_concept_is_a_clear_error(paths: HubPaths) -> None:
    cfg = cfgmod.StudyConfig(roles=["my-role"], questions=3)
    with pytest.raises(ValueError, match="not in the curriculum"):
        runner.generate(
            paths,
            cfg,
            models.Roles("big", "small", ""),
            None,  # type: ignore[arg-type]
            None,
            EVENING,
            print,
            concept="Raft",
        )


# ------------------------------------------------------- odd hand edits
def test_corrupt_older_pack_drops_only_its_reviews(paths: HubPaths) -> None:
    d = runner.packs_dir(paths) / "2026-11-18-raft"
    d.mkdir(parents=True)
    (d / "pack.json").write_text('{"questions": [')
    assert srs.question(runner.packs_dir(paths), "2026-11-18-raft#1") is None


def test_non_numeric_srs_keys_do_not_break_picking(paths: HubPaths) -> None:
    srs.save(paths, {"items": {"2026-11-19-a#x": {}, "2026-11-19-a#1": {}}})
    assert quiz.pick(paths, "2026-11-19-a", dt.date(2026, 11, 20), 3) == []
    assert learn.today_items(paths, "2026-11-19-a", dt.date(2026, 11, 20), 3) == []


def test_odd_schema_version_migrates() -> None:
    assert packs.migrate({"schema_version": "2b"})["schema_version"] == 2


def test_basics_item_without_packs_is_repaired() -> None:
    data: dict[str, Any] = {"items": {"tcp": {"name": "TCP", "status": "new"}}}
    basics.record(data, ["TCP"], "2026-11-19-a", dt.date(2026, 11, 19))
    assert data["items"]["tcp"]["packs"] == ["2026-11-19-a"]


def test_curriculum_entries_that_are_not_tables_are_skipped(paths: HubPaths) -> None:
    _write(paths, "curriculum.toml", '[roles]\nmine = "x"\n')
    assert "mine" not in curriculum.load_roles(paths)
    _write(paths, "curriculum.toml", "[roles\n")
    with pytest.raises(ValueError, match=r"curriculum\.toml"):
        curriculum.load_roles(paths)


def _item(source: str = "src", **extra: Any) -> fresh.Item:
    return fresh.Item(
        source, "engineering", "Raft in practice", "https://e.x/a",
        dt.date(2026, 11, 19), "summary", extra=dict(extra),
    )  # fmt: skip


def test_fresh_choose_tolerates_an_int_items_reply() -> None:
    item = _item()
    role = curriculum.Role("ai", "AI", "", ())

    def chat(*_a: Any) -> str:
        return '{"concept": "Raft", "items": 1}'

    concept, used = fresh.choose(
        chat, "w", role, [(item, 1.0, 1)], [], dt.date(2026, 11, 19), 14
    )
    # one item from one non-strong source is not corroborated: nothing picked,
    # but the int reply must not crash
    assert (concept, used) in (("Raft", [item]), ("", []))


def test_negative_upvotes_do_not_crash_ranking() -> None:
    ranked = fresh.rank([_item(upvotes=-5)], dt.date(2026, 11, 19), 14, {})
    assert len(ranked) == 1


def test_configured_reviewer_is_never_also_the_judge() -> None:
    from test_agents_study_panel import INSTALLED

    auto = models.pick(INSTALLED, {}, size=2)
    roles = models.pick(INSTALLED, {"reviewer": auto.judge}, size=2)
    assert roles.panel[0] == auto.judge
    assert roles.judge not in (auto.judge, roles.writer)


# ------------------------------------------------------------------- input
def test_quiz_stops_on_end_of_input_and_records_nothing(paths: HubPaths) -> None:
    items = [
        {
            "key": "2026-11-19-a#1",
            "q": {"q": "Why?", "answer_md": "Because."},
            "from_title": "A",
            "from_day": "2026-11-19",
        }
    ] * 3
    said: list[str] = []
    res = quiz.run(
        paths,
        lambda *_a: "{}",
        "w",
        items,
        lambda _p: "",
        said.append,
        dt.date(2026, 11, 20),
    )
    assert res == []
    assert srs.load(paths) == {"items": {}}
    assert not (cfgmod.study_dir(paths) / "quiz-log.jsonl").exists()
    assert any("stopped" in s for s in said)
