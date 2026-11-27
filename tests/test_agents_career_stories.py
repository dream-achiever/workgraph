# SPDX-License-Identifier: Apache-2.0
"""Incident story bank: sanitising, ranking, drafting (rule and fake model),
leaks block confirmation, drills schedule review and feed mocks. No network,
no real model."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import (
    cli_practice,
    cli_stories,
    mock,
    review,
    stories,
    stories_draft,
    stories_drill,
)
from workgraph.agents.career import config as cfgmod

NOW = dt.datetime(2026, 11, 27, 10, 0)
TERMS = ["Acme=a retailer", "Orion=the order service", "Jane Roe"]

REPORT = """# Incident Triage Result

## Summary
Orion stopped writing orders for Acme after the 2.4.1 deploy; ticket OPS-1234.
Jane Roe reported it from https://grafana.acme.internal/d/abc on-call.

## Business Impact
About 12000 orders were delayed for 45 min; 3% of checkouts failed.

## Investigation steps
We ruled out the database first (not the cause: CPU was 20%). Then we
suspected the cache; also not the cause. A reproduction showed the timeout.

## Root cause
The connection pool of 10 was exhausted by a retry storm against a slow
downstream service; requests waited 30 s and timed out. order_id 99123 failed.

## Mitigation
Rolled back to 2.4.0 and raised the pool to 40.

## Prevention
Added a circuit breaker, a pool saturation alert and a load test in CI.

