# SPDX-License-Identifier: Apache-2.0
"""The feature log (ADR-0098): spans, outcomes, nesting, safety."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph import featurelog


def _events(folder: Path | None = None) -> list[dict[str, Any]]:
    folder = folder or featurelog.log_dir()
    out: list[dict[str, Any]] = []
    for f in sorted(folder.glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return out


def _ends() -> list[dict[str, Any]]:
    return [e for e in _events() if e["ev"] == "end"]


def test_ok_span_writes_start_and_end_with_time() -> None:
    with featurelog.span("crawl", site="example.org"):
        pass
    ev = _events()
    assert [e["ev"] for e in ev] == ["start", "end"]
    assert ev[1]["outcome"] == "ok" and ev[1]["path"] == "crawl"
    assert isinstance(ev[1]["secs"], float)
    assert ev[1]["ctx"] == {"site": "example.org"}
    assert ev[0]["span"] == ev[1]["span"]


def test_nested_spans_build_the_path_and_restore_the_env() -> None:
    with featurelog.span("study"):
        with featurelog.span("sites"), featurelog.span("audit"):
            assert os.environ[featurelog.FEATURE_ENV] == "study/sites/audit"
        assert featurelog.current_path() == "study"
    assert featurelog.FEATURE_ENV not in os.environ
    assert featurelog.RUN_ENV not in os.environ
    paths = [e["path"] for e in _ends()]
    assert paths == ["study/sites/audit", "study/sites", "study"]
    runs = {e["run"] for e in _events()}
    assert len(runs) == 1  # one run id for the whole tree
    ends = {e["path"]: e for e in _ends()}
    assert ends["study"]["parent"] == ""
    assert ends["study/sites"]["parent"] == ends["study"]["span"]


def test_exception_is_logged_with_location_and_reraised() -> None:
    from workgraph.agents.schedule import deadline

    with pytest.raises(ValueError), featurelog.span("step"):
        deadline.stamp("not a number")  # type: ignore[arg-type]
    end = _ends()[0]
    assert end["outcome"] == "fail" and end["kind"] == "ValueError"
    assert end["where"].startswith("workgraph/agents/schedule/deadline.py:")
    assert len(end["fp"]) == 8


def test_same_failure_has_the_same_fingerprint_across_runs() -> None:
    for n in (3, 41):
        with pytest.raises(OSError), featurelog.span("fetch"):
            raise OSError(f"timed out after {n}s on 'https://x.org/{n}'")
    a, b = _ends()
    assert a["fp"] == b["fp"]


@pytest.mark.parametrize(
    ("code", "outcome"),
    [(0, "ok"), (None, "ok"), (75, "later"), (3, "review"), (2, "exit:2")],
)
def test_system_exit_codes(code: object, outcome: str) -> None:
    with pytest.raises(SystemExit), featurelog.span("cmd"):
        raise SystemExit(code)
    assert _ends()[0]["outcome"] == outcome


def test_exit_code_of_a_command_and_ctrl_c() -> None:
    with featurelog.span("cmd") as s:
        s.exit(1)
    with pytest.raises(KeyboardInterrupt), featurelog.span("cmd2"):
        raise KeyboardInterrupt
    one, two = _ends()
    assert one["outcome"] == "exit:1" and one["kind"] == "exit:1" and one["fp"]
    assert two["outcome"] == "stopped"


def test_problem_is_a_handled_failure_with_secrets_masked() -> None:
    with featurelog.span("leads"):
        featurelog.problem("source-error", "HTTP 401 token=abc123SECRET", source="x")
        try:
            json.loads("{")
        except ValueError as exc:
            featurelog.problem("", exc=exc)
    probs = [e for e in _events() if e["ev"] == "problem"]
    assert probs[0]["path"] == "leads" and probs[0]["kind"] == "source-error"
    assert "abc123SECRET" not in probs[0]["msg"] and "token=***" in probs[0]["msg"]
    assert probs[0]["ctx"] == {"source": "x"}
    assert probs[1]["kind"] == "JSONDecodeError"


def test_decorator_form() -> None:
    @featurelog.feature("build")
    def build(x: int) -> int:
        return x + 1

    assert build(1) == 2
    assert _ends()[0]["path"] == "build"


def test_day_cap_keeps_failures_only(monkeypatch: pytest.MonkeyPatch) -> None:
    with featurelog.span("a"):
        pass
    monkeypatch.setattr(featurelog, "MAX_DAY_BYTES", 0)
    with featurelog.span("b"):
        pass
    with pytest.raises(RuntimeError), featurelog.span("c"):
        raise RuntimeError("boom")
    assert [(e["path"], e["ev"]) for e in _events()] == [
        ("a", "start"),
        ("a", "end"),
        ("c", "end"),
    ]


def test_off_and_broken_folder_never_break_a_feature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(featurelog.OFF_ENV, "0")
    with featurelog.span("x"):
        pass
    assert _events() == []
    monkeypatch.delenv(featurelog.OFF_ENV)
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    monkeypatch.setenv(featurelog.DIR_ENV, str(blocker / "sub"))
    with featurelog.span("y"):
        featurelog.problem("k", "m")  # no exception from the log


def test_old_days_are_pruned(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = featurelog.log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "2000-01-01.jsonl").write_text("{}\n")
    monkeypatch.setattr(featurelog, "_pruned", False)
    with featurelog.span("x"):
        pass
    assert not (folder / "2000-01-01.jsonl").exists()


def test_a_child_process_nests_under_the_parent_span() -> None:
    code = (
        "from workgraph import featurelog\nwith featurelog.span('writer'):\n    pass\n"
    )
    with featurelog.span("tick"):
        subprocess.run([sys.executable, "-c", code], check=True, env=os.environ)
    ends = {e["path"]: e for e in _ends()}
    assert set(ends) == {"tick", "tick/writer"}
    assert ends["tick"]["run"] == ends["tick/writer"]["run"]


def test_command_words_come_from_the_parser_not_the_values() -> None:
    from workgraph.__main__ import build_parser

    p = build_parser()
    argv = ["agents", "health", "status", "study", "--days", "3"]
    assert featurelog.command_words(p, argv) == ["agents", "health", "status"]
    assert featurelog.command_words(p, ["--help"]) == []


def test_every_cli_command_is_a_feature_span() -> None:
    from workgraph.__main__ import main

    assert main(["agents", "health", "features"]) == 0
    end = next(e for e in _ends() if e["path"] == "agents.health.features")
    assert end["outcome"] == "ok"
    start = next(e for e in _events() if e["ev"] == "start")
    assert start["ctx"]["argv"] == "workgraph agents health features"


STAGES = {
    "workgraph.agents.study.runner": [
        "render_pack", "_finish", "reference_passages", "course_pick",
        "revisit_pick", "note_basics", "publish_pdfs", "side_files",
        "core_before_publish", "related_notes", "improve_step", "understand_step",
    ],
    "workgraph.agents.study.curriculum": ["next_concept"],
    "workgraph.agents.study.generate": ["build_pack"],
    "workgraph.agents.study.cli": [
        "_history_sync", "_refresh_notes", "_improve_in_background", "_show",
    ],
    "workgraph.agents.study.heal": ["stuck", "before_write"],
    "workgraph.agents.study.background": ["start"],
    "workgraph.agents.study.siteindex_run": ["run"],
    "workgraph.agents.study.siteindex_pageaudit": ["run"],
    "workgraph.agents.study.talks": ["run"],
    "workgraph.agents.career.coding.sync": ["_leetcode", "_atcoder", "_codeforces"],
    "workgraph.agents.career.coding.explain": ["run"],
    "workgraph.agents.career.presence.sync": [
        "refresh_linkedin", "plan", "write_previews", "apply", "verify",
    ],
    "workgraph.agents.career.presence.score": ["checks"],
    "workgraph.agents.career.presence.graphics": ["build"],
    "workgraph.agents.career.leads.sources": ["collect"],
    "workgraph.agents.career.leads.classify": ["classify"],
    "workgraph.agents.career.leads.runner": ["_drop_dead"],
}  # fmt: skip


@pytest.mark.parametrize("module", sorted(STAGES))
def test_study_and_career_stages_are_feature_spans(module: str) -> None:
    import importlib

    mod = importlib.import_module(module)
    for name in STAGES[module]:
        fn = getattr(mod, name)
        assert hasattr(fn, "__wrapped__"), f"{module}.{name} lost its span"


def test_a_failing_stage_logs_nested_under_its_caller() -> None:
    from workgraph.agents.career.leads import sources

    def boom(src: object, fetch: object) -> list[object]:
        raise OSError("connection reset")

    src = sources.Source(
        name="s1", label="S1", kind="boom", url="https://example.org/jobs"
    )
    with featurelog.span("career-leads"):
        sources.KINDS["boom"] = boom  # type: ignore[assignment]
        try:
            _, status = sources.collect([src], fetch=lambda u: b"")  # type: ignore[arg-type]
        finally:
            sources.KINDS.pop("boom")
    assert status["s1"].startswith("error: OSError")
    prob = next(e for e in _events() if e["ev"] == "problem")
    assert prob["path"] == "career-leads/sources" and prob["ctx"] == {"source": "s1"}
    assert "career-leads/sources" in {e["path"] for e in _ends()}


def test_a_leads_run_logs_its_stages(tmp_path: Path) -> None:
    from workgraph.agents.career.leads import config as cfgmod
    from workgraph.agents.career.leads import runner
    from workgraph.agents.context import HubPaths

    def offline(url: str) -> bytes:
        raise OSError("offline in tests")

    paths = HubPaths(tmp_path)
    with featurelog.span("career-leads"):
        runner.run(paths, cfgmod.load(paths), fetch=offline, alive=None)
    ends = {e["path"]: e for e in _ends()}
    assert {"career-leads/sources", "career-leads/rank"} <= set(ends)
    assert ends["career-leads/rank"]["ctx"]["kept"] == "0"
    assert any(e["ev"] == "problem" for e in _events())  # each source failed


def test_serving_marks_the_command_once_and_note_reaches_the_end_line() -> None:
    featurelog.serving()  # outside a command: nothing written
    featurelog.note(x=1)
    s = featurelog.Span("agents.mcp.wrap", {})
    s.capture = True
    with s:
        featurelog.serving()
        featurelog.serving()
        featurelog.note(server_rc=143, ended_by="client")
    ev = _events()
    assert [e["ev"] for e in ev] == ["start", "serve", "end"]
    assert ev[1]["span"] == ev[0]["span"]
    assert ev[2]["outcome"] == "ok"
    assert ev[2]["ctx"]["server_rc"] == "143"


def test_reason_lines_from_a_child_name_the_failure() -> None:
    """A wrapped server's own stderr (never written to ours) becomes the
    reason of a failed command (mcp wrap exit:1 with an empty msg, 2026-12-15)."""
    import argparse

    parser = argparse.ArgumentParser()
    s = featurelog.command(parser, ["wrap"])
    with s:
        featurelog.reason("Error: connect ECONNREFUSED 10.0.0.1:3306", "")
        s.exit(1)
    end = _ends()[-1]
    assert end["outcome"] == "exit:1"
    assert "ECONNREFUSED" in end["msg"]


def test_reason_outside_a_command_is_a_no_op() -> None:
    featurelog.reason("nothing to attach to")
    assert _events() == []
