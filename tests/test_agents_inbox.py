# SPDX-License-Identifier: Apache-2.0
"""The prioritised inbox over every queue (ADR-0109): merge, order, archive and
restore, adapters that survive a missing or broken store, and the one
session-start line."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pytest

from workgraph.agents import review, todo
from workgraph.agents.context import HubPaths
from workgraph.agents.inbox import build as inbox
from workgraph.agents.inbox import cli as inbox_cli
from workgraph.agents.inbox import sources, store
from workgraph.agents.inbox.model import (
    DECISION,
    DEFECT,
    IDEA,
    REVIEW,
    STEP,
    Item,
    group,
    kind,
    merge,
    ordered,
    select,
)
from workgraph.agents.lessons import add_lesson

DAY = 86400.0
CHEAP = [s for s in sources.SOURCES if not s.slow]


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _item(
    source: str,
    iid: str,
    prio: int = REVIEW,
    age: float = 0.0,
    *keys: str,
    title: str = "",
) -> Item:
    return Item(
        source, iid, title or f"{source} {iid}", prio, age, f"run {iid}", keys=keys
    )


# ---- merge -----------------------------------------------------------------------
def test_the_same_item_in_two_queues_is_merged_once() -> None:
    items = [
        _item("todo", "abc", STEP, 3, "todo:abc"),
        _item("hub-review", "abc", STEP, 1, "todo:abc"),
        _item("lessons", "l1", REVIEW, 9, "lesson:l1"),
        _item("feedback", "rules", DECISION, 2, "lesson:l1"),
    ]
    out = merge(items)
    assert len(out) == 2
    by = {i.source: i for i in out}
    # the most urgent member leads; age is the oldest member's
    assert by["feedback"].sources == ["feedback", "lessons"]
    assert by["feedback"].priority == DECISION and by["feedback"].age_days == 9
    assert set(by["todo"].refs) == {"todo:abc", "hub-review:abc"}


def test_a_title_merges_across_queues_but_never_inside_one() -> None:
    t = "title:check one newer prod tag against the record"
    out = merge(
        [
            _item("work", "w1", REVIEW, 1, t),
            _item("work", "w2", REVIEW, 2, t),
            _item("todo", "t1", STEP, 1, "title:register the read only mcp servers"),
            _item("work", "w3", REVIEW, 1, "title:register the read only mcp servers"),
        ]
    )
    assert len(out) == 3  # w1 and w2 stay apart: same template, different work
    joined = next(i for i in out if len(i.sources) == 2)
    assert joined.sources == ["todo", "work"]


def test_merge_is_transitive_over_shared_keys() -> None:
    out = merge(
        [
            _item("a", "1", REVIEW, 0, "k:x"),
            _item("b", "2", REVIEW, 0, "k:x", "k:y"),
            _item("c", "3", REVIEW, 0, "k:y"),
        ]
    )
    assert len(out) == 1 and out[0].sources == ["a", "b", "c"]


# ---- order and filters ------------------------------------------------------------
def test_order_is_priority_then_oldest_first() -> None:
    items = [
        _item("evolve", "i", IDEA, 90),
        _item("lessons", "new", REVIEW, 1),
        _item("lessons", "old", REVIEW, 40),
        _item("todo", "s", STEP, 0),
        _item("learn", "d", DECISION, 0),
        _item("health", "x", DEFECT, 0),
    ]
    assert [i.id for i in ordered(items)] == ["x", "d", "s", "old", "new", "i"]


def test_select_by_source_and_age() -> None:
    items = merge([_item("todo", "a", STEP, 10), _item("lessons", "b", REVIEW, 2)])
    assert [i.id for i in select(items, sources=["todo"])] == ["a"]
    assert [i.id for i in select(items, older=5)] == ["a"]
    assert len(select(items)) == 2


# ---- archive and restore -----------------------------------------------------------
def test_archive_is_off_by_default(paths: HubPaths) -> None:
    items = merge([_item("todo", "old", STEP, 400)])
    kept, moved = store.apply_archive(paths, items, store.load_config(paths), "s")
    assert moved == 0 and len(kept) == 1
    assert not store.archive_path(paths).exists()


def test_archive_moves_old_items_out_and_restore_brings_them_back(
    paths: HubPaths,
) -> None:
    cfg = store.Config(archive_after_days=30)
    store.save_config(paths, cfg)
    items = merge([_item("todo", "old", STEP, 45), _item("todo", "new", STEP, 2)])
    kept, moved = store.apply_archive(paths, items, store.load_config(paths), "t1")
    assert moved == 1 and [i.id for i in kept] == ["new"]
    assert list(store.load_archive(paths)) == ["todo:old"]
    # restore: back in the inbox, the archive entry stays (never deleted)
    assert store.restore(paths, ["todo:old"], "t2") == ["todo:old"]
    row = store.load_archive(paths)["todo:old"]
    assert row["archived_at"] == "t1" and row["restored_at"] == "t2"
    kept, moved = store.apply_archive(paths, items, cfg, "t3")
    assert moved == 0 and {i.id for i in kept} == {"old", "new"}  # not re-archived


def test_restore_all_and_unknown_keys(paths: HubPaths) -> None:
    store.save_config(paths, store.Config(archive_after_days=1))
    items = merge([_item("todo", "a", STEP, 5), _item("lessons", "b", REVIEW, 5)])
    store.apply_archive(paths, items, store.load_config(paths), "t1")
    with pytest.raises(ValueError, match="not archived"):
        store.restore(paths, ["nope"], "t2")
    assert sorted(store.restore(paths, [], "t2", every=True)) == ["lessons:b", "todo:a"]


def test_archiving_never_touches_the_queue_store(paths: HubPaths) -> None:
    iid, _ = todo.add_item(paths, "Sign in to the VPN", command="vpn-up")
    before = todo.queue_path(paths).read_bytes()
    store.save_config(paths, store.Config(archive_after_days=1))
    box = inbox.build(paths, now=time.time() + 10 * DAY, names=["todo"])
    assert box.items == [] and box.hidden == 1 and box.archived_now == 1
    assert [i for i, _ in todo.list_items(paths)] == [iid]  # still open in its queue
    assert todo.queue_path(paths).read_bytes() == before


def test_a_broken_config_keeps_the_defaults(paths: HubPaths) -> None:
    store.config_path(paths).parent.mkdir(parents=True)
    store.config_path(paths).write_text("{not json")
    assert store.load_config(paths) == store.Config()
    store.config_path(paths).write_text(json.dumps({"archive_after_days": -3}))
    assert store.load_config(paths) == store.Config()


def test_an_old_session_key_is_ignored_and_keeps_the_archive_age(
    paths: HubPaths,
) -> None:
    """Configs from before 0.185 carry ``session`` (lines/full, ADR-0109 point
    8). It no longer exists: it must not reset the archive age, and the next
    save drops it."""
    store.config_path(paths).parent.mkdir(parents=True)
    store.config_path(paths).write_text(
        json.dumps({"archive_after_days": 30, "session": "lines"})
    )
    cfg = store.load_config(paths)
    assert cfg == store.Config(archive_after_days=30)
    store.save_config(paths, cfg)
    assert json.loads(store.config_path(paths).read_text()) == {
        "archive_after_days": 30
    }


# ---- adapters: missing and broken stores --------------------------------------------
@pytest.mark.parametrize("source", CHEAP, ids=[s.name for s in CHEAP])
def test_every_adapter_reads_a_missing_store_as_empty(
    paths: HubPaths, source: sources.Source
) -> None:
    got = sources.read_one(source, paths, time.time())
    assert got.error == "" and got.items == []


def _break_every_store(paths: HubPaths) -> None:
    a = paths.agents_dir
    for rel in (
        "todo/queue.json",
        "lessons/ledger.json",
        "worklog/p/w1.json",
        "evolve/ideas.json",
        "learn.json",
        "schedule.json",
        "schedule/state.json",
        "health/issues.json",
        "health/doctor.json",
        "inbox/cache.json",
    ):
        (a / rel).parent.mkdir(parents=True, exist_ok=True)
        (a / rel).write_text("{not json")
    (a / "evolve" / "runs").mkdir(parents=True, exist_ok=True)
    (a / "evolve" / "runs" / "2026-12-24.json").write_text("[1, 2")
    (a / "pending").mkdir(parents=True, exist_ok=True)
    (a / "pending" / "feedback-digest.md").write_bytes(b"1. `x\n\xff\xfe garbage")
    (a / "pending" / "hub-review.md").write_text(
        "## \n- \n- `\n## Doctor findings (1)\n- warn ["
    )


@pytest.mark.parametrize("source", CHEAP, ids=[s.name for s in CHEAP])
def test_every_adapter_survives_a_broken_store(
    paths: HubPaths, source: sources.Source
) -> None:
    _break_every_store(paths)
    got = sources.read_one(source, paths, time.time())  # never raises
    assert got.name == source.name
    assert got.error or isinstance(got.items, list)


@pytest.mark.parametrize("name", ["doctor", "health"])
def test_a_slow_adapter_that_fails_is_one_error_not_a_crash(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    todo.add_item(
        paths, "Approve the hook merge", command="workgraph agents pending list"
    )

    def boom(_p: HubPaths, _n: float) -> list[Item]:
        raise ValueError("store is corrupt")

    patched = tuple(
        sources.Source(s.name, boom, s.own_command, s.slow) if s.name == name else s
        for s in sources.SOURCES
    )
    monkeypatch.setattr(inbox, "SOURCES", patched)
    box = inbox.build(paths, names=[name, "todo"])
    errors = {r.name: r.error for r in box.reads}
    assert "store is corrupt" in errors[name]
    assert [i.source for i in box.items] == ["todo"]
    assert f"{name} ? (ValueError: store is corrupt)" in inbox.queue_line(box)


def test_a_broken_store_leaves_the_other_queues_readable(paths: HubPaths) -> None:
    add_lesson(paths, "rules", "Ran a write on prod", "Ask the developer first")
    todo.queue_path(paths).parent.mkdir(parents=True, exist_ok=True)
    todo.queue_path(paths).write_text("{not json")
    box = inbox.build(paths, names=["todo", "lessons"])
    assert [i.source for i in box.items] == ["lessons"]


# ---- adapters: real stores and the queue's own count ---------------------------
def test_adapters_count_what_their_queue_counts(paths: HubPaths) -> None:
    now = time.time()
    todo.add_item(paths, "Register the read-only MCP servers", command="apply.sh")
    todo.add_item(paths, "Rotate the token")
    add_lesson(paths, "rules", "Stored a command in a zsh variable", "Use a function")
    box = inbox.build(paths, now=now, names=["todo", "lessons"])
    counts = {r.name: r.count for r in box.reads}
    assert counts == {"todo": len(todo.list_items(paths)), "lessons": 1}
    step = next(i for i in box.items if i.source == "todo" and "Register" in i.title)
    assert step.priority == STEP and step.command.startswith("apply.sh")
    assert "workgraph agents todo done" in step.command


def test_hub_review_lines_merge_into_their_queue_and_stale_ones_drop(
    paths: HubPaths,
) -> None:
    iid, _ = todo.add_item(paths, "Rotate the token")
    review_text = "\n".join(
        [
            "# Hub review",
            "",
            "Generated 2026-12-24 09:39 by `workgraph agents review`. 4 item(s).",
            "",
            "## Top 5 by impact and age (1)",
            "",
            "- 40.0 [todo] Rotate -> `x`",
            "",
            "## Steps waiting for the developer (2)",
            "",
            f"- `{iid}` Rotate the token -> run it, then "
            f"`workgraph agents todo done {iid}`",
            "- `deadbeef` Closed long ago -> run it, then "
            "`workgraph agents todo done deadbeef`",
            "",
            "## Doctor findings (1)",
            "",
            "- warn [skills] x: 200 lines -> `workgraph agents lint`",
            "",
            "## Backup (1)",
            "",
            "- hub backup is not configured",
            "",
        ]
    )
    sources.review_file(paths).parent.mkdir(parents=True, exist_ok=True)
    sources.review_file(paths).write_text(review_text)
    raw = sources.review_items(paths, time.time())
    assert (
        len(raw) == sources.review_total(review_text) == 4
    )  # the top 5 is not counted
    box = inbox.build(paths, names=["todo", "hub-review"])
    assert box.stale == 1  # deadbeef left the todo queue
    titles = [i.title for i in box.items]
    assert any(t == "Rotate the token" for t in titles)
    merged = next(i for i in box.items if i.source == "todo")
    assert merged.sources == ["todo", "hub-review"]
    # doctor was not read, so its review line stays; backup has no queue of its own
    assert {i.priority for i in box.items if i.source == "hub-review"} == {STEP, REVIEW}


def test_feedback_digest_items_and_lesson_links(paths: HubPaths) -> None:
    path = sources.digest_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text(
        "# Feedback digest (2026-11-26)\n\n## Top 10 for a human\n\n"
        "1. `rules` score 89.61 (mistake 67) last 2026-11-26: "
        "lesson 8d46faad8c: An agent sent a request.\n"
        "2. `mcp:x` score 3.0 (refusal 2) last 2026-11-17: query-guard\n\n"
        "## Applied changes that did not stop the mistake (1)\n\n"
        "- lesson `abc1234567` came back\n"
    )
    items = sources.feedback_items(paths, time.time())
    assert [i.priority for i in items] == [DECISION, DECISION, DEFECT]
    assert "lesson:8d46faad8c" in items[0].keys


def test_health_doctor_issues_keep_the_doctor_level_and_merge(paths: HubPaths) -> None:
    import datetime as dt

    from workgraph.agents.health import status as health_status
    from workgraph.agents.health.issues import Found

    now = dt.datetime.now()
    found = [
        Found("skills", "doctor-warn", "x/SKILL.md: 200 lines (+3 more)", 4, now, now),
        Found(
            "study-pack", "gate-failed", "grounded", 1, now - dt.timedelta(days=2), now
        ),
    ]
    st = health_status.Status(now, 14, [health_status.Row("f", found=found)], {})
    orig = health_status.build
    try:
        health_status.build = lambda _p, days: st  # type: ignore[assignment]
        items = sources.health_items(paths, time.time())
    finally:
        health_status.build = orig  # type: ignore[assignment]
    warn = next(i for i in items if "doctor-warn" in i.title)
    assert warn.priority == REVIEW
    assert sources.doctor_key("skills", "x/SKILL.md: 200 lines") in warn.keys
    gate = next(i for i in items if "gate-failed" in i.title)
    assert gate.priority == DEFECT and gate.command.endswith(gate.id)


def test_fast_build_uses_the_cache_for_slow_queues(paths: HubPaths) -> None:
    cached = Item("health", "abc123", "study-pack: gate failed", DEFECT, 1.0, "cmd")
    store.save_cache(paths, "2026-12-24 10:00", {"health": [cached]})
    box = inbox.build(paths, fast=True)
    health = next(r for r in box.reads if r.name == "health")
    assert health.cached_at == "2026-12-24 10:00" and health.count == 1
    doctor = next(r for r in box.reads if r.name == "doctor")
    assert "not read yet" in doctor.error
    assert box.items[0].id == "abc123"


# ---- hook output ---------------------------------------------------------------------
def test_the_session_hook_prints_one_line_with_the_top_three(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(paths.home if paths.home.exists() else Path("/"))
    store.save_cache(
        paths,
        "s",
        {
            "health": [
                Item(
                    "health",
                    "h1",
                    "study-pack: gate failed: grounded",
                    DEFECT,
                    2.0,
                    "workgraph agents health brief h1",
                )
            ]
        },
    )
    for n in range(4):
        todo.add_item(paths, f"Developer step number {n}", command=f"step-{n}")
    add_lesson(paths, "rules", "Ran mvn on the laptop", "Never run mvn")
    text = review.session_text(paths)
    assert "\n" not in text
    assert text.startswith(
        "workgraph inbox: 6 item(s) wait for you; top 3: 1) [defect] "
    )
    assert "2) [step]" in text and "3) [step]" in text and "4)" not in text
    assert text.endswith("All: `workgraph agents inbox`.")


def test_the_session_hook_is_empty_when_nothing_waits(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert review.session_text(paths) == ""


def test_old_session_lines_are_gone(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0109 point 8: the per-queue lines left in 0.185; an old config file
    or the old env var still gets the one inbox line."""
    monkeypatch.chdir(paths.home if paths.home.exists() else Path("/"))
    monkeypatch.setenv("WORKGRAPH_SESSION_BLOCK", "lines")
    todo.add_item(paths, "Rotate the token")
    store.config_path(paths).parent.mkdir(parents=True, exist_ok=True)
    store.config_path(paths).write_text(json.dumps({"session": "lines"}))
    text = review.session_text(paths)
    assert text.startswith("workgraph inbox: 1 item(s) wait for you")
    assert "workgraph hub:" not in text


