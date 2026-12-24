# SPDX-License-Identifier: Apache-2.0
"""localmodels.memory and the schedule's ``memory`` requirement.

evolve, 2026-12-21/22: the writer gpt-oss:20b (13.8 GB) was loaded when the
reviewer qwen3.5:9b (7.6 GB) was asked for on a 24 GB Mac; Ollama's MLX runner
panicked ``Insufficient Memory`` and the ideas were lost as a swallowed error.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.localmodels import memory
from workgraph.agents.localmodels.memory import MemorySettings, NotEnoughMemory
from workgraph.agents.schedule import conditions, runner
from workgraph.agents.schedule.model import Job, Step

GB = 10**9
SIZES = {
    "gpt-oss:20b": int(13.8 * GB),
    "qwen3.5:9b": int(7.6 * GB),
    "qwen3.5:4b": int(4.0 * GB),
}
CHAIN = {"gpt-oss:20b": "qwen3.5:9b", "qwen3.5:9b": "qwen3.5:4b"}


# ---------------------------------------------------------------- pick
def test_a_model_that_fits_is_used_as_asked() -> None:
    assert memory.pick("qwen3.5:9b", SIZES, set(), 12 * GB, MemorySettings()) == (
        "qwen3.5:9b",
        "",
    )


def test_smaller_model_fallback_walks_the_chain() -> None:
    s = MemorySettings(smaller=CHAIN)
    name, note = memory.pick("gpt-oss:20b", SIZES, set(), 9 * GB, s)
    assert name == "qwen3.5:4b"  # 9b needs 9.6 GB: too much; 4b needs 6.0
    assert note.startswith("memory: gpt-oss:20b needs 15.8 GB, 9.0 GB free")


def test_nothing_fits_raises_a_memory_reason() -> None:
    with pytest.raises(NotEnoughMemory, match=r"^memory: gpt-oss:20b needs 15.8 GB"):
        memory.pick("gpt-oss:20b", SIZES, set(), 3 * GB, MemorySettings(smaller=CHAIN))
    assert NotEnoughMemory.featurelog_outcome == "later"  # not a fault


@pytest.mark.parametrize(
    ("loaded", "free", "sizes"),
    [({"gpt-oss:20b"}, 1 * GB, SIZES), (set(), None, SIZES), (set(), 1 * GB, {})],
)
def test_loaded_or_unknown_keeps_todays_behaviour(
    loaded: set[str], free: int | None, sizes: dict[str, int]
) -> None:
    assert memory.pick("gpt-oss:20b", sizes, loaded, free, MemorySettings())[0] == (
        "gpt-oss:20b"
    )


def test_parse_vm_stat() -> None:
    text = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                                9210.\n"
        "Pages active:                            515412.\n"
        "Pages inactive:                          504433.\n"
        "Pages speculative:                        43956.\n"
    )
    assert memory.parse_vm_stat(text) == (9210 + 504433 + 43956) * 16384
    assert memory.parse_vm_stat("garbage") is None


def test_settings_from_models_json_and_broken_file(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    paths.agents_dir.mkdir(parents=True)
    f = paths.agents_dir / "models.json"
    f.write_text(json.dumps({"memory": {"headroom_gb": 3, "smaller": CHAIN}}))
    s = memory.load_settings(paths)
    assert s.headroom_gb == 3 and s.smaller == CHAIN
    f.write_text("{broken")
    assert memory.load_settings(paths) == MemorySettings()
    assert f.read_text() == "{broken"  # never moved aside: the developer's file


# ---------------------------------------------------------------- the gate
class FakeRuntime:
    url, label, can_install = "http://127.0.0.1:1", "fake", False

    def __init__(self, loaded: list[str] | None = None) -> None:
        self.calls: list[str] = []
        self._loaded = loaded or []

    def installed(self) -> list[dict[str, Any]]:
        return [{"name": n, "size": s} for n, s in SIZES.items()]

    def loaded(self) -> list[dict[str, Any]]:
        return [{"name": n} for n in self._loaded]

    def version(self) -> str:
        return "0"

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.calls.append(model)
        return {"text": model}

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
        self.calls.append(model)
        return [[1.0]]


def _models_json(paths: HubPaths, **mem: Any) -> None:
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    (paths.agents_dir / "models.json").write_text(json.dumps({"memory": mem}))


def test_gate_uses_the_configured_smaller_model(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _models_json(paths, smaller=CHAIN)
    rt = FakeRuntime(loaded=["gpt-oss:20b"])  # the writer is still loaded
    notes: list[str] = []
    gate = memory.MemoryGate(rt, paths, free=lambda: 9 * GB, log=notes.append)
    assert gate.chat("gpt-oss:20b", "s", "u", max_tokens=1)["text"] == "gpt-oss:20b"
    assert gate.chat("qwen3.5:9b", "s", "u", max_tokens=1)["text"] == "qwen3.5:4b"
    assert rt.calls == ["gpt-oss:20b", "qwen3.5:4b"] and "smaller" in notes[0]
    assert gate.version() == "0"  # everything else passes through


def test_gate_defers_when_no_model_fits(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rt = FakeRuntime()
    gate = memory.MemoryGate(rt, paths, free=lambda: 9 * GB, log=lambda m: None)
    with pytest.raises(NotEnoughMemory, match=r"^memory: gpt-oss:20b"):
        gate.chat("gpt-oss:20b", "s", "u", max_tokens=1)
    assert rt.calls == []  # never asked the runtime to load it


def test_make_runtime_adds_the_gate_only_when_a_job_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import backend

    paths = HubPaths(tmp_path)
    monkeypatch.delenv(memory.GATE_ENV, raising=False)
    monkeypatch.delenv("WORKGRAPH_BACKGROUND", raising=False)
    monkeypatch.setattr(backend.hours, "gated", lambda p: False)
    assert not isinstance(backend.make_runtime(paths), memory.MemoryGate)
    monkeypatch.setenv(memory.GATE_ENV, "1")
    assert isinstance(backend.make_runtime(paths), memory.MemoryGate)
    assert runner.MEMORY_GATE_ENV == memory.GATE_ENV


# ---------------------------------------------------------------- schedule
T0 = dt.datetime(2026, 12, 22, 16, 0)


def _env(free: int | None, step: Any = None) -> runner.Env:
    return runner.Env(
        probes=conditions.Probes(
            routes=lambda: "default 192.168.1.1 UGScg en0\n",
            tcp=lambda h, p: "",
            command=lambda a: 0,
            power=lambda: (True, False),
            idle=lambda: None,
            memory=lambda: free,
        ),
        step=step or (lambda argv, timeout, log, **k: runner.StepResult(argv, 0, 0.1)),
        now=lambda: T0,
        sleep=lambda s: None,
        notify=lambda t, m: True,
        boot_time=lambda: "b",
        net_fingerprint=lambda: "n",
        office_open=lambda p, n: True,
    )


def _evolve_job() -> Job:
    from workgraph.agents.evolve import config as cfgmod
    from workgraph.agents.evolve.cli import evolve_job

    return evolve_job(cfgmod.EvolveConfig())


def test_model_jobs_ask_for_memory_and_validate() -> None:
    job = _evolve_job()
    assert "memory" in job.requires and job.models
    job.validate()
    Job("j", [Step(["x"])], at=["10:00"], requires=["memory:6.5"]).validate()


def test_memory_gate_defers_the_job_before_it_starts(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    ran: list[list[str]] = []

    def step(argv: list[str], timeout: int, log: Path, **k: Any) -> runner.StepResult:
        ran.append(argv)
        return runner.StepResult(argv, 0, 0.1)

    r = runner.run_job(paths, _evolve_job(), env=_env(int(1.2 * GB), step))
    assert r.status == "deferred" and ran == []
    assert r.deferred == ["memory:2: 1.2 GB free, wants 2 GB"]


def test_headroom_from_models_json_sets_the_threshold(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _models_json(paths, headroom_gb=4)
    assert runner.requires_for(paths, _evolve_job()) == ["ac-power", "memory:4"]


def test_steps_get_the_gate_only_when_the_job_asks(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    seen: list[str | None] = []

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        seen.append(os.environ.get(runner.MEMORY_GATE_ENV))
        return runner.StepResult(argv, 0, 0.1)

    runner.run_job(paths, _evolve_job(), env=_env(16 * GB, step))
    plain = Job("p", [Step(["true"])], at=["10:00"], models=True, notify="never")
    runner.run_job(paths, plain, env=_env(16 * GB, step))
    assert seen == ["1", None] and runner.MEMORY_GATE_ENV not in os.environ


def test_a_step_that_asks_to_run_later_defers_the_job(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    tail = "probes 3/3 pass\ndeferred: memory: qwen3.5:9b needs 9.6 GB, 3.1 GB free"

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        return runner.StepResult(argv, 75, 1.0, tail)

    r = runner.run_job(paths, _evolve_job(), env=_env(16 * GB, step))
    assert r.status == "deferred"
    assert r.deferred == ["memory: qwen3.5:9b needs 9.6 GB, 3.1 GB free"]


def test_exit_75_without_a_deferred_line_still_fails(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)

    def step(argv: list[str], timeout: int, log: Path) -> runner.StepResult:
        return runner.StepResult(argv, 75, 1.0, "boom")

    r = runner.run_job(paths, _evolve_job(), env=_env(16 * GB, step))
    assert r.status == "failed"


# ---------------------------------------------------------------- evolve
def test_evolve_defers_on_memory_instead_of_a_swallowed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from workgraph import report as _report
    from workgraph.agents.evolve import cli, probes

    paths = HubPaths(tmp_path)
    monkeypatch.setattr(probes, "builtin", lambda: [])
    swallowed: list[Any] = []
    monkeypatch.setattr(_report, "exception", lambda *a, **k: swallowed.append(a))
    monkeypatch.setattr("workgraph.agents.hub.macos.notify", lambda *a: True)
    monkeypatch.setattr(
        "workgraph.agents.hub.model_hours.mark_background", lambda: None
    )
    gate = memory.MemoryGate(FakeRuntime(), paths, free=lambda: 9 * GB)

    def models(paths: HubPaths, cfg: Any) -> Any:
        def load() -> Any:
            gate.choose("gpt-oss:20b")  # the writer, as on 2026-12-22
            raise AssertionError("not reached")

        return load

    monkeypatch.setattr(cli, "_models", models)
    parser = argparse.ArgumentParser()
    cli.add_evolve_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["evolve", "run", "--scheduled", "--no-tests"])
    assert cli.cmd_evolve(args, paths) == runner.DEFER_EXIT
    err = capsys.readouterr().err
    assert "deferred: memory: gpt-oss:20b needs 15.8 GB" in err
    assert swallowed == []  # no swallowed-error issue for health
    rec = json.loads(
        next((paths.agents_dir / "evolve").rglob("runs/*.json")).read_text()
    )
    assert rec["deferred"].startswith("memory: gpt-oss:20b")
