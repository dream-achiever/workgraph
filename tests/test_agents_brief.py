# SPDX-License-Identifier: Apache-2.0
"""Pending-work brief: config, slots, facts, local summary, runs (ADR-0062)."""

from __future__ import annotations

import datetime as dt
import plistlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, todo, worklog
from workgraph.agents.brief import cli as brief_cli
from workgraph.agents.brief import config as cfg
from workgraph.agents.brief import facts, macos, runner, schedule, slots
from workgraph.agents.brief.summary import summarise
from workgraph.agents.lessons import add_lesson
from workgraph.agents.localmodels import policy
from workgraph.agents.localmodels.router import model_from, route
from workgraph.agents.localmodels.runtime import Ollama

GB = 1_000_000_000
AC = policy.Power(True, False, "100")
SHOW = {
    "capabilities": ["completion", "tools"],
    "model_info": {
        "general.parameter_count": 4_000_000_000,
        "general.license": "apache-2.0",
    },
    "details": {"family": "x"},
}


class FakeOllama(Ollama):
    """Installed models by name (4 GB each); ``chat`` returns ``reply``."""

    def __init__(self, names: list[str] | None = None) -> None:
        super().__init__(url="http://127.0.0.1:11434")
        self.names = ["small:4b"] if names is None else names
        self.reply = "ok"

    def installed(self) -> list[dict[str, Any]]:
        return [{"name": n, "size": 4 * GB} for n in self.names]

    def show(self, name: str) -> dict[str, Any]:
        return SHOW

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        return {"text": self.reply, "tokens": 5, "seconds": 0.1}


SAT_MORNING = dt.datetime(2026, 11, 14, 8, 5)  # a Saturday
FRI_NIGHT = dt.datetime(2026, 11, 13, 21, 0)
FRI_NOON = dt.datetime(2026, 11, 13, 13, 0)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
            "HOME": str(repo.parent),
        },
    ).stdout.strip()


def _commit(repo: Path, name: str, text: str, msg: str) -> None:
    (repo / name).write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """origin (bare) + clone on ``feat``: 1 unpushed commit with a TODO."""
    origin, work = tmp_path / "origin.git", tmp_path / "app"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True
    )
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "remote", "add", "origin", str(origin))
    _commit(work, "a.py", "x = 1\n", "init")
    _git(work, "push", "-q", "-u", "origin", "main")
    _git(work, "remote", "set-head", "origin", "main")
    _git(work, "checkout", "-q", "-b", "feat")
    _commit(work, "b.py", "y = 2\n", "feat base")
    _git(work, "push", "-q", "-u", "origin", "feat")
    _commit(work, "c.py", "# TODO: handle errors\nz = 3\n", "add c")
    return work


# ---- config ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("spec", "days"),
    [
        ("daily", cfg.DAYS),
        ("weekdays", cfg.DAYS[:5]),
        ("weekend", ("sat", "sun")),
        ("mon-wed", ("mon", "tue", "wed")),
        ("fri-mon", ("mon", "fri", "sat", "sun")),
        ("Friday", ("fri",)),
        (["thu", "mon"], ("mon", "thu")),
        ("mon,fri", ("mon", "fri")),
    ],
)
def test_parse_days(spec: Any, days: tuple[str, ...]) -> None:
    assert set(cfg.parse_days(spec)) == set(days)


def test_bad_slot_and_days_rejected() -> None:
    with pytest.raises(ValueError, match="day spec"):
        cfg.parse_days("someday")
    with pytest.raises(ValueError, match="cross midnight"):
        cfg.Slot("late", ("fri",), "22:00", "02:00").validate()
    with pytest.raises(ValueError, match="HH:MM"):
        cfg.Slot("x", ("fri",), "7am", "09:00").validate()
    with pytest.raises(ValueError, match="lower-case"):
        cfg.Slot("Bad Name", ("fri",), "07:00", "09:00").validate()


def test_defaults_are_morning_and_friday_night(paths: HubPaths) -> None:
    config = cfg.load_config(paths)
    assert config.repos == []
    assert [(s.name, s.days) for s in config.slots] == [
        ("morning", cfg.DAYS),
        ("friday-night", ("fri",)),
    ]


def test_repo_add_round_trips_with_home_shortened(paths: HubPaths, repo: Path) -> None:
    cfg.add_repo(paths, repo, branch="feat")
    cfg.add_repo(paths, repo, branch="feat", project="other")  # replaces, no duplicate
    raw = cfg.config_path(paths).read_text()
    assert '"path": "~/app"' in raw
    loaded = cfg.load_config(paths)
    assert loaded.repos == [cfg.RepoSpec(repo.resolve(), "feat", "other")]
    assert cfg.remove_repo(paths, repo)
    assert not cfg.remove_repo(paths, repo)


