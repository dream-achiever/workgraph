# SPDX-License-Identifier: Apache-2.0
"""A new concept reaches the lock screen even when runs keep stopping:
carried-over packs finish short, the site sync never holds up the pack,
and a model server that is only restarting does not end the run."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import runner, sites


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path)


def _partial(started: str | None, answered: int, asked: int = 5) -> dict[str, Any]:
    p: dict[str, Any] = {
        "concept": "KV cache",
        "role": "ai-engineer",
        "outline": {"questions": [{"q": f"q{i}"} for i in range(asked)]},
        "answers": [{"q": f"q{i}"} for i in range(answered)],
    }
    if started:
        p["started"] = started
    return p


# ------------------------------------------------------------ carried over
def test_pack_started_on_an_earlier_day_finishes_with_three() -> None:
    p, logs = _partial("2026-11-21", answered=2), []
    runner.carried_over(p, dt.date(2026, 11, 24), logs.append)
    assert len(p["outline"]["questions"]) == 3
    assert "finishing with 3 of 5" in logs[0]


def test_carried_pack_keeps_every_answer_already_written() -> None:
    p = _partial("2026-11-21", answered=4)
    runner.carried_over(p, dt.date(2026, 11, 24), lambda m: None)
    assert len(p["outline"]["questions"]) == 4  # nothing written is thrown away


@pytest.mark.parametrize("started", ["2026-11-24", None, "not a date"])
def test_todays_pack_or_unknown_start_keeps_all_questions(started: str | None) -> None:
    p = _partial(started, answered=1)
    runner.carried_over(p, dt.date(2026, 11, 24), lambda m: None)
    assert len(p["outline"]["questions"]) == 5


def test_adopting_an_old_partial_records_the_day_it_started(paths: HubPaths) -> None:
    runner.save_partial(paths, dt.date(2026, 11, 21), _partial(None, 2))
    got = runner.adopt_stale_partial(paths, dt.date(2026, 11, 24))
    assert got is not None and got["started"] == "2026-11-21"
    saved = runner.load_partial(paths, dt.date(2026, 11, 24))
    assert saved is not None and saved["started"] == "2026-11-21"


def test_adopting_keeps_an_earlier_start(paths: HubPaths) -> None:
    runner.save_partial(paths, dt.date(2026, 11, 22), _partial("2026-11-20", 2))
    got = runner.adopt_stale_partial(paths, dt.date(2026, 11, 24))
    assert got is not None and got["started"] == "2026-11-20"


# ------------------------------------------------------------ site sync
def _sites(paths: HubPaths, n: int) -> None:
    for i in range(n):
        sites.add(paths, f"https://s{i}.example/", [], "expert")


def test_offline_sync_stops_after_two_unresolved_hosts(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sites(paths, 5)
    called: list[str] = []
    monkeypatch.setattr(sites, "sync_site", lambda *a, **k: called.append("x") or {})
    logs: list[str] = []
    out = sites.sync(
        paths, log=logs.append, resolves=lambda h: False, online=lambda: False
    )
    assert out == {} and called == []
    assert any("offline" in m for m in logs)
    assert sum("cannot resolve" in m for m in logs) == 2  # not all five


def test_dead_domains_in_a_row_do_not_stop_sites_when_online(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sites(paths, 5)
    called: list[str] = []
    monkeypatch.setattr(sites, "sync_site", lambda *a, **k: called.append("x") or {})
    probes: list[int] = []
    logs: list[str] = []
    live = {sites.host_of(s["url"]) for s in sites.load(paths)[-2:]}
    sites.sync(
        paths,
        log=logs.append,
        resolves=lambda h: h in live,  # the first three are dead domains
        online=lambda: probes.append(1) or True,
    )
    assert called == ["x", "x"] and not any("offline" in m for m in logs)
    assert probes == [1]  # probed once for the streak, then went on


def test_one_unresolved_host_does_not_stop_the_rest(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sites(paths, 3)
    monkeypatch.setattr(sites, "sync_site", lambda *a, **k: {"kept": 1})
    out = sites.sync(paths, resolves=lambda h: h != "s0.example")
    assert sorted(out) == ["s1.example", "s2.example"]


def test_sync_stops_starting_sites_after_the_time_limit(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sites(paths, 4)
    now = [0.0]

    def slow(*a: Any, **k: Any) -> dict[str, int]:
        now[0] += 200  # each site takes 200 s
        return {"kept": 1}

    monkeypatch.setattr(sites, "sync_site", slow)
    logs: list[str] = []
    out = sites.sync(
        paths, log=logs.append, max_seconds=300, resolves=lambda h: True,
        clock=lambda: now[0],
    )  # fmt: skip
    assert len(out) == 2  # 0 s and 200 s start; at 400 s the limit is passed
    assert any("limit reached" in m for m in logs)


def test_unreachable_site_is_not_marked_synced(paths: HubPaths) -> None:
    s = sites.add(paths, "https://down.example/", [], "expert")

    def get(url: str) -> bytes:
        raise ValueError("cannot resolve down.example")

    counts = sites.sync_site(paths, s, get, pause=0)
    assert counts["listed"] == 0
    assert [x["url"] for x in sites.due(paths)] == ["https://down.example/"]


# ------------------------------------------------------------ model retries
class _Flaky:
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        self.calls = 0

    def chat(self, *a: Any, **k: Any) -> dict[str, Any]:
        self.calls += 1
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        return {"text": "ok"}


def test_server_still_starting_is_retried() -> None:
    rt = _Flaky(['/api/chat: HTTP 500 {"error":"timed out waiting for llama-server"}'])
    waits: list[float] = []
    chat = study_cli._RuntimeChat(rt, sleep=waits.append)
    assert chat("m", "s", "u", 10) == "ok"
    assert rt.calls == 2 and waits == [study_cli.RETRY_WAITS[0]]


def test_structured_call_is_retried_too() -> None:
    rt = _Flaky(["/api/chat: HTTP 503 loading model"])
    chat = study_cli._RuntimeChat(rt, sleep=lambda s: None)
    assert chat.json("m", "s", "u", 10, {"type": "object"}) == "ok"


def test_retries_give_up_after_three_tries() -> None:
    rt = _Flaky(["connection refused"] * 5)
    chat = study_cli._RuntimeChat(rt, sleep=lambda s: None)
    with pytest.raises(RuntimeError, match="connection refused"):
        chat("m", "s", "u", 10)
    assert rt.calls == 3


def test_a_read_timeout_is_not_retried() -> None:
    rt = _Flaky(["/api/chat: timed out after 900 s"])
    chat = study_cli._RuntimeChat(rt, sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        chat("m", "s", "u", 10)
    assert rt.calls == 1  # a 15-minute call is not repeated


def test_generate_finishes_a_carried_pack_short(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through ``runner.generate``: the Nov 21 pack with 2/5 answers, resumed on
    Nov 24, is built from a 3-question outline (the 2 answers kept)."""
    from types import SimpleNamespace

    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import generate as gen

    runner.save_partial(paths, dt.date(2026, 11, 21), _partial(None, 2))
    seen: dict[str, Any] = {}

    def fake_build(chat, w, r, pick, n, log, notes, saved=None, save=None, **kw):  # type: ignore[no-untyped-def]
        seen.update(saved or {})
        raise runner.PausedOnBattery("stop here")

    monkeypatch.setattr(gen, "build_pack", fake_build)
    monkeypatch.setattr(runner, "related_notes", lambda *a: [])
    monkeypatch.setattr(runner, "reference_passages", lambda *a: None)
    now = dt.datetime(2026, 11, 24, 21, 0)
    with pytest.raises(runner.PausedOnBattery):
        runner.generate(
            paths,
            cfgmod.StudyConfig(),
            SimpleNamespace(writer="w", reviewer="r", reviewers=("r",), embedder=""),  # type: ignore[arg-type]
            lambda *a: "",
            None,
            now,
            lambda m: None,
        )
    assert seen["concept"] == "KV cache"
    assert len(seen["outline"]["questions"]) == 3 and len(seen["answers"]) == 2
    day = cfgmod.StudyConfig().study_day(now)
    saved = runner.load_partial(paths, day)
    assert saved is not None and saved["started"] == "2026-11-21"
