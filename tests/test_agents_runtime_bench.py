# SPDX-License-Identifier: Apache-2.0
"""Ollama vs llama.cpp runtime bench (ADR-0101): model pick, measurements,
verdict, report and the hours check. Every runtime here is a fake."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import runtime_bench as rb
from workgraph.agents.localmodels.runtime import ModelRuntimeError


def _paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir(exist_ok=True)
    return HubPaths(tmp_path)


def _gguf(tmp_path: Path, name: str) -> str:
    f = tmp_path / name
    f.write_bytes(b"GGUF" + b"\0" * 16)
    return str(f)


# ---- model pick ---------------------------------------------------------------


def test_blob_path_reads_the_first_absolute_from_line() -> None:
    mf = "# Modelfile\nFROM qwen3:4b\nFROM /blobs/sha256-abc\nTEMPLATE x\n"
    assert rb.blob_path(mf) == "/blobs/sha256-abc"
    assert rb.blob_path("FROM qwen3:4b\n") == ""
    assert rb.blob_path("") == ""


def test_is_gguf_checks_the_magic(tmp_path: Path) -> None:
    other = tmp_path / "safetensors"
    other.write_bytes(b"\x08\x00\x00\x00")
    assert rb.is_gguf(_gguf(tmp_path, "m.gguf"))
    assert not rb.is_gguf(str(other))
    assert not rb.is_gguf(str(tmp_path / "missing"))


def _shows(tmp_path: Path) -> dict[str, dict[str, Any]]:
    return {
        "granite3.3:8b": {
            "capabilities": ["completion", "tools"],
            "modelfile": f"FROM {_gguf(tmp_path, 'granite')}\n",
        },
        "qwen3.5:9b": {  # Ollama's own format: no blob path in the modelfile
            "capabilities": ["completion"],
            "modelfile": "FROM qwen3.5:9b\n",
            "details": {"quantization_level": "nvfp4"},
        },
        "qwen3-embedding:0.6b": {
            "capabilities": ["embedding"],
            "modelfile": f"FROM {_gguf(tmp_path, 'emb')}\n",
        },
        "huge:70b": {
            "capabilities": ["completion"],
            "modelfile": f"FROM {_gguf(tmp_path, 'huge')}\n",
        },
    }


TAGS = [
    {"name": "granite3.3:8b", "size": 4_900_000_000},
    {"name": "qwen3.5:9b", "size": 7_600_000_000},
    {"name": "qwen3-embedding:0.6b", "size": 639_000_000},
    {"name": "huge:70b", "size": 40_000_000_000},
    {"name": "gpt-oss:120b-cloud", "size": 0},
]


def test_candidates_bench_only_local_gguf_chat_models_that_fit(
    tmp_path: Path,
) -> None:
    shows = _shows(tmp_path)
    got = {
        c.name: c
        for c in rb.candidates(TAGS, shows.__getitem__, rb.Settings(), 24 * 2**30)
    }
    assert got["granite3.3:8b"].skip == "" and got["granite3.3:8b"].blob
    assert "nvfp4" in got["qwen3.5:9b"].skip
    assert "llama.cpp cannot load it" in got["qwen3.5:9b"].skip
    assert got["qwen3-embedding:0.6b"].skip.startswith("not a chat model")
    assert "RAM" in got["huge:70b"].skip
    assert got["gpt-oss:120b-cloud"].skip.startswith("cloud model")


def test_candidates_follow_the_models_setting(tmp_path: Path) -> None:
    shows = _shows(tmp_path)
    s = rb.Settings(models=["granite3.3:8b"])
    got = rb.candidates(TAGS, shows.__getitem__, s, 0)
    assert [c.name for c in got] == ["granite3.3:8b"]


def test_load_settings_reads_models_json_and_ignores_bad_values(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    assert rb.load_settings(paths) == rb.Settings()  # no file: defaults
    (paths.agents_dir / "models.json").write_text(
        json.dumps(
            {
                "runtime": "ollama",
                "runtime_bench": {
                    "models": ["a:1b"],
                    "runs": 2,
                    "ctx": -5,
                    "llamacpp_args": ["-fa", "on"],
                },
            }
        )
    )
    s = rb.load_settings(paths)
    assert (s.models, s.runs, s.ctx, s.llamacpp_args) == (
        ["a:1b"],
        2,
        rb.CTX,
        ["-fa", "on"],
    )


# ---- measurements ---------------------------------------------------------------


def test_from_ollama_turns_nanoseconds_into_rates() -> None:
    r = rb.from_ollama(
        "m",
        {
            "eval_count": 200,
            "eval_duration": 4_000_000_000,
            "prompt_eval_count": 500,
            "prompt_eval_duration": 500_000_000,
            "load_duration": 2_500_000_000,
        },
        6.0,
    )
    assert (r.gen_tps, r.prompt_tps, r.load_s, r.wall_s) == (50.0, 1000.0, 2.5, 6.0)


def test_from_llamacpp_reads_the_timings_block() -> None:
    r = rb.from_llamacpp(
        "m",
        {
            "timings": {
                "predicted_n": 256,
                "predicted_ms": 4000,
                "prompt_n": 600,
                "prompt_ms": 400,
            }
        },
        4.5,
    )
    assert (r.gen_tokens, r.gen_tps, r.prompt_tps) == (256, 64.0, 1500.0)


def test_from_llamacpp_falls_back_to_usage_counts() -> None:
    r = rb.from_llamacpp("m", {"usage": {"completion_tokens": 9}}, 1.0)
    assert (r.gen_tokens, r.gen_tps) == (9, 0.0)


def test_ollama_runner_kb_sums_only_children_of_ollama_serve() -> None:
    rows = [
        (10, 1, 50_000, "/opt/homebrew/bin/ollama serve"),
        (11, 10, 4_000_000, "/opt/homebrew/bin/ollama runner --model x"),
        (12, 1, 9_000_000, "/Applications/Other.app/other"),
        (13, 12, 1_000, "child of other"),
    ]
    assert rb.ollama_runner_kb(rows) == 4_000_000
    assert rb.pid_kb(rows, 12) == 9_000_000


# ---- verdict -------------------------------------------------------------------


def _day(date: str, gen: tuple[float, float], mem: tuple[float, float]) -> dict:
    return {
        "date": date,
        "summary": {
            "m:8b": {
                "ollama": {"gen_tps": gen[0], "peak_mb": mem[0]},
                "llamacpp": {"gen_tps": gen[1], "peak_mb": mem[1]},
            }
        },
    }


def test_verdict_needs_five_days() -> None:
    assert rb.verdict([])[0] == "No results yet."
    head, lines = rb.verdict([_day("2026-12-21", (40, 60), (5000, 5000))])
    assert head.startswith("Not enough data yet (1 of 5")
    assert "clear win" in lines[0]


@pytest.mark.parametrize(
    ("gen", "mem", "expect"),
    [
        ((40, 41), (5000, 4900), "No clear win"),
        ((40, 50), (5000, 5000), "clearly better"),  # 1.25x faster
        ((40, 40), (6000, 4800), "clearly better"),  # 1.25x leaner
    ],
)
def test_verdict_over_five_days(gen: tuple, mem: tuple, expect: str) -> None:
    hist = [_day(f"2026-12-{d}", gen, mem) for d in range(21, 26)]
    assert expect in rb.verdict(hist)[0]


def test_verdict_mixed_when_only_some_models_win() -> None:
    hist = []
    for d in range(21, 26):
        day = _day(f"2026-12-{d}", (40, 60), (5000, 5000))
        day["summary"]["n:4b"] = {
            "ollama": {"gen_tps": 80, "peak_mb": 3000},
            "llamacpp": {"gen_tps": 80, "peak_mb": 3000},
        }
        hist.append(day)
    assert "1 of 2" in rb.verdict(hist)[0]


# ---- a whole run, with fake runtimes ---------------------------------------------


class FakeProc:
    def __init__(self, exit_code: int | None = None) -> None:
        self.pid = 4242
        self.returncode = exit_code
        self.terminated = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float) -> int:
        return 0

    def kill(self) -> None:
        pass


def _bench(paths: HubPaths, tmp_path: Path, *, server_dies: bool = False) -> Any:
    shows = _shows(tmp_path)
    calls: list[tuple[str, dict]] = []
    procs: list[FakeProc] = []

    def post(url: str, payload: dict, timeout: float) -> dict:
        calls.append((url, payload))
        if url.endswith("/api/show"):
            return shows[payload["model"]]
        if url.endswith("/api/generate"):
            return {}
        if url.endswith("/api/chat"):
            return {
                "eval_count": 200,
                "eval_duration": 5e9,
                "prompt_eval_count": 400,
                "prompt_eval_duration": 1e9,
                "load_duration": 3e9,
            }
        return {
            "timings": {
                "predicted_n": 200,
                "predicted_ms": 4000,
                "prompt_n": 400,
                "prompt_ms": 500,
            }
        }

    def get_json(url: str) -> dict:
        return {"models": TAGS} if url.endswith("/api/tags") else {"models": []}

    def spawn(argv: list[str]) -> FakeProc:
        p = FakeProc(1 if server_dies else None)
        procs.append(p)
        return p

    b = rb.Bench(
        paths,
        rb.Settings(runs=2),
        ollama_url="http://127.0.0.1:11434",
        server="/opt/homebrew/bin/llama-server",
        post=post,
        get_ok=lambda url: not server_dies,
        get_json=get_json,
        ps=lambda: [(4242, 1, 2_048_000, "llama-server")],
        spawn=spawn,
        sleep=lambda s: None,
    )
    return b, calls, procs


def _run(paths: HubPaths, bench: Any, closed: Any = lambda: "") -> dict:
    return rb.run(
        paths,
        bench,
        closed=closed,
        now=lambda: dt.datetime(2026, 12, 21, 12, 30),
        ram_bytes=24 * 2**30,
        power="on AC power",
        versions={"ollama": "0.40.23", "llamacpp": "1.2.0"},
        log=lambda s: None,
    )


def test_run_benches_both_runtimes_and_writes_the_report(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    b, calls, procs = _bench(paths, tmp_path)
    day = _run(paths, b)
    s = day["summary"]["granite3.3:8b"]
    assert s["ollama"]["gen_tps"] == 40.0 and s["llamacpp"]["gen_tps"] == 50.0
    assert s["llamacpp"]["peak_mb"] == 2000.0
    assert len(day["runs"]) == 4  # 2 runs x 2 runtimes, one benchable model
    # the same prompt settings went to both; every prompt is unique
    chats = [p for u, p in calls if u.endswith(("/api/chat", "/chat/completions"))]
    texts = [p["messages"][0]["content"] for p in chats]
    assert len(set(texts)) == len(texts)
    assert all(p.get("cache_prompt") is False for p in chats if "max_tokens" in p)
    # Ollama's copy is unloaded before and after; llama-server is stopped
    unloads = [p for u, p in calls if u.endswith("/api/generate")]
    assert unloads and all(p["keep_alive"] == 0 for p in unloads)
    assert procs and all(p.terminated for p in procs)
    d = rb.out_dir(paths)
    report = (d / "2026-12-21.md").read_text()
    assert report == (d / "latest.md").read_text()
    assert "| `granite3.3:8b` | llamacpp | 50.0 |" in report
    assert "`qwen3.5:9b`: stored in Ollama's own format (nvfp4)" in report
    assert "Not enough data yet (1 of 5" in report
    assert len((d / "runs.jsonl").read_text().splitlines()) == 1


def test_a_server_that_dies_is_recorded_not_raised(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    b, _, procs = _bench(paths, tmp_path, server_dies=True)
    day = _run(paths, b)
    errs = [r for r in day["runs"] if r["error"]]
    assert [r["runtime"] for r in errs] == ["llamacpp"]
    assert "exited" in errs[0]["error"]
    assert procs[0].terminated
    assert "llamacpp" not in day["summary"]["granite3.3:8b"]


def test_outside_the_model_hours_nothing_runs(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    b, calls, _ = _bench(paths, tmp_path)
    with pytest.raises(ModelRuntimeError, match="not run: outside model hours"):
        _run(paths, b, closed=lambda: "outside model hours")
    assert calls == []
    assert not rb.out_dir(paths).exists()


def test_hours_closing_mid_run_stop_with_a_partial_report(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    b, calls, _ = _bench(paths, tmp_path)
    answers = iter(["", "outside model hours (closed at 17:30)"])
    day = _run(paths, b, closed=lambda: next(answers))
    assert day["stopped"].startswith("outside model hours")
    assert day["runs"] == []
    assert not any(u.endswith("/api/chat") for u, _ in calls)
    assert "Stopped early" in (rb.out_dir(paths) / "latest.md").read_text()


# ---- CLI ---------------------------------------------------------------------------


def test_cli_report_without_a_report_says_how_to_make_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.localmodels.cli import _cmd_runtime_bench

    args = argparse.Namespace(report=True, json=False)
    assert _cmd_runtime_bench(args, _paths(tmp_path)) == 1
    assert "no runtime-bench report yet" in capsys.readouterr().out


def test_cli_outside_hours_asks_to_retry_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import cli

    def closed(paths: HubPaths, **kw: Any) -> dict:
        raise ModelRuntimeError("not run: outside model hours")

    monkeypatch.setattr(rb, "run", closed)
    args = argparse.Namespace(report=False, json=False)
    assert cli._cmd_runtime_bench(args, _paths(tmp_path)) == cli.RETRY_LATER == 75
