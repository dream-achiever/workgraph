# SPDX-License-Identifier: Apache-2.0
"""A course chapter is the day's concept only when it serves the goal
(course_fit, ADR-0077 §39.14). Local only: goals are stubbed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from test_agents_study_praxistao import TODAY, Web, _roles, _sync
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import course_fit, runner, siteindex_frontier
from workgraph.agents.study import siteindex_terms as terms


def _topics(*labels: str) -> list[tuple[str, ...]]:
    return [tuple(terms.words(x)) for x in labels]


GOAL = _topics("llm", "transformer", "embedding", "rate limit", "cache", "http")
GO_TEXT = (
    "Every Go file starts with a package clause. A module is a tree of "
    "packages with a go.mod file. Run go build and the compiler writes a "
    "binary; net/http is a package from the standard library. " * 20
)
AI_TEXT = (
    "An LLM predicts the next token with a transformer. Each token has an "
    "embedding; a KV cache keeps attention keys so the LLM decodes faster, "
    "and a rate limit protects the model server. " * 20
)


def test_beginner_language_chapter_is_off_goal() -> None:
    why = course_fit.check(GOAL, "Go programming: Hello World, Packages", GO_TEXT)
    assert why.startswith("a beginner chapter")
    # without the beginner words it is still off the goal by its text
    why = course_fit.check(GOAL, "Go programming: Packages", GO_TEXT)
    assert why.startswith("off your goal:") and "per 1,000 words" in why


def test_chapter_about_goal_topics_fits() -> None:
    assert course_fit.check(GOAL, "Machine learning: Generative AI", AI_TEXT) == ""


def test_title_naming_a_goal_topic_fits_even_with_thin_text() -> None:
    assert course_fit.check(GOAL, "Go: an HTTP server", "short") == ""


def test_one_topic_repeated_is_not_enough() -> None:
    text = "cache " * 100 + "word " * 900
    assert course_fit.check(GOAL, "Chapter 9", text).startswith("off your goal")


def test_no_goal_topics_everything_fits() -> None:
    assert course_fit.check([], "Go: Hello World", GO_TEXT) == ""


def test_no_site_index_means_no_check(tmp_path: Path) -> None:
    cfg = cfgmod.StudyConfig()
    cfg.site_index = False
    assert course_fit.for_run(None, cfg) is None  # type: ignore[arg-type]


class _Goal:
    def __init__(self, labels: list[str]) -> None:
        self.topics = [{"label": x, "stems": list(terms.words(x))} for x in labels]


def _with_goal(monkeypatch: Any, labels: list[str]) -> cfgmod.StudyConfig:
    monkeypatch.setattr(
        siteindex_frontier, "for_run", lambda paths, cfg, today=None: [_Goal(labels)]
    )
    cfg = cfgmod.StudyConfig(roles=["ai-engineer", "backend-senior"])
    cfg.site_index = True
    return cfg


def test_course_pick_skips_an_off_goal_chapter(
    tmp_path: Path, monkeypatch: Any
) -> None:
    paths, _ = _sync(tmp_path, Web())
    cfg = _with_goal(monkeypatch, ["llm", "transformer", "system design"])
    logs: list[str] = []
    pick = runner.course_pick(paths, cfg, _roles(paths), [], TODAY, logs.append)
    assert pick is None  # the day falls through to the goal-steered pick
    assert any("skipped 'Go programming: Hello World" in m for m in logs)


def test_course_pick_keeps_a_chapter_that_serves_the_goal(
    tmp_path: Path, monkeypatch: Any
) -> None:
    paths, _ = _sync(tmp_path, Web())
    cfg = _with_goal(monkeypatch, ["go modul", "packag"])
    pick = runner.course_pick(paths, cfg, _roles(paths), [], TODAY)
    assert pick is not None and pick.source == "course"


def test_broken_goal_check_never_blocks_the_course_day(
    tmp_path: Path, monkeypatch: Any
) -> None:
    paths, _ = _sync(tmp_path, Web())

    def boom(paths: Any, cfg: Any, today: Any = None) -> Any:
        raise OSError("index locked")

    monkeypatch.setattr(siteindex_frontier, "for_run", boom)
    cfg = cfgmod.StudyConfig(roles=["ai-engineer", "backend-senior"])
    cfg.site_index = True
    logs: list[str] = []
    pick = runner.course_pick(paths, cfg, _roles(paths), [], TODAY, logs.append)
    assert pick is not None
    assert any("course goal check not used" in m for m in logs)


def test_empty_text_and_no_title_topic_is_off_goal() -> None:
    assert course_fit.check(GOAL, "Chapter 1", "").startswith("no goal topic")


BROAD_TEXT = "llm transformer embedding rate limit cache http. " * 20


def test_broad_survey_chapter_is_skipped_even_naming_a_topic() -> None:
    why = course_fit.check(GOAL, "Machine learning: LLM Deep Dive", BROAD_TEXT)
    assert why.startswith("a broad survey: 6 goal topics")


def test_focused_deep_dive_still_fits() -> None:
    text = (
        "The KV cache keeps keys; the cache grows with context. " * 20
        + "An LLM reads it. "
    )
    assert course_fit.check(GOAL, "KV cache deep dive", text) == ""


def test_beginner_chapters_named_by_their_title() -> None:
    for title in ("Installing Go", "Introduction to Kafka", "Python basics",
                  "Getting started with Redis"):  # fmt: skip
        assert course_fit.check(GOAL, title, AI_TEXT).startswith("a beginner")
    # a goal topic in the title: the learner asked for exactly this
    assert course_fit.check(GOAL, "Introduction to LLM serving", AI_TEXT) == ""
