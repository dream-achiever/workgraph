# SPDX-License-Identifier: Apache-2.0
"""Feature log -> health issues, stalls, local-model triage, rule fixes
(ADR-0098)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph import featurelog
from workgraph.agents import officequeue
from workgraph.agents.context import HubPaths
from workgraph.agents.health import autofix, feature_events, fixes, triage

NOW = dt.datetime.now()


def _write(*rows: dict[str, Any]) -> None:
    folder = featurelog.log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{NOW.date().isoformat()}.jsonl").open("a") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def _at(minutes_ago: float) -> str:
    return (NOW - dt.timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def _paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def _fail_in_job(job: str = "study") -> None:
    with (
        pytest.raises(KeyError),
        featurelog.span(job),
        featurelog.span("agents.study.generate"),
        featurelog.span("notes-search"),
    ):
        raise KeyError("chunk 17 missing")


def test_a_nested_failure_in_a_job_becomes_one_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(featurelog.JOB_ENV, "study")
    _fail_in_job()
    _fail_in_job()  # same failure twice: one issue, count 2
    found = feature_events.found(_paths(tmp_path), NOW.date())
    mine = [f for f in found if "notes-search" in f.text]
    assert len(mine) == 1
    f = mine[0]
    assert f.feature == "study" and f.name == "feature-error"
    assert f.text.startswith("agents.study.generate/notes-search: KeyError")
    assert f.count == 2 and f.sig.startswith("featurelog ")
    assert "test_agents_health_feature_log.py:" in f.where
    nodes = {n.path: n for n in feature_events.tree(
        feature_events.load(_paths(tmp_path), NOW.date()), NOW)}  # fmt: skip
    assert nodes["study"].failed == 2  # the parent failed through its child
    assert (
        len(
            feature_events.failures(
                feature_events.load(_paths(tmp_path), NOW.date()), NOW
            )
        )
        == 2
    )  # counted once per run


def test_different_commands_with_one_cause_get_their_own_issue_ids(
    tmp_path: Path,
) -> None:
    """Two hand-run commands that both exit 1 with no reason share the cause
    name, but are two issues: one fixed must not stay "reopened" because the
    other failed again (before: both ids were ``featurelog h``, the
    fingerprint's hex taken out by ``normalise``)."""
    rows = []
    for i, path in enumerate(("agents.lint", "agents.work.status")):
        span = f"s{i}"
        rows += [
            {"v": 1, "at": _at(5), "ev": "start", "path": path, "span": span,
             "parent": "", "run": span, "job": "", "pid": 1},
            {"v": 1, "at": _at(4), "ev": "end", "path": path, "span": span,
             "parent": "", "run": span, "job": "", "pid": 1, "secs": 1.0,
             "outcome": "exit:1", "kind": "exit:1",
             "fp": featurelog.fingerprint(path, "exit:1", "")},
        ]  # fmt: skip
    _write(*rows)
    found = [
        f for f in feature_events.found(_paths(tmp_path), NOW.date())
        if f.text.split(":", 1)[0] in ("agents.lint", "agents.work.status")
    ]  # fmt: skip
    assert len(found) == 2
    assert found[0].name == found[1].name  # one cause name ...
    assert found[0].id != found[1].id  # ... two issues
    again = feature_events.found(_paths(tmp_path), NOW.date())
    assert {f.id for f in found} <= {f.id for f in again}  # stable across reads


def test_job_exit_codes_and_timeouts_are_left_to_the_run_history(
    tmp_path: Path,
) -> None:
    _write(
        {"v": 1, "at": _at(5), "ev": "end", "path": "study-sites", "job":
         "study-sites", "outcome": "timeout", "kind": "timeout", "fp": "aa"},
        {"v": 1, "at": _at(5), "ev": "end", "path": "study-sites/agents.study",
         "job": "study-sites", "outcome": "exit:1", "kind": "exit:1", "fp": "bb"},
    )  # fmt: skip
    assert feature_events.found(_paths(tmp_path), NOW.date()) == []


def test_a_run_killed_mid_way_is_a_stall_at_its_innermost_open_span(
    tmp_path: Path,
) -> None:
    base = {"v": 1, "ev": "start", "run": "r1", "job": "study", "pid": 999999}
    _write(
        base | {"at": _at(90), "path": "study", "span": "r1"},
        base | {"at": _at(89), "path": "study/agents.study.generate", "span": "s2"},
        base | {"at": _at(88), "path": "study/agents.study.generate/notes-search",
                "span": "s3"},
        base | {"at": _at(88), "path": "study/agents.study.generate/other",
                "span": "s4"},
        {"v": 1, "at": _at(87), "ev": "end", "span": "s4", "outcome": "ok",
         "path": "study/agents.study.generate/other", "secs": 1.0},
    )  # fmt: skip
    events = feature_events.load(_paths(tmp_path), NOW.date())
    st = feature_events.stalls(events, NOW, alive=lambda pid: False)
    assert [s["path"] for s in st] == ["study/agents.study.generate/notes-search"]
    assert feature_events.stalls(events, NOW, alive=lambda pid: True) == []
    found = feature_events.found(_paths(tmp_path), NOW.date())
    assert [f.name for f in found] == ["feature-stalled"]


def test_a_server_ended_by_its_client_is_not_a_stall(tmp_path: Path) -> None:
    base = {"v": 1, "pid": 999999, "job": ""}
    _write(
        base | {"at": _at(90), "ev": "start", "path": "agents.mcp.wrap",
                "span": "w1", "run": "w1"},
        base | {"at": _at(90), "ev": "serve", "path": "agents.mcp.wrap",
                "span": "w1", "run": "w1"},
        base | {"at": _at(90), "ev": "start", "path": "mcp", "span": "m1",
                "run": "m1"},
    )  # fmt: skip
    events = feature_events.load(_paths(tmp_path), NOW.date())
    st = feature_events.stalls(events, NOW, alive=lambda pid: False)
    assert [s["path"] for s in st] == ["mcp"]  # only the unmarked one


def test_tree_counts_runs_failures_and_parents(tmp_path: Path) -> None:
    with featurelog.span("leads"):
        with featurelog.span("source"):
            featurelog.problem("source-error", "HTTP 500")
        with pytest.raises(OSError), featurelog.span("source"):
            raise OSError("reset")
    nodes = {n.path: n for n in feature_events.tree(
        feature_events.load(_paths(tmp_path), NOW.date()), NOW)}  # fmt: skip
    src = nodes["leads/source"]
    assert (src.runs, src.ok, src.failed, src.problems) == (2, 1, 1, 1)
    assert src.last_error["kind"] == "OSError"
    text = feature_events.render_tree(list(nodes.values()))
    assert "leads" in text and "  source" in text


def test_a_known_message_is_named_by_the_remedies_table(tmp_path: Path) -> None:
    with pytest.raises(OSError), featurelog.span("writer"):
        raise OSError("connect to 127.0.0.1:11434 refused")
    (f,) = feature_events.found(_paths(tmp_path), NOW.date())
    assert f.name == "local-model-runtime-down" and f.feature == "commands"
    assert "Start it" in f.advice


def test_autofix_runs_an_allow_listed_repair_once_a_day(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with pytest.raises(OSError), featurelog.span("writer"):
        raise OSError("connect to 127.0.0.1:11434 refused")
    ran: list[list[str]] = []

    def runner(argv: list[str]) -> int:
        ran.append(argv)
        return 0

    done = autofix.run(paths, NOW, runner=runner, ask=lambda *a: {})
    assert [f.kind for f in done] == ["repair"] and done[0].held
    from workgraph.agents.schedule import remedies

    # how this Mac starts Ollama (LaunchAgent, app or `ollama serve`), 2026-12-22
    assert ran == [remedies.start_ollama_argv()]
    assert autofix.run(paths, NOW, runner=runner, ask=lambda *a: {}) == []
    assert len(ran) == 1  # once a day per failure
    assert "nothing to undo" in fixes.undo(paths, done[0].id)


def test_autofix_queues_a_transient_failure_to_run_again_and_undo_drops_it(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    s = featurelog.command(object(), ["agents", "study", "generate"])
    s.name = s.path = "agents.study.generate"
    with pytest.raises(OSError), s, featurelog.span("refs"):
        raise OSError("HTTP Error 429: Too Many Requests")
    done = autofix.run(paths, NOW, ask=lambda *a: {})
    assert [f.kind for f in done] == ["requeue-command"]
    (item,) = officequeue.items(paths)
    assert item["argv"] == ["workgraph", "agents", "study", "generate"]
    assert done[0].undo == f"workgraph agents office drop {item['id']}"
    fixes.undo(paths, done[0].id)
    assert officequeue.items(paths) == []


def test_autofix_never_queues_a_command_the_office_queue_refuses(
    tmp_path: Path,
) -> None:
    s = featurelog.command(object(), ["agents", "sync"])
    s.ctx["argv"] = "workgraph agents sync"
    with pytest.raises(OSError), s:
        raise OSError("Connection reset by peer")
    assert autofix.run(_paths(tmp_path), NOW, ask=lambda *a: {}) == []


def test_unknown_failure_is_triaged_once_by_a_local_model(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with pytest.raises(TypeError), featurelog.span("cards"):
        raise TypeError("unsupported operand type(s) for +: 'int' and 'str'")
    asked: list[list[str]] = []

    def ask(system: str, user: str, names: list[str]) -> dict[str, Any]:
        asked.append(names)
        assert "TypeError" in user and "network" in names and "code-bug" in names
        return {"name": "code-bug", "why": "adds a str to an int", "model": "m"}

    assert autofix.run(paths, NOW, ask=ask) == []  # a code bug: no change
    autofix.run(paths, NOW, ask=ask)
    assert len(asked) == 1  # saved per fingerprint, asked once
    (f,) = feature_events.found(paths, NOW.date())
    assert f.name == "code-bug" and "local model: adds a str" in f.advice


def test_triage_ignores_an_answer_off_the_list(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    e = {"fp": "abcd1234", "path": "x", "kind": "E", "msg": "m"}
    new = triage.run(paths, [e], NOW, ask=lambda *a: {"name": "rm -rf", "why": ""})
    assert new == {} and triage.load(paths) == {}


def test_triage_asks_nothing_without_a_local_model(tmp_path: Path) -> None:
    e = {"fp": "abcd1234", "path": "x", "kind": "E", "msg": "m"}
    assert triage.run(_paths(tmp_path), [e], NOW) == {}  # no runtime in tests


def test_runner_step_nests_under_its_job_and_logs_a_timeout(tmp_path: Path) -> None:
    from workgraph.agents.schedule import runner

    log = tmp_path / "jobs" / "study-sites.log"
    res = runner.run_step(["sh", "-c", "echo feature=$WORKGRAPH_FEATURE"], 30, log)
    assert "feature=study-sites" in log.read_text() and res.exit == 0
    runner.run_step(["sh", "-c", "sleep 5"], 1, log)
    ev = feature_events.load(_paths(tmp_path), NOW.date())
    (t,) = [e for e in ev if e.get("outcome") == "timeout"]
    assert t["job"] == "study-sites" and "sleep 5" in t["msg"]
