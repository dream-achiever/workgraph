# SPDX-License-Identifier: Apache-2.0
"""The feedback loop: collect, score, tiered apply, watch, rollback, digest."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, feedback, lessons

NOW = dt.datetime(2026, 11, 26, 12, 0)


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    for name in ("cmp-shop-orders", "fmp-observability"):
        skill = paths.skills_dir / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: d\n---\n\n# {name}\n")
    # checks: `true` passes for cmp-shop-, `false` fails for cmp-bad-
    feedback.save_config(
        paths, {"checks": {"skill:cmp-shop-": "true", "skill:cmp-bad-": "false"}}
    )
    audit = paths.home / ".mcp" / "gate" / "audit" / "2026-11-25.jsonl"
    audit.parent.mkdir(parents=True)
    audit.write_text(
        "\n".join(
            json.dumps(e)
            for e in (
                {"event": "call", "decision": "write_blocked", "hash": "h1",
                 "server": "fmp-redis-prod", "env": "prod", "client": "cursor",
                 "ts": "2026-11-25T10:00:00", "session": "s1"},
                {"event": "call", "decision": "allowed", "server": "fmp-redis-prod",
                 "hash": "h2", "ts": "2026-11-25T10:01:00"},
            )
        )
        + "\n"
    )  # fmt: skip
    state = paths.home / ".local/share/context-handoff/.state/sess9.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"prompts": ["do X", "that's not right, again"]}))
    run = paths.agents_dir / "evolve" / "runs" / "2026-11-25.json"
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"at": "2026-11-25T09:00:00", "probes": [
        {"name": "hub:doctor", "status": "fail", "exit": 1},
        {"name": "hub:lint", "status": "pass", "exit": 0}]}))  # fmt: skip
    lessons.add_lesson(paths, "skill:cmp-shop-orders", "Changed orders api", "test it")
    lessons.add_lesson(paths, "rules", "Ran a mutating command", "ask first")
    lessons.add_lesson(paths, "skill:fmp-observability", "Wrong index", "use oa")
    return paths


def _lid(hub: HubPaths, component: str) -> str:
    return next(
        lid for lid, e in lessons.list_lessons(hub) if e["component"] == component
    )


def test_collect_every_source_and_is_idempotent(hub: HubPaths) -> None:
    added, per = feedback.collect(hub, NOW.date())
    assert per == {"lessons": 3, "gate": 1, "handoff": 1, "evolve": 1}
    assert added == 6
    assert feedback.collect(hub, NOW.date()) == (0, {})
    lessons.add_lesson(hub, "rules", "Ran a mutating command", "ask first")
    assert feedback.collect(hub, NOW.date())[1] == {"lessons": 1}  # recurrence


def test_score_ranks_and_tiers(hub: HubPaths) -> None:
    feedback.collect(hub, NOW.date())
    tiers = {c.target: c.tier for c in feedback.score(hub, NOW)}
    assert tiers["skill:cmp-shop-orders"] == "T0"
    assert tiers["skill:fmp-observability"] == "T1"
    assert tiers["tool:hub:doctor"] == "T1"
    assert tiers["rules"] == "T2" and tiers["mcp:fmp-redis-prod"] == "T2"
    top = feedback.score(hub, NOW)[0]
    assert top.target == "rules"  # correction + mistake, T2 blast radius


def test_apply_respects_autonomy_tiers_and_checks(hub: HubPaths) -> None:
    assert feedback.apply(hub, now=NOW) == []  # autonomy none (default)
    rows = feedback.apply(hub, autonomy="t0", now=NOW)
    assert [(r["target"], r["outcome"]) for r in rows] == [
        ("skill:cmp-shop-orders", "applied")
    ]
    skill = (hub.skills_dir / "cmp-shop-orders/SKILL.md").read_text()
    assert "Changed orders api" in skill
    rows = feedback.apply(hub, autonomy="t1", now=NOW)
    assert rows[0]["target"] == "skill:fmp-observability"
    assert rows[0]["outcome"].startswith("skipped: no check")  # no check, no change
    assert dict(lessons.list_lessons(hub))[_lid(hub, "rules")]["status"] == "pending"


def test_failing_check_rolls_back_at_once(hub: HubPaths) -> None:
    skill = hub.skills_dir / "cmp-bad-x" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# bad\n")
    lessons.add_lesson(hub, "skill:cmp-bad-x", "Broke x", "fix x")
    rows = {
        r["target"]: r["outcome"] for r in feedback.apply(hub, autonomy="t0", now=NOW)
    }
    assert rows["skill:cmp-bad-x"].startswith("rolled back: check failed")
    assert "LESSONS:START" not in skill.read_text()
    lid = _lid(hub, "skill:cmp-bad-x")
    assert dict(lessons.list_lessons(hub))[lid]["rolled_back"] == 1
    again = feedback.apply(hub, autonomy="t0", now=NOW)
    assert "skill:cmp-bad-x" not in {r["target"] for r in again}  # not retried


def test_watch_keep_escalate_and_t1_rollback(hub: HubPaths) -> None:
    feedback.apply(hub, autonomy="t0", now=NOW)
    assert [w["verdict"] for w in feedback.watch(hub, NOW + dt.timedelta(days=1))] == []
    lid = _lid(hub, "skill:cmp-shop-orders")
    lessons.add_lesson(hub, "skill:cmp-shop-orders", "Changed orders api", "test it")
    [verdict] = [
        w for w in feedback.watch(hub, NOW + dt.timedelta(days=2)) if w["lesson"] == lid
    ]
    assert verdict["verdict"] == "escalate"  # autonomy none: a human decides
    text = feedback.digest(hub, NOW)
    assert f"lesson `{lid}`" in text
    (hub.agents_dir / "pending").mkdir(exist_ok=True)
    (hub.agents_dir / "pending" / "feedback-digest.md").write_text(text)
    assert "1 applied change(s) that did not hold" in feedback.session_line(hub)


def test_t1_rolls_back_when_mistake_recurs(hub: HubPaths) -> None:
    feedback.save_config(hub, {"autonomy": "t1"})
    feedback.apply(hub, now=NOW)
    lid = _lid(hub, "skill:cmp-shop-orders")
    lessons.add_lesson(hub, "skill:cmp-shop-orders", "Changed orders api", "test it")
    judged = {
        w["lesson"]: w["verdict"]
        for w in feedback.watch(hub, NOW + dt.timedelta(days=1))
    }
    assert judged[lid] == "rolled-back"
    assert dict(lessons.list_lessons(hub))[lid]["status"] == "pending"
    assert (
        "LESSONS:START" not in (hub.skills_dir / "cmp-shop-orders/SKILL.md").read_text()
    )


def test_keep_after_window_and_scorecard(hub: HubPaths) -> None:
    feedback.apply(hub, autonomy="t0", now=NOW)
    lid = _lid(hub, "skill:cmp-shop-orders")
    judged = {
        w["lesson"]: w["verdict"]
        for w in feedback.watch(hub, NOW + dt.timedelta(days=15))
    }
    assert judged[lid] == "keep"
    feedback.collect(hub, NOW.date())
    card = feedback.scorecard(hub, NOW + dt.timedelta(days=15))
    assert card["kept"] == 1 and card["recurrence_rate"] == 0.0
    assert card["lessons_pending"] == 2
    assert card["check_coverage_t0_t1"] == 0.0  # fmp-observability has no check


def test_run_writes_digest_and_scorecard_and_cli(
    hub: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    result = feedback.run(hub, NOW)
    assert result["collected"] == 6 and result["applied"] == []
    digest = (hub.agents_dir / "pending" / "feedback-digest.md").read_text()
    assert "1. `rules`" in digest and "Waiting for autonomy (2" in digest
    assert "1 item(s) for a human" not in feedback.session_line(hub)
    assert feedback.session_line(hub).startswith("Feedback digest: 2 item(s)")
    parser = argparse.ArgumentParser()
    feedback.add_parser(parser.add_subparsers(dest="agents_command"))
    assert (
        feedback.cmd(parser.parse_args(["feedback", "config", "--autonomy", "t0"]), hub)
        == 0
    )
    assert feedback.config(hub)["autonomy"] == "t0"
    assert feedback.cmd(parser.parse_args(["feedback", "apply", "--dry-run"]), hub) == 0
    assert "would apply" in capsys.readouterr().out
    lid = _lid(hub, "skill:cmp-shop-orders")
    assert feedback.cmd(parser.parse_args(["feedback", "apply"]), hub) == 0
    assert feedback.cmd(parser.parse_args(["feedback", "rollback", lid]), hub) == 0
    assert dict(lessons.list_lessons(hub))[lid]["status"] == "pending"
    assert (
        feedback.scorecard(hub, NOW)["recurred"] == 0
    )  # manual rollback is no recurrence


def test_e2e_process_skill_is_not_t0_and_path_placeholder(hub: HubPaths) -> None:
    cfg = feedback.config(hub)
    assert feedback.tier("skill:e2e-test-skill-author", cfg) == "T1"
    assert feedback.tier("skill:e2e-omus-1", cfg) == "T0"
    cfg["checks"] = {"skill:e2e-": "lint {path}"}
    cmd = feedback.check_command("skill:e2e-omus-1", cfg, hub)
    assert cmd.endswith("e2e-omus-1/SKILL.md") and cmd.startswith("lint ")
