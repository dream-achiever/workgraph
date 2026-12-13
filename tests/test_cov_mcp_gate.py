# SPDX-License-Identifier: Apache-2.0
"""MCP gate helpers: policy validation, store, audit chain problems, process
chain, truncation and the ``agents gate`` sub-commands."""

from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import mcp_gate as gate
from workgraph.agents.context import HubPaths


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_GATE_DIR", str(tmp_path / "gate"))
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _pol() -> dict[str, Any]:
    return copy.deepcopy(gate.DEFAULT_POLICY)


def _broken(edit: Any) -> str:
    pol = _pol()
    edit(pol)
    with pytest.raises(ValueError) as err:
        gate.validate_policy(pol)
    return str(err.value)


def test_validate_policy_rejects_each_broken_part() -> None:
    gate.validate_policy(_pol())
    assert "mode must be" in _broken(lambda p: p.update(mode="loose"))
    assert "lease_ttl_s must be" in _broken(lambda p: p.update(lease_ttl_s=-1))
    assert "call_timeout_s must be" in _broken(lambda p: p.update(call_timeout_s=True))
    assert "default tier" in _broken(lambda p: p.update(tiers={"qa": {}}))
    assert "tier qa must be an object" in _broken(lambda p: p["tiers"].update(qa=3))
    assert "tiers.qa.allow_writes" in _broken(
        lambda p: p["tiers"]["qa"].update(allow_writes="yes")
    )
    assert "tiers.qa.burst" in _broken(lambda p: p["tiers"]["qa"].update(burst="x"))
    assert "tiers.qa.breaker needs" in _broken(
        lambda p: p["tiers"]["qa"].update(breaker={"failures": 1})
    )
    assert "weights must be an object" in _broken(lambda p: p.update(weights=[]))


def test_build_policy_and_load_policy_errors(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="JSON object"):
        gate.build_policy([1])
    bad = tmp_path / "gate.json"
    bad.write_text('{"mode": "nope"}')
    pol, sha, problem = gate.load_policy(bad)
    assert sha.endswith("!") and "using the defaults" in problem
    assert pol["mode"] == "enforce"


def test_classify_server_policy_tools() -> None:
    pol = _pol()
    pol["servers"]["s"] = {
        "write_tools": ["poke"],
        "read_tools": ["peek"],
        "weights": {"peek": 4},
    }
    assert gate.classify("poke", {}, pol, "s") == ("write", 1, "policy-write-tool")
    assert gate.classify("peek", {}, pol, "s") == ("heavy", 4, "policy-read-tool")
    assert gate.classify("frobnicate", {}, pol) == (
        "write",
        1,
        "unknown-tool-treated-as-write",
    )


def test_store_rollback_zero_budget_and_breaker(tmp_path: Path) -> None:
    now = [1000.0]
    store = gate.Store(tmp_path / "gate", clock=lambda: now[0])
    with pytest.raises(RuntimeError), store.db(immediate=True) as con:
        con.execute("INSERT INTO buckets VALUES('k', 1, 1)")
        raise RuntimeError("abort")
    with store.db() as con:  # the insert was rolled back
        assert con.execute("SELECT COUNT(*) FROM buckets").fetchone()[0] == 0
    assert store.take_tokens([("k", 1, 0, 5)]) == 3600.0
    assert store.take_tokens([("k", 1, 60, 1)]) == 0.0
    assert store.take_tokens([("k", 1, 60, 1)]) == pytest.approx(1.0)

    cfg = {"failures": 2, "window_s": 60, "cooldown_s": 30}
    assert store.breaker_record("srv", False, cfg) is False
    assert store.breaker_record("srv", True, cfg) is False  # ok clears the row
    assert store.breaker_record("srv", True, cfg) is False  # nothing to clear
    with store.db() as con:
        assert con.execute("SELECT COUNT(*) FROM breaker").fetchone()[0] == 0


def test_audit_append_failure_is_reported(tmp_path: Path, capsys: Any) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    log = gate.AuditLog(blocker / "audit")
    assert log.append({"event": "x"}) == ""
    assert "AUDIT WRITE FAILED" in capsys.readouterr().err


