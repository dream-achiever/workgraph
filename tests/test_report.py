# SPDX-License-Identifier: Apache-2.0
"""report.swallow (ADR-0103): a handled failure is recorded, never silent."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph import featurelog, report
from workgraph.agents.context import HubPaths
from workgraph.agents.health import feature_events


def _problems() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(featurelog.log_dir().glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return [e for e in out if e["ev"] == "problem"]


def _boom(msg: str = "bad cache") -> None:
    raise ValueError(msg)


def test_swallow_records_type_message_location_and_reason() -> None:
    try:
        _boom()
    except ValueError:
        report.exception(
            "study-sites",
            "read the cache",
            handled=report.Handled.FALLBACK,
        )
    [row] = _problems()
    assert row["kind"] == "swallowed" and row["error"] == "ValueError"
    assert row["msg"] == "read the cache: ValueError: bad cache"
    assert row["path"] == "study-sites"  # outside a span: the feature names it
    assert row["ctx"] == {"feature": "study-sites", "handled": "fallback"}
    assert "test_report.py:" in row["origin"]  # where it was raised
    assert row["fp"]


def test_swallow_inside_a_span_logs_under_the_span() -> None:
    with featurelog.span("health"):
        try:
            _boom()
        except ValueError as exc:
            report.swallow("health", "read triage", exc)
    [row] = _problems()
    assert row["path"] == "health" and row["parent"]


def test_swallow_is_rate_limited_per_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"mono": 1000.0, "wall": 1_700_000_000.0}
    monkeypatch.setattr("workgraph.report.time.monotonic", lambda: clock["mono"])
    monkeypatch.setattr("workgraph.report.time.time", lambda: clock["wall"])
    for n in range(5):  # same failure, numbers differ: one fingerprint
        report.swallow("f", "fetch", ValueError(f"HTTP {n}"))
    report.swallow("f", "parse", KeyError("x"))  # another failure: its own line
    assert len(_problems()) == 2
    clock["mono"] += report.RATE_SECONDS + 1
    clock["wall"] += report.RATE_SECONDS + 1
    report.swallow("f", "fetch", ValueError("HTTP 9"))
    rows = _problems()
    assert len(rows) == 3 and rows[-1]["ctx"]["suppressed"] == "4"


def test_rate_limit_holds_across_processes() -> None:
    report.swallow("hook", "read state", OSError("disk"))
    report.reset()  # a new process: no in-process memory, the marker file decides
    report.swallow("hook", "read state", OSError("disk"))
    assert len(_problems()) == 1


def test_swallow_masks_secrets() -> None:
    report.swallow("leads", "call api", ValueError("401 token=abc123SECRET"))
    [row] = _problems()
    assert "abc123SECRET" not in row["msg"] and "token=***" in row["msg"]


def test_swallow_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("log broken")

    monkeypatch.setattr(featurelog, "problem", broken)
    report.swallow("x", "y", ValueError("z"))  # no exception
    monkeypatch.setattr(featurelog, "fingerprint", broken)
    report.swallow("x", "y", ValueError("z"))


def test_swallow_respects_the_log_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(featurelog.OFF_ENV, "0")
    report.swallow("x", "y", ValueError("z"))
    monkeypatch.delenv(featurelog.OFF_ENV)
    assert _problems() == []


def test_health_turns_a_swallow_into_a_swallowed_issue(tmp_path: Path) -> None:
    try:
        _boom("state file unreadable")
    except ValueError:
        report.exception("study-sites", "load cookies", handled=report.Handled.FALLBACK)
    [found] = feature_events.found(HubPaths(tmp_path), dt.date.today())
    assert found.name == "swallowed" and found.feature == "commands"
    assert "load cookies: ValueError: state file unreadable" in found.text
    assert "test_report.py:" in found.where and "fallback" in found.advice


def test_featurelog_write_counts_lines_it_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = featurelog.__dict__["append_text"]

    def full(*_a: object, **_k: object) -> None:
        raise OSError("full")

    monkeypatch.setattr(featurelog, "append_text", full)
    featurelog.problem("k", "lost one")
    featurelog.problem("k", "lost two")
    monkeypatch.setattr(featurelog, "append_text", real)
    featurelog.problem("k", "kept")
    [row] = _problems()
    assert row["msg"] == "kept" and row["dropped"] == 2
    assert row["drop_error"] == "OSError: full"
    featurelog.problem("k", "next")
    assert "dropped" not in _problems()[-1]


def test_expected_errors_are_not_recorded_unexpected_ones_are() -> None:
    for exc in (OSError("refused"), ValueError("bad xml")):
        report.exception("study-sites", "fetch", exc, expected=report.READ_ERRORS)
    assert _problems() == []
    report.exception("study-sites", "fetch", KeyError("k"), expected=report.READ_ERRORS)
    [row] = _problems()
    assert row["error"] == "KeyError"
