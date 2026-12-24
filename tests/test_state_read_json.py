# SPDX-License-Identifier: Apache-2.0
"""``state.read_json`` (ADR-0102 addendum) and the hub stores that read
through it: missing, broken, old-version and concurrent-write cases per store,
and a valid file that loads and saves back byte for byte as before."""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from workgraph import report, state
from workgraph.agents import lessons, todo, worklog_store
from workgraph.agents.career.leads import boards
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues
from workgraph.agents.hub import career_store
from workgraph.agents.schedule import model as schedule
from workgraph.agents.study import siteindex_doctor, siteindex_watch

Reported = list[tuple[str, str, str]]


@pytest.fixture
def reported(monkeypatch: pytest.MonkeyPatch) -> Reported:
    """What ``report.exception`` was told (feature, what, handled)."""
    seen: Reported = []

    def fake(feature: str, what: str, exc: object = None, **kw: Any) -> None:
        seen.append((feature, what, str(kw.get("handled"))))

    monkeypatch.setattr(report, "exception", fake)
    return seen


def _corrupt(path: Path) -> list[Path]:
    return sorted(path.parent.glob(path.name + state.CORRUPT_SUFFIX + "*"))


# -- read_json itself ----------------------------------------------------------


def test_missing_file_gives_a_fresh_copy_of_the_default(tmp_path: Path) -> None:
    default: dict[str, list[int]] = {"a": []}
    got = state.read_json(tmp_path / "none.json", default=default)
    assert got == default and got is not default
    got["a"].append(1)
    assert default == {"a": []}


@pytest.mark.parametrize(
    "text",
    [
        '{"b": 1, "a": [1, 2.5, null, true], "s": "\\u00e9t\\u00e9"}\n',
        "[1, 2, 3]",
        '"just a string"',
        "null",
        '{\r\n  "crlf": 1\r\n}\r\n',
        '{"ünïcode": "日本"}',
    ],
)
def test_valid_input_reads_exactly_like_json_loads_read_text(
    tmp_path: Path, text: str
) -> None:
    p = tmp_path / "x.json"
    p.write_bytes(text.encode("utf-8"))
    assert state.read_json(p, default={}) == json.loads(p.read_text(encoding="utf-8"))
    assert _corrupt(p) == []


@pytest.mark.parametrize("raw", [b"{broken", b"", b"\xff\xfe{}", b'{"a": 1}{'])
def test_broken_file_is_set_aside_reported_and_gives_the_default(
    tmp_path: Path, raw: bytes, reported: Reported
) -> None:
    p = tmp_path / "x.json"
    p.write_bytes(raw)
    assert state.read_json(p, default={"d": 1}) == {"d": 1}
    assert not p.exists()
    [kept] = _corrupt(p)
    assert kept.read_bytes() == raw  # nothing lost
    assert reported == [
        ("state", f"read x.json: broken JSON, kept as {kept.name}", "fallback")
    ]


def test_two_broken_reads_in_one_second_keep_both_copies(tmp_path: Path) -> None:
    p = tmp_path / "x.json"
    for raw in (b"{one", b"{two"):
        p.write_bytes(raw)
        assert state.read_json(p, default=None) is None
    assert sorted(k.read_bytes() for k in _corrupt(p)) == [b"{one", b"{two"]


def test_a_good_file_written_meanwhile_is_never_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reported: Reported
) -> None:
    """Broken when read, replaced by a good one before the move: kept."""
    p = tmp_path / "x.json"
    p.write_text("{broken")
    real_loads = json.loads

    def loads_then_replace(text: str) -> Any:
        state.write_json_atomic(p, {"good": True})  # another process wins
        return real_loads(text)

    monkeypatch.setattr(state.json, "loads", loads_then_replace)
    assert state.read_json(p, default={}) == {}
    monkeypatch.undo()
    assert json.loads(p.read_text()) == {"good": True}
    assert _corrupt(p) == []
    assert reported[0][1] == "read x.json: broken JSON, left in place"