def test_audit_verify_reports_every_problem(tmp_path: Path) -> None:
    t = [time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, 0))]
    log = gate.AuditLog(tmp_path / "audit", clock=lambda: t[0])
    log.append({"event": "a"})
    t[0] += 86400
    log.append({"event": "b"})
    days = log.days()
    assert len(days) == 2
    # an unreadable line, a missing head and a head that does not match
    with days[0].open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    days[0].with_suffix(".head").unlink()
    days[1].with_suffix(".head").write_text("f" * 64)
    total, problems = log.verify()
    assert total == 3
    joined = "\n".join(problems)
    assert "unreadable line" in joined
    assert "head file missing" in joined
    assert "head mismatch" in joined


def test_audit_records_skip_bad_lines_and_old_ones(tmp_path: Path) -> None:
    now = [time.time()]
    log = gate.AuditLog(tmp_path / "audit", clock=lambda: now[0])
    log.append({"event": "old", "ts": "2000-01-01T00:00:00.000Z"})
    log.append({"event": "new"})
    with log.days()[-1].open("a", encoding="utf-8") as handle:
        handle.write("{broken\n")
    assert [r["event"] for r in log.records()] == ["old", "new"]
    assert [r["event"] for r in log.records(3600)] == ["new"]
    assert gate.AuditLog(tmp_path / "none").days() == []


def test_parse_iso_and_iso() -> None:
    assert gate.parse_iso("garbage") == 0.0
    assert gate.parse_iso(gate.iso(86400.5)) == 86400.0


def test_process_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    replies = iter(["500 /Applications/IDE.app/ide", "1 launchd"])

    def run(argv: list[str], **kw: Any) -> Any:
        return subprocess.CompletedProcess(argv, 0, stdout=next(replies), stderr="")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.process_chain() == ["ide", "launchd"]

    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "x  ", ""),
    )
    assert gate.process_chain() == ["?"]  # a bad parent id ends the chain
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    assert gate.process_chain() == []

    def boom(argv: list[str], **kw: Any) -> Any:
        raise OSError("no ps")

    monkeypatch.setattr(gate.subprocess, "run", boom)
    assert gate.process_chain() == []


def test_truncate_result_and_sizes() -> None:
    result = {
        "content": [
            {"type": "text", "text": "a" * 10},
            {"type": "image"},
            {"type": "text", "text": "b" * 10},
        ]
    }
    assert gate.truncate_result(result, 15) is True
    texts = [c.get("text") for c in result["content"]]
    assert texts[0] == "a" * 10
    assert texts[2].startswith("bbbbb\n[workgraph gate: result truncated at 15")
    assert gate.truncate_result({"content": "x"}, 1) is False
    assert gate.result_size(None) == 0 and gate.result_size({"a": 1}) == 7


def test_session_policy_problem_client_and_events(
    paths: HubPaths, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "process_chain", lambda depth=6: ["agent"])
    (paths.agents_dir / "gate.json").write_text("{not json")
    sess = gate.GateSession(paths, "srv-qa", ["qa"])
    assert "using the defaults" in capsys.readouterr().err
    sess.policy()  # cached: no second warning
    assert capsys.readouterr().err == ""
    assert sess.call_timeout_s() == 120.0
    sess.set_client({"name": "x" * 80, "version": None})
    assert sess.client == {"name": "x" * 60, "version": ""}
    sess.set_client("ignored")
    sess.session_end()
    sess.record_error(TimeoutError())
    events = [r["event"] for r in gate.AuditLog(tmp_path / "gate" / "audit").records()]
    assert events[-2:] == ["session-end", "gate-error"]


# ------------------------------------------------------------------ CLI


def _cli(paths: HubPaths, command: str, **kw: Any) -> int:
    return gate.run_cli(argparse.Namespace(gate_command=command, **kw), paths)