def test_session_line_folds_rows_of_one_kind_and_queue_into_one_row(
    paths: HubPaths,
) -> None:
    """Three "Secret files too open: <file>" rows took the whole top 3; now
    they are one row with a count, and the next kinds get the other slots."""
    cmd = "workgraph agents doctor --watch-modes on"
    items = [
        Item("health", "h1", "study-sites: timed-out", DEFECT, 9.0, "h brief h1"),
        *(
            Item(
                "hub-review",
                f"s{n}",
                f"Secret files too open: ~/f{n}",
                DEFECT,
                5 - n,
                cmd,
            )
            for n in range(3)
        ),
        Item("todo", "t1", "Sign in to the VPN", STEP, 1.0, "vpn-up"),
        Item("todo", "t2", "Rotate the token", STEP, 1.0, "rotate"),
    ]
    box = inbox.Inbox(items, [], "s")
    line = inbox.session_line(box)
    assert line.startswith("workgraph inbox: 6 item(s) wait for you; top 3: ")
    assert "1) [defect] study-sites: timed-out (`h brief h1`)" in line
    assert f"2) [defect] Secret files too open (3 items, first: ~/f0) (`{cmd}`)" in line
    assert "3) [step] Sign in to the VPN (`vpn-up`)" in line
    assert "~/f1" not in line and "4)" not in line


