# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study sites``: add, remove, list, sync, catalog,
bookmarks, health, match and lookup, with the network faked."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli_sites, heal, sites, sites_auto, sites_lookup
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import sites_bookmarks as bm
from workgraph.agents.study import sites_catalog as cat


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _run(paths: HubPaths, *argv: str, refs_online: bool = True) -> int:
    p = argparse.ArgumentParser()
    cli_sites.add_parsers(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["sites", *argv])
    cfg = cfgmod.StudyConfig(refs_online=refs_online)
    return cli_sites.HANDLERS["sites"](args, paths, cfg)


def test_add_list_remove(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sites_lookup, "found_sites", lambda p: [])
    assert _run(paths, "list") == 0
    assert "no sites; add one" in capsys.readouterr().out

    assert (
        _run(paths, "add", "https://www.example.com/x", "--paths", "guides/", "/blog/")
        == 0
    )
    out = capsys.readouterr().out
    site = json.loads(out.splitlines()[0])
    assert site["url"] == "https://www.example.com/"
    assert site["paths"] == ["/guides/", "/blog/"]
    assert "fetch its pages now" in out

    monkeypatch.setattr(
        sites,
        "pages",
        lambda p: [
            {"url": "https://example.com/guides/a"},
            {"url": "https://other.org/b"},
        ],
    )
    monkeypatch.setattr(
        sites_lookup,
        "found_sites",
        lambda p: [
            ("linked.dev", {"via": "linked", "from": "example.com", "pages": 3}),
            ("search.dev", {"pages": None}),
        ],
    )
    assert _run(paths, "list") == 0
    out = capsys.readouterr().out
    assert "example.com" in out and "1 page(s)" in out
    assert "/guides/ /blog/" in out and "synced never" in out
    assert "read on demand for your concepts (2 site(s)" in out
    assert "(linked from example.com)" in out
    assert "search.dev" in out and "?" in out

    assert _run(paths, "remove", "example.com") == 0
    assert capsys.readouterr().out.strip() == "removed"
    assert _run(paths, "remove", "example.com") == 0
    assert capsys.readouterr().out.strip() == "not configured"