def test_status_before_and_after_calls(
    paths: HubPaths, tmp_path: Path, capsys: Any
) -> None:
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "mode=enforce from defaults" in out and "(no gated calls yet)" in out

    (paths.agents_dir / "gate.json").write_text('{"mode": "x"}')
    store = gate.Store(tmp_path / "gate")
    store.take_tokens([("server:s", 1, 60, 5)])
    store.acquire_lease("op1", [("server:s", 2)], 60)
    cfg = {"failures": 1, "window_s": 60, "cooldown_s": 300}
    store.breaker_record("open-srv", False, cfg)
    with store.db() as con:
        con.execute("INSERT INTO breaker VALUES('closed-srv', 1, 0, 0)")
    assert _cli(paths, "status") == 0
    out = capsys.readouterr().out
    assert "  ! " in out and "bucket  server:s" in out
    assert "running server:s" in out
    assert "breaker open-srv" in out and "OPEN" in out
    assert "breaker closed-srv" in out and "closed" in out
    assert "stored results: 0" in out


def test_report_tail_noisy_verify_policy_reset(
    paths: HubPaths, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _cli(paths, "report", since="bogus") == 2
    assert "use a span like" in capsys.readouterr().err

    assert _cli(paths, "report", since="1h") == 0
    assert "(no operations recorded" in capsys.readouterr().out

    log = gate.AuditLog(tmp_path / "gate" / "audit")
    base = {"event": "call", "client": "cli", "server": "s", "env": "qa"}
    log.append({**base, "op_class": "read", "decision": "allowed"})
    for _ in range(3):
        log.append({**base, "op_class": "read", "decision": "throttled"})
    log.append({"event": "session-start"})

    from workgraph.agents import result_shaping
    from workgraph.agents.query_guard import guard

    monkeypatch.setattr(
        guard,
        "refusal_counts",
        lambda p, s: [{"server": "s", "rule": "r1", "refused": 2, "rewritten": 1}],
    )
    monkeypatch.setattr(
        result_shaping,
        "cut_counts",
        lambda p, s: [{"server": "s", "tool": "t", "cuts": 4, "bytes_saved": 99}],
    )
    assert _cli(paths, "report", since="24h") == 0
    out = capsys.readouterr().out
    assert "allowed=1, throttled=3" in out
    assert "query-cost guard per rule" in out and "r1" in out
    assert "results cut by the proxy" in out and "99" in out

    assert gate.noisy_clients(paths, limit=3) == [
        "cli was refused 3 times by s in the last day -> "
        "`workgraph agents gate report --since 24h`; ask fewer, narrower questions"
    ]
    assert gate.noisy_clients(paths, limit=4) == []

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("gone")

    monkeypatch.setattr(gate.AuditLog, "records", broken)
    assert gate.noisy_clients(paths) == []
    monkeypatch.undo()
    monkeypatch.setenv("WORKGRAPH_GATE_DIR", str(tmp_path / "gate"))

    assert _cli(paths, "tail", n=2) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and json.loads(lines[-1])["decision"] == "throttled"
    assert _cli(paths, "tail", n=0) == 0
    assert capsys.readouterr().out == ""

    assert _cli(paths, "verify") == 0
    assert "OK" in capsys.readouterr().out
    day = log.days()[-1]
    day.with_suffix(".head").write_text("0" * 64)
    assert _cli(paths, "verify") == 1
    assert "PROBLEMS" in capsys.readouterr().out

    (paths.agents_dir / "gate.json").write_text("[]")
    assert _cli(paths, "policy") == 0
    out = capsys.readouterr().out
    assert "# sha " in out and "# ! " in out

    assert _cli(paths, "reset-breaker", name="s") == 0
    assert "breaker reset for s (it was not open)" in capsys.readouterr().out
    gate.Store(tmp_path / "gate").breaker_record(
        "s", False, {"failures": 1, "window_s": 60, "cooldown_s": 60}
    )
    assert _cli(paths, "reset-breaker", name="s") == 0
    assert capsys.readouterr().out.strip() == "breaker reset for s"

    assert _cli(paths, "weird") == 2
    assert "unknown command 'weird'" in capsys.readouterr().err


def test_store_db_sqlite_error_is_raised(tmp_path: Path) -> None:
    store = gate.Store(tmp_path / "gate")
    with pytest.raises(sqlite3.OperationalError), store.db(immediate=True) as con:
        con.execute("SELECT * FROM no_such_table")
