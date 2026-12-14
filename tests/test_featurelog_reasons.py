# SPDX-License-Identifier: Apache-2.0
"""Feature log additions (ADR-0099): reasons, verdicts, cwd, stop signals."""

from __future__ import annotations

import datetime as dt
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph import featurelog
from workgraph.agents.health import feature_events


def _events() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(featurelog.log_dir().glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return out


def _ends() -> list[dict[str, Any]]:
    return [e for e in _events() if e["ev"] == "end"]


def _command(*words: str) -> featurelog.Span:
    s = featurelog.command(object(), list(words))
    s.name = s.path = ".".join(words)
    return s


def test_a_failed_exit_records_the_last_stderr_lines_as_its_reason() -> None:
    real = sys.stderr
    with _command("agents", "work", "status") as s:
        print("work: checking", file=sys.stderr)
        print("work: no item 'a0d07f45' token=abc123SECRETVALUE", file=sys.stderr)
        s.exit(1)
    assert sys.stderr is real  # the stream is given back
    (end,) = _ends()
    assert end["outcome"] == "exit:1" and end["kind"] == "exit:1"
    assert end["msg"] == "work: checking | work: no item 'a0d07f45' token=***"


def test_the_reason_splits_fingerprints_and_keeps_them_stable() -> None:
    for item in ("a0d07f45", "fa11aec7", "a0d07f45"):
        with _command("agents", "work", "status") as s:
            print(f"no item '{item}'", file=sys.stderr)
            s.exit(1)
    with _command("agents", "work", "status") as s:
        print("work file is locked", file=sys.stderr)
        s.exit(1)
    fps = [e["fp"] for e in _ends()]
    assert fps[0] == fps[1] == fps[2]  # ids are taken out: one failure
    assert fps[3] != fps[0]  # another reason: another failure


def test_ok_and_later_keep_no_reason() -> None:
    with _command("agents", "sync"):
        print("warning: slow disk", file=sys.stderr)
    with _command("agents", "study", "tick") as s:
        print("model hours closed", file=sys.stderr)
        s.exit(featurelog.LATER_EXIT)
    assert all("msg" not in e for e in _ends())


def test_a_verdict_is_refused_not_a_failure() -> None:
    with _command("agents", "precommit", "run") as s:
        featurelog.verdict("commit blocked: 0 name(s), 1 secret(s)")
        s.exit(1)
    (end,) = _ends()
    assert end["outcome"] == "refused" and end["code"] == "1"
    assert end["msg"] == "commit blocked: 0 name(s), 1 secret(s)"
    assert not feature_events.failed(end) and "fp" not in end


def test_verdict_outside_a_command_and_on_exit_zero_changes_nothing() -> None:
    featurelog.verdict("nobody listens")
    with _command("agents", "precommit", "run"):
        featurelog.verdict("blocked?")  # exit 0: the commit went through
    assert _ends()[0]["outcome"] == "ok"


def test_the_start_line_has_the_working_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with _command("agents", "sync"):
        pass
    start = next(e for e in _events() if e["ev"] == "start")
    assert start["cwd"].endswith(tmp_path.name)


def test_a_sub_feature_span_changes_no_stream() -> None:
    real = sys.stderr
    with featurelog.span("crawl"):
        assert sys.stderr is real


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_a_stopped_process_writes_stopped_and_dies_the_default_way(
    sig: str,
) -> None:
    code = (
        "import os, signal, sys\n"
        "from workgraph import featurelog\n"
        "s = featurelog.command(object(), ['mcp'])\n"
        "with s, featurelog.span('serve'):\n"
        "    print('serving', file=sys.stderr, flush=True)\n"
        f"    os.kill(os.getpid(), signal.{sig})\n"
        "    print('never here')\n"
    )
    env = dict(os.environ)
    p = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )
    assert p.returncode == -getattr(signal, sig)  # same death as before
    assert "never here" not in p.stdout
    ends = _ends()
    assert [e["path"] for e in ends] == ["workgraph/serve", "workgraph"]
    assert {e["outcome"] for e in ends} == {"stopped"}
    assert {e["signal"] for e in ends} == {sig}
    assert ends[1]["msg"] == "serving"
    assert feature_events.stalls(_events(), dt.datetime.max) == []


def test_a_handler_the_program_set_is_left_alone() -> None:
    def mine(signum: int, frame: object) -> None:
        return None

    old = signal.signal(signal.SIGTERM, mine)
    try:
        with _command("mcp"):
            assert signal.getsignal(signal.SIGTERM) is mine
        assert signal.getsignal(signal.SIGTERM) is mine
    finally:
        signal.signal(signal.SIGTERM, old)


def test_the_default_handler_is_restored_after_a_command() -> None:
    before = signal.getsignal(signal.SIGTERM)
    with _command("mcp"):
        pass
    assert signal.getsignal(signal.SIGTERM) is before


def test_tree_counts_a_refusal_as_a_good_run() -> None:
    with _command("agents", "precommit", "run") as s:
        featurelog.verdict("commit blocked")
        s.exit(1)
    now = dt.datetime.now()
    (node,) = [n for n in feature_events.tree(_events(), now) if n.path.endswith("run")]
    assert (node.runs, node.ok, node.failed) == (1, 1, 0)
