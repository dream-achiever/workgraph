# SPDX-License-Identifier: Apache-2.0
"""Gossip Glomers lab (ADR-0093 §3): table, parsing, targets, progress, CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_lab
from workgraph.agents.career import config as cfgmod
from workgraph.agents.career import lab_glomers as g

NOW = dt.datetime(2026, 12, 1, 10, 0)

# shaped like the 3d page's example and a real Maelstrom results.edn
RESULTS = """{:perf {:latency-graph {:valid? true},
        :rate-graph {:valid? true},
        :valid? true},
 :timeline {:valid? true},
 :exceptions {:valid? true},
 :stats {:valid? true,
         :count 2012,
         :ok-count 2012,
         :fail-count 0,
         :info-count 0},
 :availability {:valid? true, :ok-fraction 1.0},
 :net {:all {:send-count 129592,
             :recv-count 129592,
             :msg-count 129592,
             :msgs-per-op 65.121605},
       :clients {:send-count 4080, :recv-count 4080, :msg-count 4080},
       :servers {:send-count 125512,
                 :recv-count 125512,
                 :msg-count 125512,
                 :msgs-per-op 23.071358},
       :valid? true},
 :workload {:worst-stale (),
            :duplicated-count 0,
            :valid? true,
            :lost-count 0,
            :lost (),
            :stable-count 1003,
            :stale-count 0,
            :stale (),
            :never-read-count 0,
            :stable-latencies {0 0, 0.5 352, 0.95 474, 0.99 531, 1 594},
            :attempt-count 1003,
            :never-read (),
            :duplicated {}},
 :valid? true}
"""

GOOD_OUT = """INFO [2026-12-01 10:00:20,000] jepsen.core {:perf ...}