def test_sync_prints_result_and_refs_note(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    got: dict[str, Any] = {}

    def fake_sync(p: HubPaths, **kw: Any) -> dict[str, Any]:
        got.update(kw)
        return {"example.com": {"new": 2}}

    monkeypatch.setattr(sites, "sync", fake_sync)
    assert _run(paths, "sync", "--max", "0", refs_online=False) == 0
    out = capsys.readouterr().out
    assert json.loads(out[: out.index("}\n}") + 3]) == {"example.com": {"new": 2}}
    assert "note: --refs is off" in out
    assert got["max_pages"] == 1  # never below one

    assert _run(paths, "sync") == 0
    assert "--refs is off" not in capsys.readouterr().out


def test_match_and_lookup(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hits: list[tuple[float, dict[str, Any]]] = []
    monkeypatch.setattr(sites, "matching", lambda p, c: list(hits))
    assert _run(paths, "match", "raft") == 0
    assert "no saved page fits" in capsys.readouterr().out

    hits.append((0.75, {"title": "Raft paper", "url": "https://r/1"}))
    assert _run(paths, "match", "raft") == 0
    assert "0.75  Raft paper  https://r/1" in capsys.readouterr().out

    seen: dict[str, Any] = {}

    def fake_lookup(p: HubPaths, concept: str, focus: str, **kw: Any) -> Any:
        seen.update(concept=concept, focus=focus, **kw)
        return {"read": 1}

    monkeypatch.setattr(sites_lookup, "lookup", fake_lookup)
    assert _run(paths, "lookup", "raft", "--focus", "backend", "--force") == 0
    out = capsys.readouterr().out
    assert '"read": 1' in out and "Raft paper" in out
    assert seen["concept"] == "raft" and seen["focus"] == "backend"
    assert seen["force"] is True


def test_catalog_topics_pick_add_and_unknown(paths: HubPaths, capsys: Any) -> None:
    rows = cat.load()
    assert rows, "the built-in catalog ships with the package"
    topic = next(iter(cat.topics(rows)))

    assert _run(paths, "catalog") == 0
    out = capsys.readouterr().out
    assert topic in out and "show a field: --topic databases" in out

    assert _run(paths, "catalog", "--topic", "no-such-field") == 2
    assert "error: unknown topic(s): no-such-field" in capsys.readouterr().out

    assert _run(paths, "catalog", "--add", topic) == 0
    out = capsys.readouterr().out
    n = len(cat.pick(rows, [topic]))
    assert f"added {n} site(s); 0 already configured" in out

    assert _run(paths, "catalog", "--topic", topic) == 0
    out = capsys.readouterr().out
    assert out.count("* ") >= n and "* = already in your sites" in out

    assert _run(paths, "catalog", "--add", topic) == 0
    assert f"added 0 site(s); {n} already configured" in capsys.readouterr().out


def _sugg(host: str, readable: str = "") -> bm.Suggestion:
    return bm.Suggestion(
        host, f"https://{host}/", ["/posts/"], {"databases": 3}, 4, ["t"], readable
    )


def test_bookmarks_none_found(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bm, "files", lambda home, profile: [])
    assert _run(paths, "bookmarks") == 1
    assert "no bookmarks found" in capsys.readouterr().out


def test_bookmarks_suggest_check_add_json(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        bm, "files", lambda home, profile: [("chrome", tmp_path / "Bookmarks")]
    )
    monkeypatch.setattr(bm, "read", lambda f: [("t", "https://a.dev/x", "")] * 3)
    picked: list[bm.Suggestion] = [_sugg("a.dev"), _sugg("b.dev")]
    args_seen: dict[str, Any] = {}

    def fake_suggest(marks: Any, fields: Any, skip: Any, n: int) -> Any:
        args_seen["min"] = n
        return list(picked)

    monkeypatch.setattr(bm, "suggest", fake_suggest)

    assert _run(paths, "bookmarks", "--min", "0") == 0
    out = capsys.readouterr().out
    assert "3 bookmark(s) in 1 profile(s); 2 learning site(s)" in out
    assert "a.dev" in out and "databases" in out
    assert "check they give readable articles: --check" in out
    assert args_seen["min"] == 1

    monkeypatch.setattr(
        bm, "check_all", lambda out, get, log: [_sugg("a.dev", "https://a.dev/p")]
    )
    assert _run(paths, "bookmarks", "--check") == 0
    out = capsys.readouterr().out
    assert "readable: https://a.dev/p" in out and "--add" not in out

    assert _run(paths, "bookmarks", "--add") == 0
    out = capsys.readouterr().out
    assert "added 1 site(s); fetch them" in out
    assert [sites.host_of(s["url"]) for s in sites.load(paths)] == ["a.dev"]

    assert _run(paths, "bookmarks", "--json", "--limit", "1") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows == [
        {
            "url": "https://a.dev/",
            "paths": ["/posts/"],
            "topics": ["databases"],
            "bookmarks": 4,
        }
    ]


def test_health_lists_hosts_and_journal(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sites_auto._save(
        paths,
        {
            "found": "2026-12-01",
            "hosts": {
                "a.dev": {
                    "source": "bookmarks",
                    "verdict": "rejected",
                    "retry": "2027-02-01",
                    "reason": "no readable article",
                    "used": 0,
                    "fails": 2,
                },
                "b.dev": {},
            },
        },
    )
    heal.note(paths, "site-widened", "a.dev: now all pages")
    heal.note(paths, "other-kind", "never shown")
    assert _run(paths, "health") == 0
    out = capsys.readouterr().out
    assert "bookmarks last read: 2026-12-01 (every 7 days)" in out
    assert "rejected" in out and "retry 2027-02-01" in out
    assert "b.dev" in out and "configured" in out and "you" in out
    assert "site-widened" in out and "a.dev: now all pages" in out
    assert "never shown" not in out


def test_health_now_repairs_and_finds(
    paths: HubPaths, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sites_auto._save(paths, {"found": "2026-12-01", "hosts": {}})
    calls: list[str] = []

    def fake_sync(p: HubPaths, **kw: Any) -> dict[str, Any]:
        calls.append(f"sync only_due={kw.get('only_due')}")
        return {"x": {}}

    def fake_run(p: HubPaths, out: Any, log: Any) -> None:
        calls.append(f"run found={sites_auto.load(p).get('found')}")

    monkeypatch.setattr(sites, "sync", fake_sync)
    monkeypatch.setattr(sites_auto, "run", fake_run)
    assert _run(paths, "health", "--now") == 0
    assert calls == ["sync only_due=True", "run found=None"]
    assert "bookmarks last read: never" in capsys.readouterr().out
