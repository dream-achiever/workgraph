# SPDX-License-Identifier: Apache-2.0
"""ADR-0084: the served leads board, the "I applied" button and résumé choice."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import board, resumes, runner, serve
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import write_obj

NOW = dt.datetime(2026, 11, 24, 20, 0, tzinfo=dt.UTC)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def lead(i: str, title: str, text: str = "", **kw: Any) -> Lead:
    return Lead(
        source="t",
        label="Test",
        url=f"https://example.com/j/{i}",
        title=title,
        company=f"Co{i}",
        text=text,
        id=i,
        night="fit",
        **kw,
    )


def write_resume(tmp: Path, name: str, text: str) -> resumes.Resume:
    f = tmp / f"{name}.md"
    f.write_text(text, encoding="utf-8")
    return resumes.Resume(name, str(f))


@pytest.fixture
def two(tmp_path: Path) -> list[resumes.Resume]:
    general = write_resume(
        tmp_path, "general", "Java Python Kafka Redis AWS Docker microservices RAG"
    )
    evalr = write_resume(
        tmp_path,
        "interviewer",
        "Java Python Technical Interviewing Candidate Evaluation Coding Assessments",
    )
    evalr.fits = ["evaluation", "evaluator", "interviewer", "ai trainer"]
    return [general, evalr]


def terms_of(rs: list[resumes.Resume], vocab: list[str]) -> dict[str, list[str]]:
    return {r.name: resumes.terms_for(r, vocab) for r in rs}


# ------------------------------------------------------------------ résumés


def test_label_reads_patterns() -> None:
    assert resumes.label("postgres(ql)?") == "postgres"
    assert resumes.label("kubernetes|\\bk8s\\b") == "kubernetes"
    assert resumes.label("rest(ful)? apis?") == "rest api"
    assert resumes.label("event[- ]driven") == "event-driven"
    assert resumes.label("c\\+\\+") == "c++"
    assert resumes.label("spring ?boot") == "spring boot"


def test_backend_post_gets_the_general_resume(two: list[resumes.Resume]) -> None:
    vocab = board.vocab(lcfg.LeadsConfig())
    x = lead("1", "Backend Engineer (Kafka)", "Python, Kafka, Redis and Go on AWS")
    s = resumes.suggest(x, two, terms_of(two, vocab), vocab)
    assert s is not None and s.name == "general"
    assert {"kafka", "redis", "aws", "python"} <= set(s.matched)
    assert "go" in s.missing or "golang" in s.missing
    assert s.others[0][0] == "interviewer"


def test_evaluation_post_gets_the_interviewer_resume(
    two: list[resumes.Resume],
) -> None:
    vocab = board.vocab(lcfg.LeadsConfig())
    x = lead("2", "AI Trainer - Python code evaluation", "Review model code in Python")
    s = resumes.suggest(x, two, terms_of(two, vocab), vocab)
    assert s is not None and s.name == "interviewer"
    assert "ai trainer" in s.fits and "evaluation" in s.fits


def test_tie_goes_to_the_first_resume(two: list[resumes.Resume]) -> None:
    vocab = board.vocab(lcfg.LeadsConfig())
    x = lead("3", "Writer", "nothing technical")
    s = resumes.suggest(x, two, terms_of(two, vocab), vocab)
    assert s is not None and s.name == "general" and s.score == 0
    assert resumes.suggest(x, [], {}, vocab) is None


def test_terms_cache_follows_the_file(tmp_path: Path) -> None:
    r = write_resume(tmp_path, "cv", "Python")
    cache = tmp_path / "terms.json"
    vocab = ["python", "kafka"]
    assert resumes.terms_for(r, vocab, cache) == ["python"]
    assert "Python" not in cache.read_text()  # only terms are kept, not text
    f = r.file()
    f.write_text("Python Kafka", encoding="utf-8")
    os.utime(f, ns=(f.stat().st_mtime_ns + 10**9, f.stat().st_mtime_ns + 10**9))
    assert resumes.terms_for(r, vocab, cache) == ["python", "kafka"]
    missing = resumes.Resume("gone", str(tmp_path / "nope.pdf"))
    assert resumes.terms_for(missing, vocab, cache) == []


def test_config_keeps_resumes_port_and_profile(
    paths: HubPaths, two: list[resumes.Resume]
) -> None:
    cfg = lcfg.LeadsConfig(port=50123, chrome_profile="me@example.com", resumes=two)
    lcfg.save(paths, cfg)
    back = lcfg.load(paths)
    assert back.port == 50123 and back.chrome_profile == "me@example.com"
    assert [r.name for r in back.resumes] == ["general", "interviewer"]
    assert back.resumes[1].fits == two[1].fits
    with pytest.raises(ValueError, match="own name"):
        lcfg.LeadsConfig(resumes=[two[0], two[0]]).validate()
    with pytest.raises(ValueError, match="port"):
        lcfg.LeadsConfig(port=80).validate()


# -------------------------------------------------------------------- board


def save_day(paths: HubPaths, day: str, leads: list[Lead], new: list[str]) -> None:
    write_obj(
        runner.day_path(paths, dt.date.fromisoformat(day)),
        {
            "day": day,
            "generated": f"{day}T19:30:00",
            "new_ids": new,
            "leads": [x.to_json() for x in leads],
        },
    )


@pytest.fixture
def seeded(paths: HubPaths, two: list[resumes.Resume]) -> lcfg.LeadsConfig:
    cfg = lcfg.LeadsConfig(tz="Asia/Kolkata", resumes=two)
    lcfg.save(paths, cfg)
    save_day(paths, "2026-11-23", [lead("old", "Python dev", "kafka")], ["old"])
    save_day(
        paths,
        "2026-11-24",
        [
            lead("a", "Backend Engineer", "Kafka Redis"),
            lead("b", "AI Trainer evaluation", "python"),
            lead("c", "Kept, not new"),
        ],
        ["a", "b"],
    )
    return cfg


def test_board_sections_and_suggestions(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    b = board.build(paths, seeded, NOW)
    assert b.day == "2026-11-24" and b.today == "2026-11-25"  # IST is past midnight
    assert [c.lead.id for c in b.new] == ["a", "b"]
    assert [c.lead.id for c in b.earlier] == ["old"]
    names = {c.lead.id: c.suggestion.name for c in b.new if c.suggestion}
    assert names == {"a": "general", "b": "interviewer"}
    page = board.render(b, seeded, "tok")
    assert "not today" in page and "Apply with <b>interviewer</b>" in page
    assert 'name="board-token" content="tok"' in page


def test_buttons_redraw_the_board_in_place_not_a_reload(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    """A click keeps open sections and the scroll position: the page swaps
    only <main id="board"> and never reloads after an action or a check."""
    page = board.render(board.build(paths, seeded, NOW), seeded, "tok")
    assert '<main id="board">' in page and page.count("</main>") == 1
    js = board._JS
    assert "await refresh()" in js and "window.scrollTo(0,y)" in js
    assert "location.reload();else" not in js
    assert "s.stamp!==STAMP)location.reload()" not in js


def test_not_for_me_hides_only_that_job(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    serve.act(paths, "skip", {"id": "a"})
    serve.act(paths, "skip", {"id": "a"})
    b = board.build(paths, seeded, NOW)
    assert [c.lead.id for c in b.new] == ["b"]
    assert [c.lead.id for c in b.earlier] == ["old"]
    assert [c.lead.id for c in b.skipped] == ["a"]
    page = board.render(b, seeded, "t")
    assert '<details class="skipped">' in page and 'data-act="unskip"' in page
    assert serve.act(paths, "unskip", {"id": "a"}) == {"ok": True, "removed": 2}
    b = board.build(paths, seeded, NOW)
    assert [c.lead.id for c in b.new] == ["a", "b"] and b.skipped == []
    assert 'details class="skipped"' not in board.render(b, seeded, "t")
    assert serve.act(paths, "unskip", {"id": "a"})["removed"] == 0


def test_a_job_voted_up_again_shows_again(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    runner.vote(paths, "a", up=False)
    assert runner.rejected_ids(paths) == {"a"}
    runner.vote(paths, "a", up=True)
    assert runner.rejected_ids(paths) == set()
    assert [c.lead.id for c in board.build(paths, seeded, NOW).new] == ["a", "b"]


def test_a_click_after_a_server_restart_retries_with_the_new_token() -> None:
    js = board._JS
    assert "r.status===403&&!again" in js and "return post(path,body,true)" in js
    assert "TOKEN=t.content" in js


def test_applied_moves_the_card_and_undo_brings_it_back(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    serve.act(paths, "applied", {"id": "a", "resume": "general"})
    b = board.build(paths, seeded, NOW)
    assert [c.lead.id for c in b.new] == ["b"]
    assert [c.lead.id for c in b.applied] == ["a"]
    job = b.applied[0].job or {}
    assert job["stage"] == "applied" and job["resume"] == "general"
    assert job["due"] and job["next_action"] == "follow up"
    assert "with general" in board.render(b, seeded, "t")
    serve.act(paths, "applied", {"id": "a", "resume": "general"})  # twice: one job
    assert len(pipeline.load(paths)["jobs"]) == 1
    serve.act(paths, "undo", {"id": "a"})
    b = board.build(paths, seeded, NOW)
    assert [c.lead.id for c in b.new] == ["a", "b"] and not b.applied


def test_promoted_lead_moves_to_applied_and_later_stages_stay(
    paths: HubPaths, seeded: lcfg.LeadsConfig
) -> None:
    pipeline.add(paths, title="T", company="C", url="u", lead_id="a")
    job = pipeline.mark_applied(
        paths, lead_id="a", title="T", company="C", url="u", source="t"
    )
    assert job["stage"] == "applied"
    pipeline.move(paths, job["id"], "screen")
    job = pipeline.mark_applied(
        paths, lead_id="a", title="T", company="C", url="u", source="t"
    )
    assert job["stage"] == "screen"
    assert pipeline.unmark_applied(paths, "a") is None


def test_skip_hides_a_lead(paths: HubPaths, seeded: lcfg.LeadsConfig) -> None:
    serve.act(paths, "skip", {"id": "b"})
    assert [c.lead.id for c in board.build(paths, seeded, NOW).new] == ["a"]


def test_act_refuses_unknown_things(paths: HubPaths, seeded: lcfg.LeadsConfig) -> None:
    with pytest.raises(ValueError, match="no lead"):
        serve.act(paths, "applied", {"id": "zz"})
    with pytest.raises(ValueError, match="no résumé named"):
        serve.act(paths, "applied", {"id": "a", "resume": "other"})
    with pytest.raises(ValueError, match="no résumé file"):
        serve.act(paths, "reveal", {"id": "a", "resume": "/etc/passwd"})
    with pytest.raises(ValueError, match="unknown action"):
        serve.act(paths, "delete", {"id": "a"})
    with pytest.raises(ValueError, match="no lead id"):
        serve.act(paths, "applied", {})


def test_empty_board(paths: HubPaths) -> None:
    cfg = lcfg.LeadsConfig()
    b = board.build(paths, cfg, NOW)
    assert not b.day and "No runs yet" in board.render(b, cfg, "t")
    assert json.loads(board.state(b))["new"] == 0


# ------------------------------------------------------------------- server


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live(paths: HubPaths, seeded: lcfg.LeadsConfig) -> Iterator[str]:
    port = free_port()
    server = serve.make_server(paths, port)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def call(
    url: str, body: dict[str, Any] | None = None, **headers: str
) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read().decode()


def test_server_page_buttons_and_guards(live: str, paths: HubPaths) -> None:
    code, page = call(live + "/")
    assert code == 200 and "Backend Engineer" in page
    m = re.search(r'name="board-token" content="([^"]+)"', page)
    assert m
    token = m.group(1)
    code, state = call(live + "/api/state")
    assert code == 200 and json.loads(state)["new"] == 2
    assert call(live + "/api/applied", {"id": "a"})[0] == 403  # no token
    assert call(live + "/api/applied", {"id": "a"}, **{"X-Board-Token": "x"})[0] == 403
    evil = {"X-Board-Token": token, "Origin": "https://evil.example"}
    assert call(live + "/api/applied", {"id": "a"}, **evil)[0] == 403
    assert call(live + "/", Host="attacker.example:80")[0] == 403
    ok = {"X-Board-Token": token, "Origin": live}
    code, out = call(live + "/api/applied", {"id": "a", "resume": "general"}, **ok)
    assert code == 200 and json.loads(out)["stage"] == "applied"
    code, out = call(live + "/api/applied", {"id": "nope"}, **ok)
    assert code == 400 and "no lead" in json.loads(out)["error"]
    assert pipeline.by_lead(paths)["a"]["resume"] == "general"


# ------------------------------------------------------------------ browser


def test_chrome_profile_by_email_and_open_command(tmp_path: Path) -> None:
    state = tmp_path / serve.CHROME_STATE
    state.parent.mkdir(parents=True)
    state.write_text(
        json.dumps(
            {
                "profile": {
                    "info_cache": {
                        "Default": {"name": "Me", "user_name": "me@example.com"},
                        "Profile 3": {"name": "Work", "user_name": "w@example.com"},
                    }
                }
            }
        )
    )
    assert serve.chrome_profile_dir(tmp_path, "ME@example.com") == "Default"
    assert serve.chrome_profile_dir(tmp_path, "Profile 3") == "Profile 3"
    assert serve.chrome_profile_dir(tmp_path, "") == ""
    with pytest.raises(ValueError, match="known: Default"):
        serve.chrome_profile_dir(tmp_path, "x@example.com")
    cfg = lcfg.LeadsConfig(port=50000, chrome_profile="w@example.com")
    cmd = serve.open_command(tmp_path, cfg)
    assert cmd[:3] == ["/usr/bin/open", "-na", "Google Chrome"]
    assert "--profile-directory=Profile 3" in cmd and cmd[-1] == serve.url(cfg)
    assert serve.open_command(tmp_path, lcfg.LeadsConfig()) == [
        "/usr/bin/open",
        "http://127.0.0.1:47615/",
    ]
