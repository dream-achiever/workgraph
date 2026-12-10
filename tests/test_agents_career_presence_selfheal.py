# SPDX-License-Identifier: Apache-2.0
"""career presence self-improvement and self-repair: live numbers, moved
repos, publish verification, blocked placeholders, notify-once."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from test_agents_career_presence import FakeGh, _export, _run
from test_agents_career_presence import _offline_icons as _offline_icons
from test_agents_career_presence import paths as paths
from workgraph.agents import todo
from workgraph.agents.career import cli_presence
from workgraph.agents.career.presence import counters, improve, repair, settings
from workgraph.agents.context import HubPaths

ENV = ["-c", "user.name=Me", "-c", "user.email=me@x.dev"]


@pytest.fixture(autouse=True)
def _no_global_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool hooked in through ~/.gitconfig (git-ai's ``trace2.eventtarget``)
    writes ``.git/ai/`` into these repos a moment after each commit: ``rm -rf``
    then failed with "Directory not empty", and a write into the old path after
    the move made it a repo again (about 1 run in 5, alone or in the suite)."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


def _repo(path: Path, commits: int = 1, tag: str = "core") -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for i in range(commits):
        subprocess.run(
            ["git", "-C", str(path), *ENV, "commit", "-q", "--allow-empty",
             "-m", f"feat({tag}): change {i}"],
            check=True,
        )  # fmt: skip
    return path


# ------------------------------------------------------------- counters


def test_friendly_rounds_down_with_plus() -> None:
    assert [counters.friendly(n) for n in (8, 33, 289, 1192)] == [
        "8", "30+", "280+", "1,100+",
    ]  # fmt: skip


def test_fill_replaces_and_reports_missing() -> None:
    missing: set[str] = set()
    assert counters.fill("{a} and {b+} {c}", {"a": 46, "b": 33}, missing) == (
        "46 and 30+ {c}"
    )
    assert missing == {"c"}


def test_counter_kinds_measure_files_dirs_json_commits(tmp_path: Path) -> None:
    (tmp_path / "rca").mkdir()
    for i in range(3):
        (tmp_path / "rca" / f"{i}.md").write_text("x")
    (tmp_path / "s.json").write_text(json.dumps({"servers": {"a": 1, "b": 2}}))
    repo = _repo(tmp_path / "r", commits=2)
    got = counters.collect(
        [
            f"rcas|files|{tmp_path}/rca/*.md",
            f"folders|dirs|{tmp_path}/*",
            f"mcp|json|{tmp_path}/s.json|servers",
            f"mine|commits|{repo}",
        ],
        ["me@x.dev"],
        {},
    )
    assert got.values == {"rcas": 3, "folders": 2, "mcp": 2, "mine": 2}
    assert got.problems == []


def test_broken_source_keeps_last_good_value(tmp_path: Path) -> None:
    got = counters.collect(
        [f"rcas|files|{tmp_path}/gone/*.md", f"x|json|{tmp_path}/no.json|k"],
        [],
        {"rcas": 33},
    )
    assert got.values == {"rcas": 33}  # never "0 RCAs"
    assert any("kept last value 33" in p for p in got.problems)
    assert any("counter x" in p for p in got.problems)


def test_bad_counter_entry_refused_by_set(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="kind"):
        settings.set_value(paths, "counters", "a|bogus|x")
    data = settings.set_value(paths, "counters", "a|files|~/x/*.md; b|dirs|~/y/*")
    assert data["counters"] == ["a|files|~/x/*.md", "b|dirs|~/y/*"]


# ---------------------------------------------------------------- repair


def test_moved_repo_is_found_by_root_commit_and_setting_rewritten(
    tmp_path: Path,
) -> None:
    hub = HubPaths(tmp_path / "home")
    old = _repo(hub.home / "dev" / "tool")
    settings.set_value(hub, "activity", "~/dev/tool")
    settings.set_value(hub, "counters", "c|commits|~/dev/tool")
    conf = settings.load(hub)
    assert repair.repair_paths(hub, conf) == []  # learns the root sha
    new = hub.home / "Projects" / "tool-renamed"
    new.parent.mkdir(parents=True)
    old.rename(new)
    conf = settings.load(hub)
    done = repair.repair_paths(hub, conf)
    assert done == ["repo moved: ~/dev/tool -> ~/Projects/tool-renamed"]
    saved = settings.load(hub)
    assert saved["activity"] == ["~/Projects/tool-renamed"]
    assert saved["counters"] == ["c|commits|~/Projects/tool-renamed"]
    log = (settings.presence_dir(hub) / "log.jsonl").read_text()
    assert "repo moved" in log


def test_unrelated_repo_with_same_name_is_not_adopted(tmp_path: Path) -> None:
    hub = HubPaths(tmp_path / "home")
    old = _repo(hub.home / "dev" / "tool")
    settings.set_value(hub, "activity", "~/dev/tool")
    repair.repair_paths(hub, settings.load(hub))
    subprocess.run(["rm", "-rf", str(old)], check=True)
    _repo(hub.home / "work" / "tool", tag="other")  # another history
    assert repair.repair_paths(hub, settings.load(hub)) == []
    assert settings.load(hub)["activity"] == ["~/dev/tool"]


# --------------------------------------------------------------- improve


def test_busy_month_without_milestone_is_suggested_with_topics() -> None:
    act = {"months": {"2026-10": 5, "2026-11": 40}}

    def read(_: Path, month: str) -> list[str]:
        return [
            "me@x.dev\tMe\tfeat(agents): a",
            "me@x.dev\tMe\tfix(agents): b",
            "me@x.dev\tMe\tfeat(triage): c",
            "o@x.dev\tO\tfeat(other): d",
        ]

    conf = {"activity": ["/r"], "activity_authors": ["me@x.dev"]}
    out = improve.suggestions(act, [("Oct 2026", "x")], conf, {}, read)
    assert len(out) == 1 and out[0].startswith("Nov 2026: 40 commits")
    assert "agents (2), triage (1)" in out[0] and "other" not in out[0]
    covered = improve.suggestions(act, [("Nov 2026", "y")], conf, {}, read)
    assert covered == []
    grown = improve.suggestions({}, [], conf, {"rcas": (33, 35)})
    assert grown == ["number rcas grew 33 -> 35; the profile says so now"]


# ------------------------------------------------- end to end with fake gh


def test_numbers_fill_the_readme_and_a_missing_one_blocks_publishing(
    paths: HubPaths,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _export(tmp_path / "dl")
    (tmp_path / "rca").mkdir()
    for i in range(33):
        (tmp_path / "rca" / f"{i}.md").write_text("x")
    settings.set_value(paths, "counters", f"rcas|files|{tmp_path}/rca/*.md")
    settings.set_value(paths, "metrics", "{rcas+}|incident RCAs, {nope} more")
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 2
    out = capsys.readouterr().out
    assert "blocked: {nope} has no value" in out and gh.writes == []
    settings.set_value(paths, "metrics", "{rcas+}|incident RCAs")
    assert _run(paths, gh, apply=True) == 0
    out = capsys.readouterr().out
    assert "verified: GitHub shows what was published" in out
    svg = gh.assets  # metrics drawn from the live number
    assert any("metrics" in k for k in svg)
    assert (
        "30+" in (settings.presence_dir(paths) / "assets/metrics-light.svg").read_text()
    )


def test_publish_that_does_not_stick_is_retried_then_reported(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    calls = {"n": 0}
    from workgraph.agents.career.presence import sync

    real = sync.verify

    def flaky(g: Any, p: Any, force: bool = False) -> list[str]:
        calls["n"] += 1
        return (
            ["README on GitHub differs from what was written"]
            if calls["n"] == 1
            else real(g, p, force)
        )

    monkeypatch.setattr(sync, "verify", flaky)
    assert _run(paths, gh, apply=True) == 0
    assert calls["n"] == 1  # the fresh plan found nothing missing: no rewrite
    out = capsys.readouterr().out
    assert "verified on a second read" in out and "still differs" not in out


def test_signed_out_daily_job_records_one_developer_step(
    paths: HubPaths,
    tmp_path: Path,
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh(signed_in=False)
    assert _run(paths, gh, auto=True) == 0
    assert _run(paths, gh, auto=True) == 0
    items = [i for i in todo._load(paths)["items"].values() if "GitHub" in i["title"]]
    assert len(items) == 1 and items[0]["command"].startswith("gh auth login")


def test_ideas_notify_once_per_distinct_set(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: sent.append(t))
    from workgraph.agents.career import config as cfgmod

    cfg = cfgmod.CareerConfig()
    for _ in range(3):
        cli_presence._tell_once(paths, cfg, "suggest", ["a", "b"], "Profile idea")
    cli_presence._tell_once(paths, cfg, "suggest", ["c"], "Profile idea")
    assert sent == ["Profile idea: a (+1)", "Profile idea: c"]


def test_doctor_reports_numbers_and_health(
    paths: HubPaths,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _export(tmp_path / "dl")
    (tmp_path / "x.json").write_text('{"k": [1, 2]}')
    settings.set_value(paths, "counters", f"two|json|{tmp_path}/x.json|k")
    assert _run(paths, FakeGh(), presence_command="doctor") == 0
    out = capsys.readouterr().out
    assert "live numbers: two=2" in out and "healthy" in out


def test_graphic_lost_after_publish_is_written_again(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    from workgraph.agents.career.presence import sync

    real = sync.verify
    seen = {"n": 0}

    def drop_once(g: Any, p: Any, force: bool = False) -> list[str]:
        seen["n"] += 1
        if seen["n"] == 1:
            gh.assets.pop("assets/header-dark.svg")  # GitHub lost a file
        return real(g, p, force)

    monkeypatch.setattr(sync, "verify", drop_once)
    assert _run(paths, gh, apply=True) == 0
    out = capsys.readouterr().out
    assert "retry: assets/header-dark.svg on GitHub differs" in out
    assert "assets/header-dark.svg" in gh.assets and "still differs" not in out


def test_daily_run_rewrites_a_graphic_deleted_on_github(
    paths: HubPaths, tmp_path: Path
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 0
    gh.assets.pop("assets/header-light.svg")
    gh.writes.clear()
    settings.set_value(paths, "auto_apply", "on")
    cli_presence._confirm(paths, _source(paths))
    assert _run(paths, gh, auto=True) == 0
    assert ("asset", "assets/header-light.svg") in gh.writes


def _source(paths: HubPaths) -> str:
    from workgraph.agents.career import store

    return str(store.read_obj(settings.linkedin_cache(paths)).get("source") or "")


def test_graphics_go_out_even_when_a_hand_edited_readme_is_kept(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _export(tmp_path / "dl")
    gh = FakeGh()
    assert _run(paths, gh, apply=True) == 0
    text, sha = gh.files["asha"]
    gh.files["asha"] = (text.replace("## Experience", "## My experience"), sha + "x")
    settings.set_value(paths, "metrics", "77|new number")
    gh.writes.clear()
    capsys.readouterr()
    assert _run(paths, gh, apply=True) == 0
    out = capsys.readouterr().out
    assert "kept the README" in out and "verified" in out
    assert any(k == "asset" and "metrics" in v for k, v in gh.writes)
    assert not any(k == "readme" for k, _ in gh.writes)


def test_building_setting_overrides_the_right_now_line(paths: HubPaths) -> None:
    from workgraph.agents.career.presence import model, render

    conf = {"building": "Thing A & Thing B", "projects": [{"name": "x"}]}
    prof = model.build({"name": "A"}, {}, conf, [])
    assert "- 🔭 Building **Thing A & Thing B**" in render.block(
        prof, [], [{"name": "x", "description": "d"}]
    )