Everything looks good! \u30fd(\u2018\u30fc`)\u30ce
"""
BAD_OUT = "lots of log\n\nAnalysis invalid! (\uff89\u0ca5\u76ca\u0ca5\uff09\uff89\n"


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


class FakeRun:
    """``subprocess.run`` stand-in that writes a results.edn like Maelstrom."""

    def __init__(self, outs: list[tuple[str, int]], edn: str = RESULTS) -> None:
        self.outs, self.edn, self.calls = list(outs), edn, []  # type: list[Any]

    def __call__(self, argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, kw))
        if argv[:2] == ["java", "-version"]:
            return subprocess.CompletedProcess(argv, 0, "", 'openjdk version "21"\n')
        out, code = self.outs.pop(0)
        latest = Path(kw["cwd"]) / "store" / "latest"
        latest.mkdir(parents=True, exist_ok=True)
        (latest / "results.edn").write_text(self.edn, encoding="utf-8")
        return subprocess.CompletedProcess(argv, code, out, "")


# ------------------------------------------------------------------ table


def test_table_has_every_challenge_with_the_official_commands() -> None:
    keys = [c.key for c in g.CHALLENGES]
    assert keys == ["echo", "unique-ids", "3a", "3b", "3c", "3d", "3e",
                    "g-counter", "5a", "5b", "5c", "6a", "6b", "6c"]  # fmt: skip
    assert g.argv("m", g.find("echo"), "/b") == [
        "m", "test", "-w", "echo", "--bin", "/b", "--node-count", "1",
        "--time-limit", "10"]  # fmt: skip
    assert g.argv("m", g.find("3d"), "/b")[6:] == [
        "--node-count", "25", "--time-limit", "20", "--rate", "100",
        "--latency", "100"]  # fmt: skip
    assert "--nemesis" in g.find("6c").runs[0]  # not the page's en-dash typo
    assert len(g.find("6b").runs) == 2
    assert g.find("3d").target == g.Target(30, 400, 600)
    assert g.find("3e").target == g.Target(20, 1000, 2000)
    assert g.find("2").key == "unique-ids" and g.find("4").key == "g-counter"
    assert g.find("4").url == "https://fly.io/dist-sys/4/"
    assert g.find("3a").url == "https://fly.io/dist-sys/3a/"
    with pytest.raises(ValueError, match="have:"):
        g.find("7a")


# ---------------------------------------------------------------- parsing


def test_verdict_from_output_then_exit_code() -> None:
    assert g.verdict(GOOD_OUT, 0) == "valid"
    assert g.verdict(BAD_OUT, 1) == "invalid"
    assert g.verdict("Errors occurred during analysis, but no anomalies", 2) == (
        "unknown"
    )
    assert g.verdict("", 1) == "invalid"
    assert g.verdict("", 255) == "crashed"
    assert g.verdict("", 7) == "exit 7"


def test_parse_results_reads_servers_and_latencies() -> None:
    s = g.parse_results(RESULTS)
    assert s["msgs_per_op_servers"] == pytest.approx(23.071358)
    assert s["msgs_per_op_all"] == pytest.approx(65.121605)
    assert s["latency_median_ms"] == 352
    assert s["latency_p99_ms"] == 531
    assert s["latency_max_ms"] == 594
    assert s["valid"] == "true"
    assert g.parse_results("{:valid? false}") == {"valid": "false"}


def test_targets() -> None:
    t = g.Target(30, 400, 600)
    ok = {"msgs_per_op_servers": 23.0, "latency_median_ms": 352, "latency_max_ms": 594}
    assert g.check_target(t, ok) == []
    slow = {**ok, "latency_max_ms": 700}
    assert g.check_target(t, slow) == ["max latency ms: 700 (goal < 600)"]
    assert "not in results.edn" in g.check_target(t, {})[0]
    assert g.check_target(None, {}) == []


# -------------------------------------------------------------------- run


def test_run_challenge_passes_and_records(paths: HubPaths) -> None:
    fake = FakeRun([(GOOD_OUT, 0)])
    res = g.run_challenge(paths, g.find("3d"), "/b", "/m/maelstrom", fake)
    assert res.passed and res.verdict == "valid" and not res.missed
    assert fake.calls[0][1]["cwd"].endswith("career/lab/glomers")
    row = g.record(paths, res, NOW)
    assert row["passed_at"] == "2026-12-01T10:00:00" and row["runs"] == 1
    assert "3d " in g.list_lines(paths)[5] and "passed" in g.list_lines(paths)[5]


def test_run_challenge_misses_targets_and_stops_on_invalid(paths: HubPaths) -> None:
    slow = RESULTS.replace("0.5 352", "0.5 452")
    res = g.run_challenge(
        paths, g.find("3d"), "/b", "m", FakeRun([(GOOD_OUT, 0)], slow)
    )
    assert not res.passed and res.missed == ["median latency ms: 452 (goal < 400)"]
    g.record(paths, res, NOW)
    assert (
        g.status_of(g.load_progress(paths)["challenges"]["3d"]) == "correct, too slow"
    )
    fake = FakeRun([(BAD_OUT, 1), (GOOD_OUT, 0)])
    res = g.run_challenge(paths, g.find("6b"), "/b", "m", fake)
    assert res.verdict == "invalid" and len(fake.calls) == 1  # second run skipped


def test_progress_keeps_first_pass_and_survives_broken_file(paths: HubPaths) -> None:
    ok = g.Result("echo", "valid", True)
    g.record(paths, ok, NOW)
    g.record(paths, g.Result("echo", "invalid", False), NOW + dt.timedelta(days=1))
    row = g.load_progress(paths)["challenges"]["echo"]
    assert row["passed_at"] == "2026-12-01T10:00:00" and row["runs"] == 2
    g.progress_path(paths).write_text("{broken", encoding="utf-8")
    assert g.load_progress(paths) == {"challenges": {}}


def test_find_maelstrom_order(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(g.shutil, "which", lambda name: None)
    monkeypatch.delenv("WORKGRAPH_MAELSTROM", raising=False)
    assert g.find_maelstrom(paths) is None
    local = g.default_install(paths)
    local.parent.mkdir(parents=True)
    local.write_text("#!/bin/sh\n")
    assert g.find_maelstrom(paths) == str(local)
    env = tmp_path / "mine"
    env.write_text("#!/bin/sh\n")
    monkeypatch.setenv("WORKGRAPH_MAELSTROM", str(env))
    assert g.find_maelstrom(paths) == str(env)


def test_setup_lines_say_how_to_install(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(g.shutil, "which", lambda name: None)
    monkeypatch.delenv("WORKGRAPH_MAELSTROM", raising=False)
    text = "\n".join(g.setup_lines(paths, FakeRun([])))
    assert "brew install openjdk" in text
    assert "maelstrom.tar.bz2" in text and g.RELEASES in text
    assert "brew install graphviz gnuplot" in text


# -------------------------------------------------------------------- CLI


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cli_lab.add_parsers(p.add_subparsers(dest="career_command"))
    return p.parse_args(argv)


def test_cli_run_and_explain_outside_hours(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    binary = tmp_path / "maelstrom-echo"
    binary.write_text("x")
    monkeypatch.setenv("WORKGRAPH_MAELSTROM", str(binary))  # any existing file
    from workgraph.agents.localmodels import hours

    monkeypatch.setattr(hours, "allowed", lambda p: False)
    monkeypatch.setattr(hours, "closed_reason", lambda p: "outside model hours")
    args = _parse(["lab", "glomers", "run", "echo", "--bin", str(binary), "--explain"])
    rc = cli_lab.cmd_lab(args, paths, cfgmod.CareerConfig(), FakeRun([(BAD_OUT, 1)]),
                         lambda: NOW)  # fmt: skip
    out = capsys.readouterr().out
    assert rc == 1 and "verdict: invalid" in out
    assert "explain skipped: outside model hours" in out
    assert (g.lab_dir(paths) / "glomers" / "last-echo.log").is_file()
    data = json.loads(g.progress_path(paths).read_text())
    assert data["challenges"]["echo"]["last"]["verdict"] == "invalid"


def test_cli_explain_with_fake_model(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    binary = tmp_path / "b"
    binary.write_text("x")
    monkeypatch.setenv("WORKGRAPH_MAELSTROM", str(binary))
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.localmodels import hours

    seen: list[str] = []

    def chat(model: str, system: str, user: str, n: int) -> str:
        seen.append(user)
        return "<think>x</think>Check that replies carry in_reply_to."

    monkeypatch.setattr(hours, "allowed", lambda p: True)
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: (chat, "m", []))
    args = _parse(["lab", "glomers", "run", "echo", "--bin", str(binary), "--explain"])
    cli_lab.cmd_lab(args, paths, cfgmod.CareerConfig(), FakeRun([(BAD_OUT, 1)]),
                    lambda: NOW)  # fmt: skip
    out = capsys.readouterr().out
    assert "in_reply_to" in out and "<think>" not in out
    assert "Do NOT write the solution" in seen[0] and "Analysis invalid" in seen[0]


def test_cli_errors_and_list(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = cfgmod.CareerConfig()
    with pytest.raises(ValueError, match="no binary"):
        cli_lab.cmd_lab(_parse(["lab", "glomers", "run", "echo", "--bin", "/no"]),
                        paths, cfg)  # fmt: skip
    assert cli_lab.cmd_lab(_parse(["lab"]), paths, cfg) == 0
    out = capsys.readouterr().out
    assert "0/14 passed" in out and "0/13 passed" in out
    cli_lab.cmd_lab(_parse(["lab", "glomers", "show", "3e"]), paths, cfg)
    assert "--latency 100" in capsys.readouterr().out