def test_a_symlinked_file_sets_aside_its_target_and_the_link_is_written_again(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real.json"
    real.write_text("{broken")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    assert state.read_json(link, default={}) == {}
    assert link.is_symlink() and len(_corrupt(real)) == 1
    state.write_json_atomic(link, {"a": 1})
    assert link.is_symlink() and json.loads(real.read_text()) == {"a": 1}


def test_other_os_errors_are_raised_as_read_text_did(tmp_path: Path) -> None:
    with pytest.raises(IsADirectoryError):
        state.read_json(tmp_path, default={})


def test_an_old_version_is_migrated_in_memory_and_written_on_the_next_write(
    tmp_path: Path,
) -> None:
    p = tmp_path / "x.json"
    p.write_text('{"items": ["a"]}')  # version 0: no "version" key
    calls: list[int] = []

    def migrate(data: dict[str, Any], found: int) -> dict[str, Any]:
        calls.append(found)
        return {"version": 2, "items": {i: {} for i in data["items"]}}

    got = state.read_json(p, default={}, version=2, migrate=migrate)
    assert got == {"version": 2, "items": {"a": {}}} and calls == [0]
    assert json.loads(p.read_text()) == {"items": ["a"]}  # a read never writes
    state.write_json_atomic(p, got)  # the caller's next write
    assert state.read_json(p, default={}, version=2, migrate=migrate) == got
    assert calls == [0]  # current version: not migrated again


@pytest.mark.parametrize(
    ("doc", "migrated"),
    [
        ({"version": 3, "x": 1}, False),  # newer than this code: as it is
        ({"version": 2, "x": 1}, False),
        ({"version": 1, "x": 1}, True),
        ({"version": "1", "x": 1}, True),  # not a number counts as 0
        ({"version": True, "x": 1}, True),
        ([1, 2], False),  # not an object: no version to compare
    ],
)
def test_version_compare(tmp_path: Path, doc: Any, migrated: bool) -> None:
    p = tmp_path / "x.json"
    p.write_text(json.dumps(doc))
    got = state.read_json(p, default={}, version=2, migrate=lambda d, f: "MIGRATED")
    assert (got == "MIGRATED") is migrated
    assert state.read_json(p, default={}, version=2) == doc  # no migrate: as it is


def test_reporting_failure_never_breaks_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("reporter down")

    monkeypatch.setattr(report, "exception", boom)
    p = tmp_path / "x.json"
    p.write_text("{broken")
    assert state.read_json(p, default=[]) == []


# -- the hub stores ------------------------------------------------------------

NOW = dt.datetime(2026, 12, 24, 10, 0)


def _todo_save(paths: HubPaths, data: dict[str, Any]) -> None:
    with todo._locked(paths) as live:
        live.clear()
        live.update(data)


def _worklog_path(paths: HubPaths) -> Path:
    return worklog_store.worklog_root(paths) / "proj" / "w1.json"


def _site_doctor_path(paths: HubPaths) -> Path:
    return siteindex_doctor.folder(paths) / "state.json"


def _job(name: str) -> dict[str, Any]:
    return {"argv": ["true"], "every": "1h", "enabled": True, "name": name}


@dataclass(frozen=True)
class Store:
    name: str
    path: Callable[[HubPaths], Path]
    load: Callable[[HubPaths], Any]
    save: Callable[[HubPaths, Any], None]
    doc: Any  # a valid file's content
    empty: Any  # what load gives for a missing or broken file
    old: Any  # the content an older version wrote
    old_check: Callable[[Any], bool]  # the old file loaded right
    current: Callable[[Any], bool]  # the file the next save writes is current


STORES = [
    Store(
        "schedule",
        schedule.schedule_file,
        schedule.load_jobs,
        schedule.save_jobs,
        {
            "version": 1,
            "jobs": {"a": {k: v for k, v in _job("a").items() if k != "name"}},
        },
        {},
        {"jobs": {"a": {"argv": ["true"], "every": "1h"}}},  # before "version"
        lambda jobs: list(jobs) == ["a"] and jobs["a"].enabled,
        lambda doc: doc["version"] == 1,
    ),
    Store(
        "schedule-state",
        schedule.state_file,
        schedule.load_state,
        schedule.save_state,
        {"jobs": {"a": {"last_ok": "2026-12-24T09:00:00"}}},
        {"jobs": {}},
        {},  # before "jobs" was kept
        lambda s: s == {"jobs": {}},
        lambda doc: doc == {"jobs": {}},
    ),
    Store(
        "health-issues",
        issues.ledger_file,
        issues.load,
        issues.save,
        {"issues": [{"id": "i1", "feature": "f", "name": "n", "text": "t"}]},
        {},
        {"issues": [{"id": "i1", "feature": "f", "name": "n", "text": "t"}]},
        lambda led: led["i1"].type == "" and led["i1"].closed_by == "",  # pre-type
        lambda doc: "type" in doc["issues"][0],
    ),
    Store(
        "todos",
        todo.queue_path,
        todo._load,
        _todo_save,
        {"items": {"t1": {"title": "x", "status": "open"}}},
        {"items": {}},
        {"items": {"t1": {"title": "x", "status": "open"}}},  # before "kind"
        lambda d: todo.list_items is not None and d["items"]["t1"]["title"] == "x",
        lambda doc: doc["items"]["t1"]["title"] == "x",
    ),
    Store(
        "lessons",
        lessons.ledger_path,
        lessons._load,
        lessons._save,
        {"lessons": {"l1": {"component": "rules", "status": "pending", "count": 1}}},
        {"lessons": {}},
        {"lessons": {"l1": {"component": "rules", "count": 1}}},  # before "status"
        lambda d: d["lessons"]["l1"]["count"] == 1,
        lambda doc: doc["lessons"]["l1"]["count"] == 1,
    ),
    Store(
        "worklog",
        _worklog_path,
        lambda p: worklog_store._load(_worklog_path(p)),
        lambda p, item: worklog_store._save(_worklog_path(p), item, NOW),
        {
            "id": "w1",
            "title": "t",
            "status": "open",
            "done": [],
            "next": [],
            "gaps": [],
            "files": [],
            "notes": [],
            "history": [],
            "updated": "2026-12-24T10:00",
        },
        None,  # a missing or broken item is not there (FileNotFoundError)
        {"title": "t"},  # before the list keys and "status"
        lambda item: item["status"] == "open" and item["done"] == [],
        lambda doc: doc["status"] == "open" and doc["history"] == [],
    ),
    Store(
        "siteindex-watch",
        siteindex_watch._state_path,
        siteindex_watch._state,
        siteindex_watch._save_state,
        {"heads": {}, "last": {"a": "1"}, "told": {}},
        {"heads": {}, "last": {}, "told": {}},
        {"last": {"a": "1"}},  # before "told" and "heads"
        lambda s: s["told"] == {} and s["heads"] == {},
        lambda doc: set(doc) == {"heads", "last", "told"},
    ),
    Store(
        "siteindex-doctor",
        _site_doctor_path,
        lambda p: siteindex_doctor._read(_site_doctor_path(p), {}),
        lambda p, d: siteindex_doctor._write(_site_doctor_path(p), d),
        {"day": "2026-12-24", "seen": 3},
        {},
        {"day": "2026-12-23"},
        lambda s: s == {"day": "2026-12-23"},
        lambda doc: doc == {"day": "2026-12-23"},
    ),
    Store(
        "career-leads-queue",
        lambda p: career_store.career_dir(p) / "leads" / "queue.json",
        lambda p: career_store.read_obj(
            career_store.career_dir(p) / "leads" / "queue.json"
        ),
        lambda p, d: career_store.write_obj(
            career_store.career_dir(p) / "leads" / "queue.json", d
        ),
        {"updated": "2026-12-24T10:00", "leads": {"x": {"title": "Café"}}},
        {},
        {"leads": {"x": {"title": "a"}}},  # before "updated"
        lambda d: d["leads"]["x"]["title"] == "a",
        lambda doc: doc["leads"]["x"]["title"] == "a",
    ),
    Store(
        "career-leads-boards",
        boards.path,
        boards.load,
        boards.save,
        {"greenhouse:acme": {"ok": 3, "status": "ok"}},
        {},
        {"greenhouse:acme": {"ok": 3}},  # before "status"
        lambda d: d["greenhouse:acme"]["ok"] == 3,
        lambda doc: doc["greenhouse:acme"]["ok"] == 3,
    ),
]
IDS = [s.name for s in STORES]


def _write_doc(store: Store, hub: HubPaths, doc: Any) -> Path:
    p = store.path(hub)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc))
    return p