def test_group_keeps_queues_and_priorities_apart_and_picks_the_command() -> None:
    a = Item("todo", "1", "Secret files too open: a", DEFECT, 1.0, "x")
    b = Item("todo", "2", "Secret files too open: b", DEFECT, 1.0, "y")
    c = Item("hub-review", "3", "Secret files too open: c", DEFECT, 1.0, "x")
    d = Item("todo", "4", "Secret files too open: d", STEP, 1.0, "x")
    groups = group([a, c, b, d])
    assert [[i.id for i in g.items] for g in groups] == [["1", "2"], ["3"], ["4"]]
    assert groups[0].command == "workgraph agents inbox --source todo"
    assert groups[1].title == c.title and groups[1].command == "x"


@pytest.mark.parametrize(
    ("title", "want"),
    [
        ("Secret files too open: ~/a", "Secret files too open"),
        ("[skills] description too long", "[skills]"),
        ("Developer step number 1", "Developer step number 1"),
        ("  study-sites:  timed-out: x", "study-sites"),
    ],
)
def test_kind_is_the_tag_or_the_text_before_the_first_colon(
    title: str, want: str
) -> None:
    assert kind(title) == want


# ---- CLI --------------------------------------------------------------------------
def _args(**kw: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "inbox_command": None,
        "source": None,
        "older": None,
        "limit": 25,
        "json": False,
        "fast": False,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def test_cli_json_filters_and_weekly_digest(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    todo.add_item(paths, "Rotate the token")
    add_lesson(paths, "rules", "Ran mvn on the laptop", "Never run mvn")
    assert inbox_cli.cmd_inbox(_args(json=True, source=["todo,lessons"]), paths) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 2 and {q["name"] for q in data["queues"]} == {
        "todo",
        "lessons",
    }
    assert inbox_cli.cmd_inbox(_args(json=True, source=["lessons"]), paths) == 0
    assert [i["source"] for i in json.loads(capsys.readouterr().out)["items"]] == [
        "lessons"
    ]
    assert (
        inbox_cli.cmd_inbox(_args(source=["todo"], inbox_command="digest"), paths) == 0
    )
    text = store.digest_path(paths).read_text()
    assert "# Inbox weekly digest" in text and "- todo: 1" in text
    assert inbox_cli.cmd_inbox(_args(source=["nope"]), paths) == 2
    assert "unknown source nope" in capsys.readouterr().out


def test_cli_config_archive_and_restore(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    todo.add_item(paths, "Rotate the token")
    cfg = _args(inbox_command="config", archive_after="0")
    assert inbox_cli.cmd_inbox(cfg, paths) == 0
    assert "archive after: off" in capsys.readouterr().out
    store.save_config(paths, store.Config(archive_after_days=1))
    inbox.build(paths, now=time.time() + 5 * DAY, names=["todo"])
    assert inbox_cli.cmd_inbox(_args(inbox_command="archive"), paths) == 0
    assert "1 archived" in capsys.readouterr().out
    key = next(iter(store.load_archive(paths)))
    assert (
        inbox_cli.cmd_inbox(
            _args(inbox_command="restore", keys=[key], all=False), paths
        )
        == 0
    )
    assert (
        inbox_cli.cmd_inbox(_args(inbox_command="restore", keys=[], all=False), paths)
        == 2
    )
    assert inbox_cli.cmd_inbox(_args(inbox_command="archive"), paths) == 0
    assert "nothing archived" in capsys.readouterr().out
