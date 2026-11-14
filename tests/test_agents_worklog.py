# SPDX-License-Identifier: Apache-2.0
"""Shared work log (product plan C2)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, worklog

T0 = dt.datetime(2026, 11, 9, 10, 0, tzinfo=dt.UTC)


def at(minutes: int) -> dt.datetime:
    return T0 + dt.timedelta(minutes=minutes)


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    return paths


def _start(hub: HubPaths, title: str = "Fix login", agent: str = "claude") -> str:
    item = worklog.start_item(hub, title, "demo", agent=agent, now=T0)
    return str(item["id"])


def _cli(hub: HubPaths, argv: list[str], now: dt.datetime = T0) -> int:
    parser = argparse.ArgumentParser()
    worklog.add_work_parser(parser.add_subparsers(dest="agents_command"))
    return worklog.cmd_work(parser.parse_args(argv), hub, now=now)


def test_start_log_next_done_and_close(hub: HubPaths) -> None:
    iid = _start(hub)
    path = worklog.worklog_root(hub) / "demo" / f"{iid}.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    worklog.log_item(
        hub,
        iid,
        done=["read code"],
        next_steps=["write test", "fix bug"],
        gaps=["prod config unverified"],
        agent="claude",
        now=at(5),
    )
    with pytest.raises(ValueError, match="open next step"):
        worklog.set_status(hub, iid, "done", agent="claude", now=at(6))
    assert (
        worklog.next_done(hub, iid, 2, agent="claude", now=at(7))["text"] == "fix bug"
    )
    with pytest.raises(ValueError, match="does not exist"):
        worklog.next_done(hub, iid, 2, agent="claude", now=at(7))
    worklog.next_done(hub, iid, 1, agent="claude", now=at(8))
    item = worklog.set_status(hub, iid, "done", agent="claude", now=at(9))
    assert item["status"] == "done" and item["claim_expires"] == ""
    assert [d["text"] for d in item["done"]] == ["read code", "fix bug", "write test"]
    assert worklog.open_items(hub, "demo") == []


def test_blocked_reason_and_reopen_by_claim(hub: HubPaths) -> None:
    iid = _start(hub)
    item = worklog.set_status(
        hub, iid, "blocked", reason="needs VPN", agent="claude", now=at(1)
    )
    assert item["blocked_reason"] == "needs VPN" and not worklog.claim_live(item, at(1))
    item, _ = worklog.claim_item(hub, iid, agent="cursor", now=at(2))
    assert item["status"] == "in-progress" and item["blocked_reason"] == ""


def test_claim_refused_while_fresh_then_expires(hub: HubPaths) -> None:
    iid = _start(hub, agent="claude")
    with pytest.raises(ValueError, match="claimed by claude"):
        worklog.claim_item(hub, iid, agent="cursor", now=at(119))
    item, _ = worklog.claim_item(hub, iid, agent="cursor", now=at(121))
    assert item["owner"] == "cursor"
    assert not any("took over" in n["text"] for n in item["notes"])
    # Re-claiming your own item is always allowed.
    worklog.claim_item(hub, iid, agent="cursor", now=at(122))


def test_force_takeover_is_recorded(hub: HubPaths) -> None:
    iid = _start(hub, agent="claude")
    item, _ = worklog.claim_item(hub, iid, force=True, agent="codex", now=at(10))
    assert item["owner"] == "codex"
    assert item["notes"][-1]["text"] == "codex took over from claude (claim --force)"
    assert item["history"][-1]["forced"] is True


def test_log_by_owner_extends_claim(hub: HubPaths) -> None:
    iid = _start(hub, agent="claude")
    worklog.log_item(hub, iid, notes=["still here"], agent="claude", now=at(100))
    with pytest.raises(ValueError, match="claimed"):
        worklog.claim_item(hub, iid, agent="cursor", now=at(200))


def test_file_overlap_warning(hub: HubPaths) -> None:
    mine = _start(hub, "Feature A", agent="claude")
    worklog.log_item(hub, mine, files=["src/app/"], agent="claude", now=at(1))
    other = _start(hub, "Feature B", agent="gemini")
    worklog.log_item(
        hub, other, files=["docs/x.md", "src/app/main.py"], agent="gemini", now=at(1)
    )
    worklog.set_status(hub, other, "open", agent="gemini", now=at(2))
    _, warnings = worklog.claim_item(hub, other, agent="cursor", now=at(4))
    assert len(warnings) == 1
    assert (
        "claude" in warnings[0]
        and mine in warnings[0]
        and "src/app/main.py" in warnings[0]
    )
    # Once claude's claim lapses there is nothing to warn about.
    _, warnings = worklog.claim_item(hub, other, agent="cursor", now=at(200))
    assert warnings == []


@pytest.mark.parametrize(
    "text",
    [
        "mysql -u cms --password=hunter2secret",
        "export API_KEY=abcd1234efgh",
        "psql postgres://app:s3cretpw@db.example/x",
    ],
)
def test_secret_looking_text_is_refused(hub: HubPaths, text: str) -> None:
    with pytest.raises(ValueError, match="secret"):
        worklog.start_item(hub, text, "demo", agent="claude", now=T0)
    iid = _start(hub)
    with pytest.raises(ValueError, match="secret"):
        worklog.log_item(hub, iid, notes=[text], agent="claude", now=T0)
    assert worklog.get_item(hub, iid)["notes"] == []


def test_control_chars_and_bad_ids_are_refused(hub: HubPaths) -> None:
    with pytest.raises(ValueError, match="control"):
        worklog.start_item(hub, "a\x07b", "demo", agent="claude", now=T0)
    with pytest.raises(ValueError, match="not a work item id"):
        worklog.get_item(hub, "../../etc")
    with pytest.raises(ValueError, match="no work item"):
        worklog.get_item(hub, "deadbeef")


def test_open_md_is_regenerated(hub: HubPaths) -> None:
    iid = _start(hub, "Fix login")
    open_md = worklog.worklog_root(hub) / "demo" / "OPEN.md"
    worklog.log_item(hub, iid, next_steps=["write test"], agent="claude", now=at(1))
    text = open_md.read_text()
    assert "Fix login" in text and "1. write test" in text
    worklog.next_done(hub, iid, 1, agent="claude", now=at(2))
    worklog.set_status(hub, iid, "done", agent="claude", now=at(3))
    assert "Nothing open." in open_md.read_text()


def test_old_handoff_item_still_works(hub: HubPaths) -> None:
    """An item in the exact shape ~/.agents/bin/handoff writes."""
    folder = worklog.worklog_root(hub) / "demo"
    folder.mkdir(parents=True)
    old = {
        "id": "a1b2c3d4",
        "project": "demo",
        "title": "Old task",
        "ticket": "OMDR-1",
        "status": "in-progress",
        "owner": "codex",
        "claim_expires": at(60).isoformat(timespec="seconds"),
        "branch": "main",
        "repo_path": "/x/demo",
        "created": T0.isoformat(timespec="seconds"),
        "created_by": "codex",
        "done": [{"text": "step one", "by": "codex", "at": T0.isoformat()}],
        "next": [
            {"text": "step two", "by": "codex", "at": T0.isoformat(), "done": False}
        ],
        "gaps": [],
        "files": ["src/a.py"],
        "notes": [],
        "history": [{"at": T0.isoformat(), "by": "codex", "event": "start"}],
        "updated": T0.isoformat(timespec="seconds"),
    }
    (folder / "a1b2c3d4.json").write_text(json.dumps(old))
    assert worklog.claim_live(old, at(30)) and not worklog.claim_live(old, at(61))
    with pytest.raises(ValueError, match="claimed by codex"):
        worklog.claim_item(hub, "a1b2c3d4", agent="claude", now=at(30))
    item, _ = worklog.claim_item(hub, "a1b2c3d4", agent="claude", now=at(61))
    assert item["claimed_at"] and item["claim_expires"]  # both kept for the old script
    worklog.next_done(hub, "a1b2c3d4", 1, agent="claude", now=at(62))
    item = worklog.set_status(hub, "a1b2c3d4", "done", agent="claude", now=at(63))
    assert set(old) <= set(item)


def test_agent_name_detection() -> None:
    assert worklog.agent_name({"WORKGRAPH_AGENT": "me", "HANDOFF_AGENT": "x"}) == "me"
    assert worklog.agent_name({"HANDOFF_AGENT": "x", "CLAUDECODE": "1"}) == "x"
    assert worklog.agent_name({"CLAUDECODE": "1"}) == "claude"
    assert worklog.agent_name({"CURSOR_TRACE_ID": "1"}) == "cursor"
    assert worklog.agent_name({"CODEX_HOME": "1"}) == "codex"
    assert worklog.agent_name({"GEMINI_API": "1"}) == "gemini"
    assert worklog.agent_name({}) == "unknown"


def test_project_name_outside_git(tmp_path: Path) -> None:
    folder = tmp_path / "my project"
    folder.mkdir()
    assert worklog.project_name(folder) == "my-project"
    assert worklog.project_name(explicit="a/b") == "a-b"


def test_session_block_and_stale(hub: HubPaths) -> None:
    ids = []
    for n in range(10):
        item = worklog.start_item(hub, f"task {n}", "demo", agent="claude", now=at(n))
        ids.append(item["id"])
    worklog.log_item(
        hub, ids[0], next_steps=["first thing"], agent="claude", now=at(20)
    )
    block = worklog.session_block(hub, "demo", now=at(30))
    lines = block.splitlines()
    assert len(lines) == worklog.SESSION_LINES
    assert lines[0].startswith(ids[0]) and "next: first thing" in lines[0]
    assert lines[-1].startswith("... and 3 more")
    assert worklog.session_block(hub, "other") == ""
    stale = worklog.stale_items(hub, 3, now=at(19) + dt.timedelta(days=3))
    assert ids[0] not in {i["id"] for i in stale} and len(stale) == 9
    with pytest.raises(ValueError):
        worklog.open_items(hub)
    assert len(worklog.open_items(hub, everywhere=True)) == 10


def test_cli_round_trip(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKGRAPH_AGENT", "claude")
    assert (
        _cli(
            hub, ["work", "--project", "demo", "start", "Ship it", "--ticket", "FMP-1"]
        )
        == 0
    )
    iid = capsys.readouterr().out.strip()
    assert (
        _cli(hub, ["work", "log", iid, "--next", "a", "--next", "b", "--file", "x.py"])
        == 0
    )
    assert _cli(hub, ["work", "status", iid, "done"]) == 1
    assert "open next step" in capsys.readouterr().err
    assert _cli(hub, ["work", "next-done", iid, "1"]) == 0
    assert _cli(hub, ["work", "--project", "demo", "list"]) == 0
    out = capsys.readouterr().out
    assert iid in out and "next:1" in out and "claude*" in out
    assert _cli(hub, ["work", "--project", "demo", "resume"]) == 0
    assert "1. b" in capsys.readouterr().out
    assert _cli(hub, ["work", "show", iid]) == 0
    assert "ticket FMP-1" in capsys.readouterr().out
    monkeypatch.setenv("WORKGRAPH_AGENT", "cursor")
    assert _cli(hub, ["work", "claim", iid]) == 1
    assert _cli(hub, ["work", "claim", iid, "--force"]) == 0
    assert _cli(hub, ["work", "next-done", iid, "1"]) == 0
    assert _cli(hub, ["work", "status", iid, "done"]) == 0
    assert (
        _cli(hub, ["work", "--project", "demo", "list", "--all", "--everywhere"]) == 0
    )
    assert "done" in capsys.readouterr().out


# ---- product plan v3 D1: machine interface, hub project ------------------------
def test_start_records_next_files_gaps_in_one_call(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKGRAPH_AGENT", "claude")
    argv = ["work", "--project", "demo", "start", "Ship it", "--json"]
    argv += ["--next", "a", "--next", "b", "--file", "x.py", "--gap", "unsure"]
    assert _cli(hub, argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["project"] == "demo" and out["status"] == "in-progress"
    assert out["next"] == 2
    item = worklog.get_item(hub, out["id"])
    assert [n["text"] for n in item["next"]] == ["a", "b"]
    assert item["files"] == ["x.py"] and item["gaps"][0]["text"] == "unsure"


def test_long_title_error_names_limit_and_trim_keeps_full_text(hub: HubPaths) -> None:
    long = "word " * 60
    with pytest.raises(ValueError, match=r"title is 299 characters; the limit is 200"):
        worklog.start_item(hub, long, "demo", agent="claude", now=T0)
    item = worklog.start_item(hub, long, "demo", agent="claude", title_trim=True)
    assert len(item["title"]) <= worklog.MAX_TITLE
    assert item["title"].endswith("word…")
    assert item["next"][0]["text"] == long.strip()


def test_json_on_every_subcommand_and_errors(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKGRAPH_AGENT", "claude")
    iid = _start(hub)
    for argv in (
        ["work", "log", iid, "--next", "x", "--json"],
        ["work", "show", iid, "--json"],
        ["work", "claim", iid, "--json"],
        ["work", "next-done", iid, "1", "--json"],
        ["work", "status", iid, "blocked", "--reason", "waiting", "--json"],
        ["work", "--project", "demo", "list", "--json"],
        ["work", "--project", "demo", "resume", "--json"],
    ):
        assert _cli(hub, argv) == 0, argv
        json.loads(capsys.readouterr().out)
    assert _cli(hub, ["work", "show", "nope1234", "--json"]) == 1
    assert "no work item" in json.loads(capsys.readouterr().out)["error"]


def test_hub_folder_and_aliases_resolve_to_hub(hub: HubPaths, tmp_path: Path) -> None:
    sub = hub.agents_dir / "skills"
    sub.mkdir()
    assert worklog.resolve_project(sub, hub_dir=hub.agents_dir) == ("hub", "")
    for alias in ("agents", "agent-hub", "Agents"):
        assert worklog.project_name(explicit=alias) == "hub"
    other = tmp_path / "loose"
    other.mkdir()
    name, warning = worklog.resolve_project(other, hub_dir=hub.agents_dir)
    assert name == "loose" and "not inside a git repository" in warning


def test_alias_folders_move_into_hub_once_with_backup(hub: HubPaths) -> None:
    a = worklog.start_item(hub, "one", "x1", agent="claude", now=T0)
    b = worklog.start_item(hub, "two", "x2", agent="claude", now=T0)
    root = worklog.worklog_root(hub)
    (root / "x1").rename(root / "agents")  # as older tools filed them
    (root / "x2").rename(root / "agent-hub")
    assert worklog.start_item(hub, "new", "agents", agent="c")["project"] == "hub"
    assert sorted(worklog.migrate_hub_aliases(hub)) == sorted([a["id"], b["id"]])
    assert not (root / "agents").exists() and not (root / "agent-hub").exists()
    assert worklog.get_item(hub, a["id"])["project"] == "hub"
    backups = list(hub.backups_dir.glob("*-worklog-hub/agents/*.json"))
    assert backups and backups[0].name == f"{a['id']}.json"
    assert worklog.migrate_hub_aliases(hub) == []


def test_project_flag_works_before_and_after_subcommand(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKGRAPH_AGENT", "claude")
    _start(hub)
    capsys.readouterr()
    for argv in (
        ["work", "--project", "demo", "list", "--json"],
        ["work", "list", "--project", "demo", "--json"],
    ):
        assert _cli(hub, argv) == 0
        assert json.loads(capsys.readouterr().out)["project"] == "demo"
