"""Incident and behavioural packs teach the STAR round (study/star.py)."""

from __future__ import annotations

from workgraph.agents.study import star


def test_incident_concepts_need_star() -> None:
    assert star.applies("Large-scale incident command and organisational learning")
    assert star.applies("Blameless postmortems")
    assert star.applies("On-call escalation policies")
    assert not star.applies("Consistent hashing")
    assert "Tell it in an interview (STAR)" in star.primer_extra("Outage response")
    assert star.primer_extra("Bloom filters") == ""


def test_the_last_question_becomes_a_star_question_once() -> None:
    qs = [{"q": f"q{n}", "level": "intermediate"} for n in range(4)]
    out = star.ensure_question("Incident command", qs, ("basic", "intermediate"))
    assert len(out) == 4 and out[:3] == qs[:3]
    assert "STAR" in out[-1]["q"] and out[-1]["level"] == "intermediate"
    assert star.ensure_question("Incident command", out, ("basic",)) == out
    assert star.ensure_question("Bloom filters", qs, ("basic",)) == qs


def test_incident_notes_point_to_the_story_drill() -> None:
    assert star.DRILL in star.drill_line({"concept": "Postmortem culture"})
    assert star.drill_line({"concept": "B-trees"}) == ""