def _load_or_none(store: Store, hub: HubPaths) -> Any:
    try:
        return store.load(hub)
    except FileNotFoundError:
        assert store.empty is None
        return None


@pytest.mark.parametrize("store", STORES, ids=IDS)
def test_store_missing_file(store: Store, hub: HubPaths) -> None:
    assert not store.path(hub).exists()
    assert _load_or_none(store, hub) == store.empty


@pytest.mark.parametrize("store", STORES, ids=IDS)
def test_store_broken_file_is_set_aside_without_a_crash(
    store: Store, hub: HubPaths, reported: Reported
) -> None:
    p = store.path(hub)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"half a file')
    assert _load_or_none(store, hub) == store.empty
    [kept] = _corrupt(p)
    assert kept.read_text() == '{"half a file'
    assert [r[0] for r in reported] == ["state"]


@pytest.mark.parametrize("store", STORES, ids=IDS)
def test_store_old_version_loads_and_next_save_writes_current(
    store: Store, hub: HubPaths
) -> None:
    p = _write_doc(store, hub, store.old)
    loaded = store.load(hub)
    assert store.old_check(loaded)
    store.save(hub, loaded)
    assert store.current(json.loads(p.read_text()))
    assert _corrupt(p) == []


@pytest.mark.parametrize("store", STORES, ids=IDS)
def test_store_valid_round_trip_is_byte_identical(store: Store, hub: HubPaths) -> None:
    """A valid file loads to what ``json.loads(read_text())`` gave and saves
    back to the same bytes its writer wrote before."""
    p = _write_doc(store, hub, store.doc)
    store.save(hub, store.load(hub))  # the store's own format
    before = p.read_bytes()
    assert state.read_json(p, default=None) == json.loads(p.read_text(encoding="utf-8"))
    store.save(hub, store.load(hub))
    assert p.read_bytes() == before


@pytest.mark.parametrize("store", STORES, ids=IDS)
def test_store_concurrent_writes_never_look_broken(store: Store, hub: HubPaths) -> None:
    """Reads while another thread keeps saving: every read is a whole file,
    and nothing is ever set aside."""
    p = _write_doc(store, hub, store.doc)
    store.save(hub, store.load(hub))
    stop = threading.Event()
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            while not stop.is_set():
                store.save(hub, store.load(hub))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    t = threading.Thread(target=writer)
    t.start()
    try:
        for _ in range(150):
            assert store.load(hub) not in (None, store.empty)
    finally:
        stop.set()
        t.join(timeout=30)
    assert errors == [] and _corrupt(p) == []
    assert os.path.exists(p)
