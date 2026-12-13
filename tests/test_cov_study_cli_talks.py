# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study talks``: every sub-command, with the talk
pipeline, channel discovery and the goal judge faked."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_talks, goal_fit, talks
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import talks_discover as disc
from workgraph.agents.study import talks_progress as tp


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _run(paths: HubPaths, *argv: str, **cfg: Any) -> int:
    p = argparse.ArgumentParser()
    cli_talks.add_parsers(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["talks", *argv])
    return cli_talks.HANDLERS["talks"](args, paths, cfgmod.StudyConfig(**cfg))


@pytest.fixture
def fake_discovery(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(goal_fit, "judge", lambda p, c: "JUDGE")

    def discover(p: HubPaths, judge: Any, **kw: Any) -> dict[str, Any]:
        calls.append(f"discover {judge} {kw['mode']} strict={kw['strict']}")
        return {"queued": 1}

    def prune(p: HubPaths, judge: Any, **kw: Any) -> dict[str, Any]:
        calls.append(f"prune strict={kw['strict']}")
        return {"set_aside": 0}

    monkeypatch.setattr(disc, "discover", discover)
    monkeypatch.setattr(disc, "prune", prune)
    return calls


def test_add_queues_once(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = iter(
        [({"url": "https://y/1", "state": "queued"}, True),
         ({"url": "https://y/1", "state": "done"}, False)]
    )  # fmt: skip
    monkeypatch.setattr(talks, "add", lambda p, url, title: next(rows))
    assert _run(paths, "add", "https://y/1", "--title", "T") == 0
    assert capsys.readouterr().out.strip() == "queued: https://y/1"
    assert _run(paths, "add", "https://y/1") == 0
    assert capsys.readouterr().out.strip() == "already done: https://y/1"


def test_run_plain_scheduled_off_and_scheduled_on(
    paths: HubPaths,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    fake_discovery: list[str],
) -> None:
    monkeypatch.setattr(talks, "default_tools", lambda p: "TOOLS")
    seen: list[Any] = []

    def run(p: HubPaths, limit: int, tools: Any, log: Any) -> dict[str, int]:
        seen.append((limit, tools))
        return {"done": 2}

    monkeypatch.setattr(talks, "run", run)
    assert _run(paths, "run", "--limit", "5") == 0
    assert json.loads(capsys.readouterr().out) == {"done": 2}
    assert seen == [(5, "TOOLS")]

    assert _run(paths, "run", "--scheduled") == 0
    assert "talks_auto is off" in capsys.readouterr().out
    assert len(seen) == 1

    from workgraph.agents.study import cli_talks_subs, talks_catalog

    monkeypatch.setattr(
        cli_talks_subs, "scheduled", lambda p, c, j, log: {"subs": {"read": 3}}
    )
    monkeypatch.setattr(talks_catalog, "sync", lambda p, mode: 4)
    assert (
        _run(
            paths,
            "run",
            "--scheduled",
            talks_auto=True,
            talks_channels="subscriptions",
            talks_catalog=True,
            talks_strict=True,
        )
        == 0
    )
    lines = capsys.readouterr().out.splitlines()
    found = json.loads(lines[0])
    assert found["subs"] == {"read": 3}
    assert found["catalog"] == {"followed": 4}
    assert found["discover"] == {"queued": 1} and found["prune"] == {"set_aside": 0}
    assert json.loads(lines[1]) == {"done": 2}
    assert fake_discovery == [
        "discover JUDGE subscriptions strict=True",
        "prune strict=True",
    ]


def test_list_sources_and_subs_dispatch(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(talks, "load", lambda p: list(rows))
    assert _run(paths, "list") == 0
    assert "no talks; add one" in capsys.readouterr().out
    rows += [
        {"state": "done", "url": "https://y/1", "file": "talk-1.md"},
        {"state": "failed", "url": "https://y/2", "reason": "no captions"},
        {"state": "queued", "url": "https://y/3"},
    ]
    assert _run(paths, "list") == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "done    https://y/1  talk-1.md",
        "failed  https://y/2  no captions",
        "queued  https://y/3",
    ]
    assert _run(paths, "list", "--json") == 0
    assert json.loads(capsys.readouterr().out) == rows

    assert _run(paths, "sources") == 0
    out = capsys.readouterr().out
    assert all(url in out for _, url in cli_talks.SOURCES)

    from workgraph.agents.study import cli_talks_subs

    monkeypatch.setattr(
        cli_talks_subs, "run", lambda a, p, c: 7 if a.talks_command else 0
    )
    assert _run(paths, "resubscribe", "UC123") == 7
    assert _run(paths, "subscriptions", "--json") == 7
    assert _run(paths, "review", "--limit", "2") == 7


def test_follow_channels_discover(
    paths: HubPaths,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    fake_discovery: list[str],
) -> None:
    def follow(p: HubPaths, url: str, remove: bool, mode: str) -> tuple[str, bool]:
        if "bad" in url:
            raise ValueError("not a YouTube channel")
        return url, not remove

    monkeypatch.setattr(disc, "follow", follow)
    assert _run(paths, "follow", "https://bad/x") == 2
    assert "error: not a YouTube channel" in capsys.readouterr().out
    assert _run(paths, "follow", "https://www.youtube.com/@a") == 0
    assert "following: https://www.youtube.com/@a" in capsys.readouterr().out
    assert _run(paths, "follow", "https://www.youtube.com/@a", "--remove") == 0
    assert "no change: https://www.youtube.com/@a" in capsys.readouterr().out

    monkeypatch.setattr(disc, "channels", lambda p, mode: ["https://c/1"])
    assert _run(paths, "channels") == 0
    out = capsys.readouterr().out
    assert "https://c/1" in out and "note: talks_auto is off" in out
    assert _run(paths, "channels", talks_auto=True) == 0
    assert "note:" not in capsys.readouterr().out

    assert _run(paths, "discover") == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got) == {"discover", "prune"}
    assert _run(paths, "discover", "--json") == 0
    assert capsys.readouterr().out.startswith("{\n")


def test_progress_rows(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import cli_site

    monkeypatch.setattr(cli_site, "_bar", lambda share: f"[{share:.0%}]")
    monkeypatch.setattr(disc, "channels", lambda p, mode: ["a", "b", "c"])
    rows: list[dict[str, Any]] = []
    asked: list[Any] = []

    def progress(p: HubPaths, mode: str, name: str, every: bool) -> Any:
        asked.append((mode, name, every))
        return list(rows)

    monkeypatch.setattr(tp, "progress", progress)
    assert _run(paths, "progress") == 0
    assert "no channel videos yet" in capsys.readouterr().out

    def row(channel: str, name: str, videos: int, done: int) -> dict[str, Any]:
        return {"channel": channel, "name": name, "videos": videos, "done": done,
                "share": done / videos if videos else 0.0, "queued": 1,
                "failed": 0, "off-goal": 2, "shorts": 3}  # fmt: skip

    rows += [
        row("UC1", "USENIX", 10, 5),
        row(tp.UNKNOWN, tp.UNKNOWN, 4, 0),
        row("UC2", "Empty", 0, 0),
    ]
    assert _run(paths, "progress", "use", "--all") == 0
    out = capsys.readouterr().out
    assert asked[-1] == ("defaults", "use", True)
    assert "USENIX" in out and "[50%]" in out
    assert "1 channels with videos (of 3 followed); 5 of 14 videos done" in out
    assert "4 videos were queued before channels were kept" in out

    assert _run(paths, "progress", "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "USENIX"

    rows[:] = [row("UC1", "USENIX", 2, 2)]
    assert _run(paths, "progress") == 0
    assert "queued before channels" not in capsys.readouterr().out