## Lessons
Retries without a budget turn a slow dependency into an outage.
"""


@pytest.fixture
def setup(tmp_path: Path) -> tuple[HubPaths, cfgmod.CareerConfig, Path]:
    paths = HubPaths(tmp_path / "hub")
    rca = tmp_path / "rca"
    rca.mkdir()
    (rca / "OPS-1234.md").write_text(REPORT)
    (rca / "tiny.md").write_text("# too short")
    (rca / "minor.md").write_text("# Minor\n\nA label typo was fixed. " * 30)
    cfg = cfgmod.CareerConfig(rca_dirs=[str(rca)], private_terms=TERMS)
    cfgmod.save(paths, cfg)
    return paths, cfg, rca


# --------------------------------------------------------------- sanitising
def test_sanitise_removes_every_private_thing() -> None:
    out = stories.sanitise(REPORT, TERMS)
    for bad in ("Acme", "Orion", "Jane Roe", "OPS-1234", "grafana", "99123"):
        assert bad not in out, bad
    assert "a retailer" in out and "the order service" in out
    assert "[ticket]" in out and "[link]" in out and "order_id [id]" in out
    assert "12000" in out and "45 min" in out  # impact numbers stay
    assert stories.leaks(out, TERMS) == []
    more = "check `campaign_id` 92064, Freshdesk #84681 and **95848** now"
    assert stories.sanitise(more, []) == (
        "check `campaign_id` [id], Freshdesk #[id] and **[id]** now"
    )
    assert stories.leaks("call ops@acme.com at 10.0.0.1 about Orion", TERMS) == [
        "email", "host", "ip", "term:Acme", "term:Orion"
    ]  # fmt: skip


def test_terms_match_whole_words_only() -> None:
    assert stories.sanitise("Orionic and Orion-x stay; Orion goes", ["Orion"]) == (
        "Orionic and Orion-x stay; [redacted] goes"
    )


def test_candidates_rank_story_rich_reports_first(setup: Any) -> None:
    _, _, rca = setup
    cands = stories.candidates([rca])
    assert [c.path.name for c in cands] == ["OPS-1234.md", "minor.md"]  # tiny skipped
    top = cands[0]
    assert top.score > cands[1].score
    assert {"dependency", "ambiguity"} <= set(top.themes)
    assert top.id == stories.candidates([rca])[0].id  # stable


# ------------------------------------------------------------------ drafting
def test_rule_draft_fills_from_sections_and_is_clean(setup: Any) -> None:
    _, _, rca = setup
    s = stories_draft.draft(rca / "OPS-1234.md", TERMS, None, NOW)
    assert s["drafted_by"] == "rule" and s["status"] == "draft"
    assert s["title"].startswith("the order service stopped writing orders")
    assert "retry storm" in s["root_cause"] and "12000" in s["impact"]
    assert "circuit breaker" in s["prevention"] and "ruled out" in s["hypotheses"]
    assert s["leaks"] == [] and s["unsourced"] == []
    assert "Acme" not in json.dumps(s)
    assert "you" not in s["my_role"] and stories.can_confirm(s).startswith("say what")


def _fake_chat(payload: dict[str, Any]) -> Any:
    seen: list[str] = []

    def chat(model: str, system: str, user: str, tokens: int) -> str:
        seen.append(user)
        return json.dumps(payload)

    chat.seen = seen  # type: ignore[attr-defined]
    return chat


def test_model_never_sees_private_names_and_leaks_are_caught(setup: Any) -> None:
    _, _, rca = setup
    payload = {k: f"{k} text" for k in stories.FIELDS}
    payload.update(
        title="Retry storm took orders down",
        impact="12000 orders delayed; 70 teams paged",  # 70 is not in the report
        themes=["dependency", "nonsense"],
        followups=["Why no alert?"],
        short="We saw it at Acme ...",  # the model echoed a name: sanitised again
        long="",
    )
    chat = _fake_chat(payload)
    s = stories_draft.draft(rca / "OPS-1234.md", TERMS, (chat, "m1"), NOW)
    assert "Acme" not in chat.seen[0] and "Orion" not in chat.seen[0]
    assert s["drafted_by"] == "model:m1"
    assert s["themes"] == ["dependency"]
    assert "a retailer" in s["short"] and s["leaks"] == []
    assert s["unsourced"] == ["70"]


def test_model_failure_falls_back_to_rule(setup: Any) -> None:
    _, _, rca = setup

    def chat(model: str, system: str, user: str, tokens: int) -> str:
        return "not json"

    s = stories_draft.draft(rca / "OPS-1234.md", TERMS, (chat, "m1"), NOW)
    assert s["drafted_by"] == "rule" and "retry storm" in s["root_cause"]


def test_upsert_keeps_confirmed_and_your_part() -> None:
    data: dict[str, Any] = {"stories": [{"id": "x", "status": "confirmed",
                                         "my_role": "I led it"}]}  # fmt: skip
    assert not stories_draft.upsert(data, {"id": "x", "status": "draft"})
    assert stories_draft.upsert(data, {"id": "x", "status": "draft"}, force=True)
    assert data["stories"][0]["my_role"] == "I led it"


# ------------------------------------------------------------------ CLI flow
def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_cli_draft_confirm_blocks_leaks_then_coverage(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg, _ = setup
    cli_stories._draft(_ns(ids=[], top=1, no_model=True, force=False), paths, cfg)
    s = stories.load(paths)["stories"][0]
    with pytest.raises(ValueError, match="YOUR part"):
        cli_stories._confirm(_ns(id=s["id"], role=""), paths, cfg)
    cli_stories._edit(_ns(id=s["id"], set=["lesson=Ask Orion team first"]), paths, cfg)
    with pytest.raises(ValueError, match="term:Orion"):
        cli_stories._confirm(_ns(id=s["id"], role="I found the pool"), paths, cfg)
    cli_stories._edit(_ns(id=s["id"], set=["lesson=Budget your retries"]), paths, cfg)
    cli_stories._confirm(_ns(id=s["id"], role="I traced the pool"), paths, cfg)
    assert stories.get(stories.load(paths), s["id"])["status"] == "confirmed"
    cov = cli_stories.coverage(stories.load(paths))
    assert s["id"] in cov["dependency"]
    assert cov["scale"] == []
    out = cli_stories.render(stories.get(stories.load(paths), s["id"]))
    assert "My part" in out and "Follow-up ladder" in out
    cli_stories._export(_ns(out=str(paths.home / "x.md")), paths, cfg)
    assert (paths.home / "x.md").stat().st_mode & 0o077 == 0


# ------------------------------------------------------------------- drills
STORY = {
    "id": "s1", "status": "confirmed", "title": "Retry storm",
    "detection": "a pool saturation alert fired",
    "impact": "12000 orders delayed for 45 min",
    "root_cause": "connection pool exhausted by a retry storm on a slow dependency",
    "my_role": "I traced the pool and proposed the breaker",
    "mitigation": "rolled back and raised the pool",
    "prevention": "circuit breaker, saturation alert, load test",
    "lesson": "retries need a budget", "themes": ["dependency"],
}  # fmt: skip


def test_checklist_and_delivery() -> None:
    good = (
        "The pool saturation alert fired. 12000 orders were delayed. The connection "
        "pool was exhausted by a retry storm on a slow dependency. I traced the "
        "pool and proposed the breaker. We rolled back and raised the pool, then "
        "added a circuit breaker, saturation alert and load test. Lesson: retries "
        "need a budget."
    )
    cov = stories_drill.covered(good, STORY)
    assert all(cov.values()), cov
    weak = stories_drill.covered("We fixed a bug, basically.", STORY)
    assert stories_drill.score(weak) < 3
    assert not weak["my_role"]  # "we" only: your part is missing
    d = stories_drill.delivery("um so basically um it broke", 6)
    assert d["fillers"] == 3 and d["wpm"] == 60


def test_drill_schedules_review_and_review_describes_it(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    data = {"stories": [dict(STORY)]}
    stories.save(paths, data)
    day = NOW.date()
    s = stories_drill.pick(data, day, review.load(paths), random.Random(1))
    assert s is not None and s["id"] == "s1"
    got = stories_drill.record(paths, data, s, {"a": True, "b": False}, day)
    assert got == 5.0 and stories.load(paths)["stories"][0]["drills"] == 1
    assert "story:s1" in review.load(paths)["items"]
    prompt, hint = cli_practice._describe(paths, "story:s1") or ("", "")
    assert "Retry storm" in prompt and "your part: I traced" in hint
    assert cli_practice._describe(paths, "story:gone") is None


def test_story_hints_for_incident_questions(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    stories.save(paths, {"stories": [dict(STORY), {**STORY, "id": "d",
                                                  "status": "draft"}]})  # fmt: skip
    hints = mock.story_hints(paths, "Tell me about the hardest production incident")
    assert [h["title"] for h in hints] == ["story s1: Retry storm"]
    assert mock.story_hints(paths, "Tell me about a deadline") == []


def test_internal_names_and_list_ids_are_sanitised() -> None:
    text = (
        "fell back to OA_PUSH_DPS_DATA via `MagentaTvProcessor`\n- 12541: 730,758 users"
    )
    out = stories.sanitise(text, ["DPS=the push service", "MagentaTV=the TV app"])
    assert (
        out == "fell back to [internal name] via [internal name]\n- [id]: 730,758 users"
    )
    assert stories.leaks("table OA_DPS_X", ["DPS"]) == ["term:DPS"]


def test_model_spill_claimed_part_and_made_up_sentences(setup: Any) -> None:
    _, _, rca = setup
    payload = {k: "" for k in stories.FIELDS}
    payload.update(
        title="Retry storm", root_cause="The connection pool was exhausted.",
        mitigation='Rolled back to the earlier version. fix":"Raised the pool',
        prevention="We built a brand new global chaos engineering platform overnight.",
        themes=["hardest", "data", "scale", "deploy", "customer", "mistake"],
        followups=[], short="It broke. [my part: I led the whole response]", long="",
    )  # fmt: skip
    s = stories_draft.draft(rca / "OPS-1234.md", TERMS, (_fake_chat(payload), "m"), NOW)
    assert s["mitigation"] == "Rolled back to the earlier version."
    assert "I led" not in s["short"] and stories_draft.MY_PART in s["short"]
    assert len(s["themes"]) == stories.MAX_THEMES
    assert any("chaos engineering" in u for u in s["ungrounded"])
    assert not any("connection pool" in u for u in s["ungrounded"])


def test_followups_climb_with_the_story_tier() -> None:
    rng = random.Random(4)
    s: dict[str, Any] = {"followups": ["Why no alert on the lag?"]}
    assert stories_drill.tier_of(s) == "foundation"
    got = stories_drill.followups_for(s, 2, rng)
    assert len(got) == 2 and all(q in stories_drill.TIERED["foundation"] for q in got)
    assert stories_drill.followups_for(s, 0, rng) == []
    s["tier"] = "intermediate"
    pool = set(stories_drill.TIERED["intermediate"]) | {"Why no alert on the lag?"}
    got = stories_drill.followups_for(s, 9, rng)
    assert got[0] in stories_drill.TIERED["intermediate"] and set(got) <= pool
    assert any("someone else fixed" in q for q in stories_drill.TIERED["intermediate"])
    assert stories_drill.next_tier("foundation", 8.6) == "intermediate"
    assert stories_drill.next_tier("expert", 9.0) == "expert"
    assert stories_drill.next_tier("intermediate", 2.9) == "foundation"
    assert stories_drill.next_tier("intermediate", 5.0) == "intermediate"
    s["tier"] = "bogus"
    assert stories_drill.tier_of(s) == "foundation"
