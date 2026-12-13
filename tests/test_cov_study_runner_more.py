# SPDX-License-Identifier: Apache-2.0
"""Study runner helpers: carried-over partials, role targets, reference
passages, pick bonuses, the notes write-back retry, fresh concepts and the
write window. Every source, model and site is faked."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import curriculum, runner

DAY = dt.date(2026, 12, 10)
ROLE = curriculum.Role("backend", "Backend", "distributed systems", ("raft",))
PICK = curriculum.Pick(ROLE, "raft", "curriculum")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _pack(paths: HubPaths, name: str, data: dict[str, Any] | None = None) -> Path:
    d = runner.packs_dir(paths) / name
    d.mkdir(parents=True)
    (d / "pack.json").write_text(json.dumps(data or {"title": name}))
    return d


def test_latest_pack_skips_badly_named_folders(paths: HubPaths) -> None:
    good = _pack(paths, "2026-12-01-raft")
    _pack(paths, "2026-12-0x-bad")
    assert runner.latest_pack(paths, DAY) == good
    assert runner.latest_pack(paths, dt.date(2026, 11, 1)) is None


def test_carried_over_cuts_only_old_partials() -> None:
    logs: list[str] = []
    bad = {"started": "yesterday"}
    runner.carried_over(bad, DAY, logs.append)
    assert bad == {"started": "yesterday"}

    same_day = {"started": DAY.isoformat(), "outline": {"questions": [1] * 9}}
    runner.carried_over(same_day, DAY, logs.append)
    assert len(same_day["outline"]["questions"]) == 9

    no_list = {"started": "2026-12-01", "outline": {"questions": "x"}}
    runner.carried_over(no_list, DAY, logs.append)
    assert no_list["outline"]["questions"] == "x"

    old = {
        "started": "2026-12-01",
        "outline": {"questions": list(range(9))},
        "answers": [1, 2, 3, 4],
    }
    runner.carried_over(old, DAY, logs.append)
    assert old["outline"]["questions"] == [0, 1, 2, 3]


def test_target_roles(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.study import targets

    cfg = cfgmod.StudyConfig(roles=["a", "b"], priority_roles=["a"])
    logs: list[str] = []

    def broken(*a: Any) -> Any:
        raise ValueError("bad targets.json")

    monkeypatch.setattr(targets, "order_and_priority", broken)
    assert runner.target_roles(paths, cfg, {"a", "b"}, DAY, logs.append) == (
        ["a", "b"],
        ["a"],
    )
    assert logs == ["targets skipped: bad targets.json"]

    monkeypatch.setattr(
        targets, "order_and_priority", lambda p, r, pr, k, d: (["b", "a"], ["b"])
    )
    monkeypatch.setattr(
        targets, "active", lambda p, d: type("T", (), {"company": "Acme"})()
    )
    assert runner.target_roles(paths, cfg, {"a", "b"}, DAY, logs.append) == (
        ["b", "a"],
        ["b"],
    )
    assert logs[-1] == "target: Acme; roles first: b"
    monkeypatch.setattr(targets, "active", lambda p, d: None)
    runner.target_roles(paths, cfg, {"a", "b"}, DAY, logs.append)
    assert logs[-1] == "target: ?; roles first: b"


def test_reference_passages_online_paths(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import (
        index_questions,
        kb_rerank,
        refs,
        sites,
        sites_auto,
        sites_lookup,
    )

    calls: list[str] = []

    def sync(p: HubPaths, **kw: Any) -> Any:
        raise OSError("offline")

    def lookup(p: HubPaths, concept: str, focus: str, log: Any) -> Any:
        raise ValueError("catalog broken")

    monkeypatch.setattr(sites, "sync", sync)
    monkeypatch.setattr(sites_auto, "run", lambda p, s, log: calls.append(f"auto {s}"))
    monkeypatch.setattr(sites_lookup, "lookup", lookup)
    docs = [{"title": "Raft paper", "text": "t"}]
    monkeypatch.setattr(refs, "corpus", lambda p, c, f, online, log: docs)
    monkeypatch.setattr(refs, "reading", lambda d: [{"title": "Raft paper"}])
    monkeypatch.setattr(index_questions, "asked", lambda d, c: [{"q": "why?"}])

    def bad_rerank(*a: Any, **k: Any) -> Any:
        raise ValueError("bad rerank url")

    monkeypatch.setattr(kb_rerank, "from_config", bad_rerank)
    seen: list[Any] = []
    monkeypatch.setattr(
        refs,
        "passages",
        lambda d, q, rerank, log: seen.append((q, rerank)) or [{"text": q}],
    )
    cfg = cfgmod.StudyConfig(
        refs_online=True,
        sites_auto=True,
        sites_catalog=True,
        index_first=True,
        kb_rerank="server",
    )
    logs: list[str] = []
    reading: list[dict[str, str]] = []
    asked: list[dict[str, str]] = []
    get = runner.reference_passages(paths, cfg, PICK, logs.append, reading, asked)
    assert get is not None and get("q1") == [{"text": "q1"}]
    assert seen == [("q1", None)]
    assert reading == [{"title": "Raft paper"}] and asked == [{"q": "why?"}]
    assert calls == ["auto {}"]
    text = "\n".join(logs)
    assert "sites skipped: offline" in text
    assert "sites lookup skipped: catalog broken" in text
    assert "reading: 1 page(s) from your sites: Raft paper" in text
    assert "questions asked on your pages: 1" in text
    assert "passages not reranked: bad rerank url" in text

    monkeypatch.setattr(refs, "reading", lambda d: [])
    runner.reference_passages(paths, cfg, PICK, logs.append, reading)
    assert "reading: 0 page(s) from your sites" in logs


def test_reference_passages_none(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import refs

    cfg = cfgmod.StudyConfig(refs_online=False)
    logs: list[str] = []

    def broken(*a: Any, **k: Any) -> Any:
        raise OSError("refs folder unreadable")

    monkeypatch.setattr(refs, "corpus", broken)
    assert runner.reference_passages(paths, cfg, PICK, logs.append) is None
    assert logs == ["references skipped: refs folder unreadable"]
    monkeypatch.setattr(refs, "corpus", lambda *a, **k: [])
    assert runner.reference_passages(paths, cfg, PICK, logs.append) is None
    assert logs[-1] == "references: none; answers are model-checked only"


def test_goal_gap_and_backed_bonus(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_concepts, siteindex_ground

    logs: list[str] = []

    def broken(p: HubPaths, cfg: Any) -> Any:
        raise RuntimeError("index locked")

    monkeypatch.setattr(siteindex_concepts, "gap_bonus", broken)
    assert runner._goal_gap_bonus(paths, None, logs.append) is None
    assert logs[-1] == "goal gaps not used: RuntimeError: index locked"
    monkeypatch.setattr(siteindex_concepts, "gap_bonus", lambda p, c: "B")
    assert runner._goal_gap_bonus(paths, None, logs.append) == "B"
    assert logs[-1].startswith("goal gaps: concepts that close")

    assert (
        runner._backed_bonus(paths, cfgmod.StudyConfig(site_index=False), print) is None
    )

    def pages_for(p: HubPaths, concept: str, k: int) -> list[int]:
        if concept == "broken":
            raise OSError("db gone")
        return [1, 2] if concept.strip().lower() == "raft" else []

    monkeypatch.setattr(siteindex_ground, "pages_for", pages_for)
    monkeypatch.setattr(siteindex_ground, "MIN_PAGES", 2)
    bonus = runner._backed_bonus(
        paths, cfgmod.StudyConfig(site_index=True, index_first=True), logs.append
    )
    assert bonus("Raft ") == runner.INDEX_FIRST_BONUS
    assert bonus("raft") == runner.INDEX_FIRST_BONUS  # cached
    assert bonus("broken") == 0.0 and bonus("paxos") == 0.0
    plain = runner._backed_bonus(
        paths, cfgmod.StudyConfig(site_index=True, index_first=False), logs.append
    )
    assert plain("raft") == runner.BACKED_BONUS


def test_reranker_error_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.study import kb_rerank, models

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("no model")

    monkeypatch.setattr(kb_rerank, "from_config", broken)
    logs: list[str] = []
    got = runner._reranker(
        cfgmod.StudyConfig(), None, models.Roles("w", "r", "e"), logs.append
    )
    assert got is None and logs == ["notes rerank off: no model"]


def test_ensure_written(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = _pack(paths, "2026-12-10-raft", {"title": "Raft"})
    assert runner.ensure_written(cfgmod.StudyConfig(notes_paths=[]), d, print) is False
    cfg = cfgmod.StudyConfig(notes_paths=[str(tmp_path / "notes")])
    empty = _pack(paths, "2026-12-09-empty", {})
    (empty / "pack.json").write_text("")
    assert runner.ensure_written(cfg, empty, print) is False
    done = _pack(paths, "2026-12-08-done", {"notes_write": {"file": "x.md"}})
    assert runner.ensure_written(cfg, done, print) is False

    results: list[dict[str, str]] = [{}, {"file": "n/2026-12-10-raft.md"}]
    asked: list[tuple[str, str]] = []

    def write_back(c: Any, pack: Any, day: str, name: str, log: Any) -> Any:
        asked.append((day, name))
        return results.pop(0)

    monkeypatch.setattr(runner, "write_back", write_back)
    assert runner.ensure_written(cfg, d, print) is False
    assert runner.ensure_written(cfg, d, print) is True
    assert asked == [("2026-12-10", "raft"), ("2026-12-10", "raft")]
    saved = json.loads((d / "pack.json").read_text())
    assert saved["notes_write"] == {"file": "n/2026-12-10-raft.md"}


def test_fresh_picker(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.study import fresh, sources

    now = dt.datetime(2026, 12, 10, 9, 0)
    off = cfgmod.StudyConfig(fresh_days=0, news_topics=True)
    assert runner.fresh_picker(paths, off, None, "w", now, print) is None
    cfg = cfgmod.StudyConfig(fresh_days=7, news_topics=True)
    logs: list[str] = []
    pick = runner.fresh_picker(paths, cfg, "CHAT", "w", now, logs.append)
    assert pick is not None

    items: list[dict[str, Any]] = []
    monkeypatch.setattr(sources, "collect", lambda p, t, d, n, log: list(items))
    assert pick(ROLE, []) == ("", [])
    assert logs[-1] == "fresh: no recent items (offline?); using the curriculum"

    items.append({"title": "new paper"})
    monkeypatch.setattr(sources, "quality", lambda p: {})
    monkeypatch.setattr(fresh, "rank", lambda i, t, n, q: i)
    chosen: list[Any] = [("", [])]
    monkeypatch.setattr(fresh, "choose", lambda *a: chosen.pop(0))
    assert pick(ROLE, []) == ("", [])
    assert logs[-1] == "fresh: nothing interview-worthy and backed in 1 item(s)"
    chosen.append(("speculative decoding", items))
    monkeypatch.setattr(fresh, "ground", lambda used: [{"src": len(used)}])
    assert pick(ROLE, ["raft"]) == ("speculative decoding", [{"src": 1}])


def test_may_generate_with_a_hand_edited_error_time() -> None:
    cfg = cfgmod.StudyConfig()
    now = dt.datetime(2026, 12, 10, 12, 0)
    assert isinstance(runner.may_generate(cfg, now, {"last_error_at": "garbage"}), bool)
    recent = {"last_error_at": (now - dt.timedelta(minutes=5)).isoformat()}
    assert runner.may_generate(cfg, now, recent) is False


def test_may_generate_in_a_prepare_window() -> None:
    cfg = cfgmod.StudyConfig(
        prepare_from="08:00", prepare_to="10:00", prepare_days=["mon", "tue", "wed",
        "thu", "fri", "sat", "sun"],
    )  # fmt: skip
    inside = dt.datetime(2026, 12, 10, 9, 0)
    assert runner.may_generate(cfg, inside, {}) is True
    assert runner.may_generate(cfg, inside, {"last_error_at": 5}) is True
    failed = {"last_error_at": (inside - dt.timedelta(minutes=1)).isoformat()}
    assert runner.may_generate(cfg, inside, failed) is False
    assert runner.may_generate(cfg, dt.datetime(2026, 12, 10, 12, 0), {}) is False


def test_tick_rotates_after_a_hand_edited_time(paths: HubPaths) -> None:
    d = _pack(paths, "2026-12-10-raft")
    (d / "cards").mkdir()
    for i in range(2):
        (d / "cards" / f"card-{i}.png").write_bytes(b"png")
    runner.save_state(
        paths,
        {"showing": True, "rotation": {"pack": d.name, "index": 0, "at": "noon"}},
    )
    shown: list[Path] = []
    cfg = cfgmod.StudyConfig(quiet_from="00:00", quiet_to="00:00")
    got = runner.tick(
        paths,
        cfg,
        dt.datetime(2026, 12, 10, 12, 0),
        show=shown.append,
        restore=lambda p: True,
        is_ours=lambda p: True,
        backup=lambda p: True,
    )
    assert got.action == "shown" and shown == [d / "cards" / "card-1.png"]
    assert runner.load_state(paths)["rotation"]["at"] == "2026-12-10T12:00:00"


def test_improve_step_survives_news_errors_and_waits_for_model_hours(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import hours
    from workgraph.agents.study import models, news

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("feed down")

    monkeypatch.setattr(news, "refresh", broken)
    monkeypatch.setattr(news, "refresh_index", broken)
    monkeypatch.setattr(hours, "closed_reason", lambda p: "a WFH day")
    logs: list[str] = []
    ok = runner.improve_step(
        paths, cfgmod.StudyConfig(), models.Roles("w", "r", "e"), None, logs.append
    )
    assert ok is False
    assert logs == [
        "news: skipped (feed down)",
        "news from your indexed pages: skipped (feed down)",
        "improve: waits (a WFH day)",
    ]