def test_repo_add_needs_git(paths: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a git repository"):
        cfg.add_repo(paths, tmp_path)


def test_set_and_remove_slot(paths: HubPaths) -> None:
    cfg.set_slot(paths, cfg.Slot("lunch", cfg.parse_days("weekdays"), "12:30", "14:00"))
    names = [s.name for s in cfg.load_config(paths).slots]
    assert names == ["morning", "friday-night", "lunch"]
    assert '"days": "weekdays"' in cfg.config_path(paths).read_text()
    assert cfg.remove_slot(paths, "morning")
    assert [s.name for s in cfg.load_config(paths).slots] == ["friday-night", "lunch"]


# ---- slots -------------------------------------------------------------------
def test_due_slots_morning_daily_friday_night_only_friday() -> None:
    config = cfg.BriefConfig()
    assert slots.due_slots(config, {}, SAT_MORNING) == ["morning"]
    assert slots.due_slots(config, {}, FRI_NIGHT) == ["friday-night"]
    assert slots.due_slots(config, {}, FRI_NOON) == []
    assert slots.due_slots(config, {}, dt.datetime(2026, 11, 14, 21, 0)) == []
    assert slots.due_slots(config, {}, dt.datetime(2026, 11, 14, 4, 59)) == []


def test_slot_delivered_once_per_day() -> None:
    config, state = cfg.BriefConfig(), {}
    slots.mark_done(state, ["morning"], SAT_MORNING)
    assert slots.due_slots(config, state, SAT_MORNING.replace(hour=11)) == []
    assert slots.due_slots(config, state, SAT_MORNING + dt.timedelta(days=1)) == [
        "morning"
    ]


def test_next_slot() -> None:
    config = cfg.BriefConfig()
    assert slots.next_slot(config, FRI_NOON) == (
        "friday-night",
        dt.datetime(2026, 11, 13, 18, 0),
    )
    assert slots.next_slot(config, FRI_NIGHT) == (
        "morning",
        dt.datetime(2026, 11, 14, 5, 0),
    )


# ---- facts: git ----------------------------------------------------------------
def test_git_facts_on_checked_out_branch(repo: Path) -> None:
    (repo / "dirty.txt").write_text("x")
    items, notes = facts.git_items(repo, "feat", "feat")
    kinds = [i.type for i in items]
    assert kinds.count("unpushed") == 1
    assert kinds.count("uncommitted") == 1
    assert [i.text for i in items if i.type == "marker"] == [
        "c.py: # TODO: handle errors"
    ]
    assert notes == []


def test_git_facts_for_branch_not_checked_out(repo: Path) -> None:
    (repo / "dirty.txt").write_text("x")
    _git(repo, "stash", "-u", "-q")
    _git(repo, "checkout", "-q", "main")
    (repo / "other.txt").write_text("x")
    items, notes = facts.git_items(repo, "feat", "main")
    kinds = [i.type for i in items]
    assert "uncommitted" not in kinds  # main's change is not feat's work
    assert kinds.count("unpushed") == 1
    assert kinds.count("stash") == 1
    assert any("checked out" in n for n in notes)


def test_git_facts_no_upstream_and_missing_branch(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "local-only")
    items, _ = facts.git_items(repo, "local-only", "local-only")
    assert "no-upstream" in [i.type for i in items]
    items, _ = facts.git_items(repo, "nope", "local-only")
    assert [i.type for i in items] == ["repo-error"]


def test_unrelated_history_is_a_note_not_silence(repo: Path) -> None:
    _git(repo, "checkout", "-q", "--orphan", "island")
    _commit(repo, "d.py", "# FIXME later\n", "island")
    items, notes = facts.git_items(repo, "island", "island")
    assert "marker" not in [i.type for i in items]
    assert any("shares no history" in n for n in notes)


# ---- facts: work log and hub ---------------------------------------------------
def test_work_items_scoped_to_branch(paths: HubPaths) -> None:
    now = dt.datetime(2026, 11, 14, 8, 0)
    worklog.start_item(
        paths,
        "On feat",
        "app",
        branch="feat",
        next_steps=["do x"],
        gaps=["is y right?"],
        agent="t",
        now=now,
    )
    worklog.start_item(paths, "On main", "app", branch="main", agent="t", now=now)
    old = worklog.start_item(
        paths, "Old", "app", branch="feat", agent="t", now=now - dt.timedelta(days=5)
    )
    items, notes = facts.work_items(paths, "app", "feat", now)
    by_type = {i.type: i.text for i in items}
    assert "On feat" in by_type["in-progress"]
    assert old["id"] in by_type["stale"]
    assert "do x" in by_type["next-step"] and "is y right?" in by_type["gap"]
    assert not any("On main" in i.text for i in items)
    assert notes == ["1 open work item(s) on other branches left out"]
    everything, _ = facts.work_items(paths, "app", None, now)
    assert any("On main" in i.text for i in everything)


def test_hub_items(paths: HubPaths) -> None:
    todo.add_item(paths, "Approve the hook", "workgraph agents pending apply x")
    add_lesson(paths, "rules", "forgot the tests", "run them")
    kinds = [i.type for i in facts.hub_items(paths)]
    assert kinds == ["human-step", "lesson"]


def test_hub_items_list_open_health_issues_newest_first(paths: HubPaths) -> None:
    from workgraph.agents.health import issues

    def entry(iid: str, state: str, last: str) -> issues.Entry:
        return issues.Entry(
            iid, "study", "pack-missing", f"text {iid}", state, last=last
        )

    issues.save(
        paths,
        {
            "a1": entry("a1", "open", "2026-12-10T10:00:00"),
            "b2": entry("b2", "reopened", "2026-12-14T10:00:00"),
            "c3": entry("c3", "quiet", "2026-12-14T11:00:00"),
            "d4": entry("d4", "fixed", "2026-12-14T12:00:00"),
        },
    )
    got = [i for i in facts.hub_items(paths) if i.type == "health"]
    assert [i.text for i in got] == [
        "`b2` [study] text b2 (came back)",
        "`a1` [study] text a1",
    ]
    assert got[0].command == "workgraph agents health brief b2"


def test_collect_and_render(paths: HubPaths, repo: Path) -> None:
    config = cfg.BriefConfig(repos=[cfg.RepoSpec(repo, "feat")])
    worklog.start_item(
        paths, "Ship feat", "app", branch="feat", agent="t", now=SAT_MORNING
    )
    got = facts.collect(paths, config, SAT_MORNING)
    assert got.counts()["unpushed"] == 1 and got.counts()["in-progress"] == 1
    text = facts.render_facts(got)
    assert "## app (branch `feat`)" in text
    assert "### Commits not pushed (1)" in text
    assert "## Hub (all projects)" in text
    compact = facts.render_compact(got)
    assert "unpushed (1):" in compact and "other counts: marker 1" in compact


def test_missing_repo_is_reported(paths: HubPaths, tmp_path: Path) -> None:
    config = cfg.BriefConfig(repos=[cfg.RepoSpec(tmp_path / "gone")])
    got = facts.collect(paths, config, SAT_MORNING)
    assert got.repos[0].items[0].type == "repo-error"


# ---- local model only ------------------------------------------------------------
def test_router_never_picks_a_cloud_tag() -> None:
    cloud = model_from({"name": "gpt-oss:120b-cloud", "size": 1 * GB}, SHOW)
    local = model_from({"name": "small:4b", "size": 4 * GB}, SHOW)
    settings = policy.Settings(max_model_gb=8)
    assert route("summarise", [cloud], settings, AC).model is None
    assert route("summarise", [cloud, local], settings, AC).model == "small:4b"


def test_summary_uses_local_model_and_marks_unknown_ids(paths: HubPaths) -> None:
    rt = FakeOllama()
    rt.reply = "\n".join(f"Do thing {n} [next-step]" for n in range(20))
    rt.reply += "\nClaim `deadbeef` [next-step]"
    got = summarise(paths, "Facts: thing 1", sources="thing 1 2 3", rt=rt, power=AC)
    assert got.model and got.text.count("[next-step]") == 12  # capped
    rt.reply = "Claim `deadbeef1` now [next-step]"
    got = summarise(paths, "Facts: x", rt=rt, power=AC)
    assert "deadbeef1" in got.text and "⚠" in got.text


def test_summary_failure_gives_reason(paths: HubPaths) -> None:
    got = summarise(paths, "x", rt=FakeOllama(names=[]), power=AC)
    assert got.model is None and "no local model" in got.reason


# ---- runs ------------------------------------------------------------------------
def _setup(paths: HubPaths, repo: Path) -> None:
    cfg.add_repo(paths, repo, branch="feat")


def test_scheduled_run_writes_once_per_slot(paths: HubPaths, repo: Path) -> None:
    _setup(paths, repo)
    sent: list[tuple[str, str]] = []
    rt = FakeOllama()
    rt.reply = "Push app [unpushed]"

    def run(now: dt.datetime) -> runner.RunResult:
        return runner.run_scheduled(
            paths,
            now=now,
            present=lambda *_: True,
            notifier=lambda t, m: sent.append((t, m)) is None,
            rt=rt,
            power=AC,
        )

    first = run(SAT_MORNING)
    assert first.status == "written" and first.slots == ["morning"]
    text = runner.output_path(paths).read_text()
    assert "Pending work: morning" in text and "local-draft by `small:4b`" in text
    assert sent and "morning" in sent[0][0] and "1 commits not pushed" in sent[0][1]
    assert len(list(runner.history_dir(paths).glob("*-morning.md"))) == 1
    again = run(SAT_MORNING.replace(hour=10))
    assert again.status == "skipped" and again.reason == "no slot due"
    assert slots.load_state(paths)["last_skip"]["reason"] == "no slot due"
    assert run(FRI_NIGHT).slots == ["friday-night"]


def test_scheduled_run_waits_for_the_user(paths: HubPaths, repo: Path) -> None:
    _setup(paths, repo)
    away = runner.run_scheduled(paths, now=SAT_MORNING, present=lambda *_: False)
    assert away.status == "skipped" and "nobody at the machine" in away.reason
    assert slots.due_slots(
        cfg.load_config(paths), slots.load_state(paths), SAT_MORNING
    ) == ["morning"]
    assert not runner.output_path(paths).exists()


def test_scheduled_run_honours_no_model(paths: HubPaths, repo: Path) -> None:
    _setup(paths, repo)
    got = runner.run_scheduled(
        paths,
        now=SAT_MORNING,
        present=lambda *_: True,
        notifier=lambda *_: True,
        rt=FakeOllama(),
        power=AC,
        use_model=False,
    )
    assert got.status == "written" and "turned off" in got.summary


def test_scheduled_run_without_repos_skips(paths: HubPaths) -> None:
    got = runner.run_scheduled(paths, now=SAT_MORNING, present=lambda *_: True)
    assert got.status == "skipped" and "no repos" in got.reason


def test_run_now_without_model_and_model_down(paths: HubPaths, repo: Path) -> None:
    _setup(paths, repo)
    got = runner.run_now(paths, use_model=False, now=SAT_MORNING)
    assert got.status == "written" and "turned off" in got.summary
    got = runner.run_now(paths, now=SAT_MORNING, rt=FakeOllama(names=[]), power=AC)
    assert "no local model" in got.summary
    assert "The facts below are complete" in runner.output_path(paths).read_text()


def test_history_is_pruned(paths: HubPaths, repo: Path) -> None:
    _setup(paths, repo)
    hist = runner.history_dir(paths)
    hist.mkdir(parents=True)
    for n in range(runner.HISTORY_KEEP + 5):
        (hist / f"2020-01-01-{n:04d}-x.md").write_text("old")
    runner.run_now(paths, use_model=False, now=SAT_MORNING)
    assert len(list(hist.glob("*.md"))) == runner.HISTORY_KEEP


# ---- macOS bits ------------------------------------------------------------------
def test_wait_for_user_polls_until_input() -> None:
    idles = iter([900.0, 900.0, 3.0])
    naps: list[float] = []
    assert macos.wait_for_user(300, 600, idle=lambda: next(idles), sleep=naps.append)
    assert naps == [20, 20]


def test_wait_for_user_gives_up_and_unknown_counts_as_present() -> None:
    assert not macos.wait_for_user(300, 40, idle=lambda: 900.0, sleep=lambda _: None)
    assert macos.wait_for_user(300, 40, idle=lambda: None, sleep=lambda _: None)


def test_plist_runs_every_half_hour_after_wake_and_login(paths: HubPaths) -> None:
    data = plistlib.loads(
        schedule.render_plist(paths, ["/x/workgraph", "agents", "brief"]).encode()
    )
    assert data["Label"] == schedule.LABEL
    assert data["RunAtLoad"] is True
    assert data["StartCalendarInterval"] == [{"Minute": 0}, {"Minute": 30}]
    assert "/usr/sbin" in data["EnvironmentVariables"]["PATH"]
    assert "KeepAlive" not in data


# ---- CLI -------------------------------------------------------------------------
def test_cli_repo_slot_and_run(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    parser = argparse.ArgumentParser()
    brief_cli.add_brief_parser(parser.add_subparsers(dest="command"))

    def call(*argv: str) -> int:
        return brief_cli.cmd_brief(parser.parse_args(["brief", *argv]), paths)

    assert call("repo", "add", str(repo), "--branch", "feat") == 0
    assert (
        call(
            "slot",
            "set",
            "evening",
            "--days",
            "weekdays",
            "--from",
            "18:00",
            "--to",
            "20:00",
        )
        == 0
    )
    assert call("run", "--no-model") == 0
    assert "brief written" in capsys.readouterr().out
    assert call("status", "--json") == 0
    assert '"branch": "feat"' in capsys.readouterr().out
    assert call("repo", "remove", "/nowhere") == 1
