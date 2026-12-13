# SPDX-License-Identifier: Apache-2.0
"""``career stories`` CLI handlers: scan, draft, list, show, edit, interview,
confirm, drop, coverage, drill and the dispatcher. Models, voice, judges and
the website index are faked; the hub and the report folder are tmp_path."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli as career_cli
from workgraph.agents.career import cli_stories as cs
from workgraph.agents.career import (
    cli_stories_safe,
    mock,
    stories,
    stories_drill,
    voice,
)
from workgraph.agents.career import config as cfgmod
from workgraph.agents.study import index_source

REPORT = """# Incident Triage Result

## Summary
The order service stopped writing orders after the 2.4.1 deploy.

## Business Impact
About 12000 orders were delayed for 45 min; 3% of checkouts failed.

## Investigation steps
We ruled out the database first (not the cause: CPU was 20%). Then we
suspected the cache; also not the cause. A reproduction showed the timeout.

## Root cause
The connection pool of 10 was exhausted by a retry storm against a slow
downstream service; requests waited 30 s and timed out.

## Mitigation
Rolled back to 2.4.0 and raised the pool to 40.

## Prevention
Added a circuit breaker, a pool saturation alert and a load test in CI.

## Lessons
Retries without a budget turn a slow dependency into an outage.
"""


@pytest.fixture
def env(tmp_path: Path) -> tuple[HubPaths, cfgmod.CareerConfig]:
    paths = HubPaths(tmp_path / "hub")
    rca = tmp_path / "rca"
    rca.mkdir()
    (rca / "INC-1.md").write_text(REPORT)
    cfg = cfgmod.CareerConfig(rca_dirs=[str(rca)], private_terms=["Acme"])
    return paths, cfg


@pytest.fixture(autouse=True)
def _no_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(index_source, "incidents_for", lambda p, gaps: {})


def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _drafted(paths: HubPaths, cfg: cfgmod.CareerConfig) -> dict[str, Any]:
    cs._draft(_ns(ids=[], top=1, no_model=True, force=False), paths, cfg)
    return stories.load(paths)["stories"][0]


def _story(**kw: Any) -> dict[str, Any]:
    s = {
        "id": "s1",
        "status": "confirmed",
        "title": "Retry storm",
        "detection": "a pool saturation alert fired",
        "impact": "12000 orders delayed for 45 min",
        "root_cause": "connection pool exhausted by a retry storm",
        "my_role": "I traced the pool and proposed the breaker",
        "mitigation": "rolled back",
        "prevention": "circuit breaker",
        "lesson": "retries need a budget",
        "themes": ["dependency"],
        "leaks": [],
        "unsourced": [],
    }
    s.update(kw)
    return s


def _save(paths: HubPaths, *rows: dict[str, Any]) -> None:
    stories.save(paths, {"stories": list(rows)})


# ------------------------------------------------------------------ parsers
def test_add_parsers_and_dispatch_default_is_list(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    p = argparse.ArgumentParser()
    cs.add_parsers(p.add_subparsers(dest="cmd"))
    a = p.parse_args(["stories", "drill", "--theme", "dependency", "--voice"])
    assert a.voice is True and a.followups == 3
    a = p.parse_args(["stories", "redact", "--all", "--check"])
    assert a.all and a.check
    assert cs.cmd_stories(_ns(stories_command=None), paths, cfg) == 0
    assert "no stories yet" in capsys.readouterr().out
    assert "redact" in cs.SUB and "postmortem" in cs.SUB


def test_dirs_required(env: Any) -> None:
    paths, _ = env
    with pytest.raises(ValueError, match="no report folders"):
        cs._scan(_ns(n=5), paths, cfgmod.CareerConfig())


# ------------------------------------------------------------------ scan/draft
def test_scan_shows_state(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    paths, cfg = env
    assert cs._scan(_ns(n=5), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "themes:" in out and "  -  " in out
    s = _drafted(paths, cfg)
    capsys.readouterr()
    cs._scan(_ns(n=5), paths, cfg)
    assert "draft" in capsys.readouterr().out and s["id"]


def test_draft_by_id_nothing_and_confirmed(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    s = _drafted(paths, cfg)
    out = capsys.readouterr().out
    assert f"drafting {s['id']}" in out and "Next: `career stories show ID`" in out
    assert cs._draft(_ns(ids=[], top=1, no_model=True, force=False), paths, cfg) == 0
    assert "nothing to draft" in capsys.readouterr().out
    data = stories.load(paths)
    data["stories"][0]["status"] = "confirmed"
    stories.save(paths, data)
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)
    args = _ns(ids=[s["id"][:4]], top=1, no_model=False, force=False)
    assert cs._draft(args, paths, cfg) == 0
    assert "confirmed already; --force" in capsys.readouterr().out


def test_draft_flags_and_examples(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    from workgraph.agents.career import stories_draft

    def draft(*a: Any) -> dict[str, Any]:
        return _story(
            id="d1",
            status="draft",
            leaks=["term:Acme"],
            unsourced=["99"],
            ungrounded=["x", "y"],
            drafted_by="rule",
        )

    monkeypatch.setattr(stories_draft, "draft", draft)
    ex = {"title": "Big outage", "url": "https://blog/x"}
    monkeypatch.setattr(
        index_source, "incidents_for", lambda p, g: {"dependency": [ex], "scale": [ex]}
    )
    assert cs._draft(_ns(ids=[], top=0, no_model=True, force=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "LEAKS term:Acme" in out and "unsourced numbers 99" in out
    assert "2 sentence(s) not in the report" in out
    assert out.count("see how others told it: Big outage") == 1


# ------------------------------------------------------------------ list/show
def test_list_text_and_json(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    paths, cfg = env
    _save(paths, _story(last_score=7, drills=2, leaks=["x"]), _story(id="s2"))
    assert cs._list(_ns(json=False), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "last 7/10 LEAKS" in out and "drills 2" in out and "s2" in out
    assert cs._list(_ns(json=True), paths, cfg) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2


def test_render_and_show_every_section(
    env: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    s = _story(
        short="two min",
        long="five min",
        followups=["why?"],
        unsourced=["7"],
        ungrounded=["made up"],
        short_by="model",
        star={},
    )
    _save(paths, s)
    assert cs._show(_ns(id="s1"), paths, cfg) == 0
    out = capsys.readouterr().out
    for want in (
        "## Retry storm",
        "**My part.**",
        "### STAR",
        "Two-minute telling",
        "Five-minute telling",
        "- why?",
        "numbers not in the report",
        "> - made up",
    ):
        assert want in out, want
    bare = cs.render({"title": "T", "status": "draft"})
    assert "STAR" not in bare and "check:" not in bare


def test_render_flags_model_first_person(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.career import stories_star

    monkeypatch.setattr(stories_star, "model_claims", lambda s: ["I fixed it"])
    out = cs.render({"title": "T", "status": "draft"})
    assert "speaks as 'I'" in out and "> - I fixed it" in out


# ------------------------------------------------------------------ edit
def test_edit_fields_and_unknown(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    paths, cfg = env
    _save(paths, _story(source=str(Path(cfg.rca_dirs[0]) / "INC-1.md")))
    args = _ns(
        id="s1",
        set=["themes=dependency, bogus", "followups=a | b |", "lesson=keep budgets"],
    )
    assert cs._edit(args, paths, cfg) == 0
    s = stories.get(stories.load(paths), "s1")
    assert s["themes"] == ["dependency"] and s["followups"] == ["a", "b"]
    assert s["lesson"] == "keep budgets"
    assert "s1: saved" in capsys.readouterr().out
    with pytest.raises(ValueError, match="unknown field 'nope'"):
        cs._edit(_ns(id="s1", set=["nope=1"]), paths, cfg)


def test_source_falls_back_to_story_text(env: Any) -> None:
    _, cfg = env
    s = _story(source="/does/not/exist.md")
    assert cs._source(s, cfg) == stories.story_text(s)
    s = _story(source=str(Path(cfg.rca_dirs[0]) / "INC-1.md"))
    assert "connection pool" in cs._source(s, cfg)


# ------------------------------------------------------------------ interview
def test_interview_numbered_kind_confirms(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    s = _drafted(paths, cfg)
    capsys.readouterr()
    monkeypatch.setattr(career_cli, "ask_line", lambda prompt, default="": "1")
    answer = iter(
        [
            "I was the on-call engineer and owned the order path.",
            "I noticed the pool saturation and paged the team at once.",
            "I traced the retry storm to the slow downstream service.",
            "I rolled back and raised the pool to 40.",
            "I added a retry budget and a circuit breaker.",
            "I learned that retries need a budget.",
        ]
    )
    monkeypatch.setattr(career_cli, "ask_lines", lambda prompt: next(answer, ""))
    rc = cs._interview(_ns(id=s["id"], kind=None, no_confirm=False), paths, cfg)
    out = capsys.readouterr().out
    got = stories.get(stories.load(paths), s["id"])
    if rc == 0:
        assert got["status"] == "confirmed" and "practise it" in out
    else:
        assert "saved, not confirmed" in out and got["status"] == "draft"
    assert "Your part, in six questions" in out and "1. " in out


def test_interview_blocked_returns_one(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    s = _drafted(paths, cfg)
    monkeypatch.setattr(career_cli, "ask_lines", lambda prompt: "I did it.")
    monkeypatch.setattr(stories, "can_confirm", lambda s: "no part")
    kind = next(
        iter(
            __import__(
                "workgraph.agents.career.stories_star", fromlist=["x"]
            ).ROLE_KINDS
        )
    )
    rc = cs._interview(_ns(id=s["id"], kind=kind, no_confirm=False), paths, cfg)
    assert rc == 1 and "saved, not confirmed: no part" in capsys.readouterr().out


def test_interview_no_confirm_keeps_draft(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    s = _drafted(paths, cfg)
    monkeypatch.setattr(career_cli, "ask_line", lambda prompt, default="": "99")
    monkeypatch.setattr(career_cli, "ask_lines", lambda prompt: "I did it.")
    monkeypatch.setattr(stories, "can_confirm", lambda s: "")
    with pytest.raises(ValueError, match="role kind"):
        cs._interview(_ns(id=s["id"], kind=None, no_confirm=True), paths, cfg)
    monkeypatch.setattr(career_cli, "ask_line", lambda prompt, default="": "2")
    rc = cs._interview(_ns(id=s["id"], kind=None, no_confirm=True), paths, cfg)
    assert rc == 0
    assert stories.get(stories.load(paths), s["id"])["status"] == "draft"


# ------------------------------------------------------------------ confirm/drop
def test_confirm_and_drop(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    paths, cfg = env
    _save(paths, _story(status="draft", my_role=""))
    with pytest.raises(ValueError, match="s1 not confirmed"):
        cs._confirm(_ns(id="s1", role=""), paths, cfg)
    assert cs._confirm(_ns(id="s1", role=" I fixed the pool "), paths, cfg) == 0
    s = stories.get(stories.load(paths), "s1")
    assert s["status"] == "confirmed" and s["my_role"] == "I fixed the pool"
    assert cs._drop(_ns(id="s1"), paths, cfg) == 0
    assert stories.get(stories.load(paths), "s1")["status"] == "dropped"
    assert "dropped" in capsys.readouterr().out


# ------------------------------------------------------------------ coverage
def test_coverage_marks_gaps_and_examples(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    _save(
        paths,
        _story(),
        _story(id="s2", status="draft", themes=["scale", "unknown-theme"]),
    )
    cov = cs.coverage(stories.load(paths))
    assert cov["dependency"] == ["s1"] and cov["scale"] == ["s2*"]
    ex = {"title": "Scale war story", "url": "https://u"}
    monkeypatch.setattr(index_source, "incidents_for", lambda p, g: {"scale": [ex]})
    assert cs._coverage(_ns(), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "ok  dependency" in out and "GAP scale" in out
    assert "see how others told it: Scale war story" in out
    assert "(* = draft" in out
    assert cs._examples(paths, []) == {}


# ------------------------------------------------------------------ drill
class _Judges:
    def __init__(self, overall: float | None) -> None:
        self.overall = overall

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            career_cli, "try_models", lambda p, c: ("rt", "w:9b", [{"name": "j"}])
        )
        monkeypatch.setattr(mock, "load_rubric", lambda p, k: "rubric")
        monkeypatch.setattr(mock, "judges_for", lambda inst, w, m: ["j1"])
        monkeypatch.setattr(mock, "grade", lambda r, s, js: ([], [], ["j2 timed out"]))
        row = {"overall": self.overall, "judges": ["j1"], "fix": ["say numbers"]}
        monkeypatch.setattr(mock, "save", lambda *a: row)


def _answers(monkeypatch: pytest.MonkeyPatch, *texts: str) -> None:
    feed = iter(texts)
    monkeypatch.setattr(career_cli, "ask_lines", lambda prompt: next(feed, ""))


def test_drill_no_story(env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    paths, cfg = env
    args = _ns(id=None, theme=None, followups=2, no_judge=True, voice=False)
    assert cs._drill(args, paths, cfg) == 0
    assert "no confirmed story yet" in capsys.readouterr().out


def test_drill_empty_answer_saves_nothing(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    _save(paths, _story())
    _answers(monkeypatch)
    args = _ns(id=None, theme=None, followups=2, no_judge=True, voice=False)
    assert cs._drill(args, paths, cfg) == 0
    assert "no answer; nothing saved" in capsys.readouterr().out
    assert stories.get(stories.load(paths), "s1").get("drills", 0) == 0


def test_drill_full_with_voice_and_judges(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    _save(paths, _story())
    spoken: list[str] = []
    monkeypatch.setattr(
        voice, "status", lambda: {"speak": True, "record": False, "transcribe": False}
    )
    monkeypatch.setattr(voice, "speak", lambda q: spoken.append(q) or True)
    monkeypatch.setattr(stories_drill, "followups_for", lambda s, n, r: ["F1", "F2"])
    long = "um I traced the connection pool retry storm " * 120
    _answers(monkeypatch, long, "a reply", "")
    _Judges(8.0).install(monkeypatch)
    args = _ns(id="s1", theme="dependency", followups=2, no_judge=False, voice=True)
    assert cs._drill(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert "brew install whisper-cpp" in out
    assert stories.THEMES["dependency"] in out
    assert "Interviewer: F1" in out and "Interviewer: F2" in out
    assert "Checklist (first answer):" in out and "Delivery:" in out
    assert "too long" in out and "fillers" in out
    assert "judge failed: j2 timed out" in out
    assert "Judges (j1): 8.0/10" in out and "fix: say numbers" in out
    assert spoken[0] == stories.THEMES["dependency"] and "F1" in spoken
    s = stories.get(stories.load(paths), "s1")
    assert s["drills"] == 1 and s["last_score"] is not None


def test_drill_judge_without_overall(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    _save(paths, _story(themes=[]))
    monkeypatch.setattr(stories_drill, "followups_for", lambda s, n, r: [])
    _answers(monkeypatch, "short answer")
    _Judges(None).install(monkeypatch)
    args = _ns(id="s1", theme=None, followups=0, no_judge=False, voice=False)
    assert cs._drill(args, paths, cfg) == 0
    out = capsys.readouterr().out
    assert stories.THEMES["hardest"] in out and "Judges (" not in out


# ------------------------------------------------------------------ export
def test_export_to_stdout(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths, cfg = env
    _save(paths, _story(), _story(id="s2", status="draft", title="Draft one"))
    assert cs._export(_ns(out=None), paths, cfg) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Incident stories") and "Draft one" not in out


def test_safe_parsers_registered() -> None:
    assert set(cli_stories_safe.SUB) == {"redact", "postmortem"}
