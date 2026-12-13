# SPDX-License-Identifier: Apache-2.0
"""``study site alive`` CLI (ADR-0077 §39): keep/unkeep, show, filters, the
check summary, changes since the last check and dry runs. The site list, the
probes and the malware list are faked; nothing is fetched."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli_site_alive as csa
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_alive as alive
from workgraph.agents.study import siteindex_blocklist, siteindex_crawl, siteindex_list
from workgraph.agents.study.siteindex_alive import Probe


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _args(*argv: str) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    csa.add_parser(p.add_subparsers(dest="c"))
    return p.parse_args(["alive", *argv])


SITES = [
    {"host": "a.dev", "bookmarks": 3},
    {"host": "b.dev", "bookmarks": 9},
    {"host": "gone.dev"},
]


@pytest.fixture
def web(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"relisted": 0}
    monkeypatch.setattr(
        siteindex_crawl, "candidates", lambda p, alive: [dict(s) for s in SITES]
    )
    monkeypatch.setattr(siteindex_crawl, "blog_hosts", lambda p, raw: [])
    monkeypatch.setattr(siteindex_blocklist, "refresh", lambda p, log: {"evil.dev"})
    out = paths.agents_dir / "sites.md"

    def relist(p: Any) -> Path:
        seen["relisted"] += 1
        return out

    monkeypatch.setattr(siteindex_list, "refresh", relist)

    def check(p: Any, sites: list[Any], **kw: Any) -> dict[str, Probe]:
        seen.update(sites=[s["host"] for s in sites], **kw)
        return {
            "a.dev": Probe("ok"),
            "b.dev": Probe("moved", "b.io"),
            "gone.dev": Probe("dead", "", "no answer twice"),
        }

    monkeypatch.setattr(alive, "check", check)
    return seen


def test_keep_and_unkeep(paths: HubPaths, web: dict[str, Any], capsys: Any) -> None:
    cfg = cfgmod.StudyConfig()
    assert csa.run(_args("--keep", "x.dev"), paths, cfg) == 0
    assert alive.load(paths)["x.dev"]["state"] == "kept"
    out = capsys.readouterr().out
    assert "x.dev: kept" in out and "list updated:" in out
    assert csa.run(_args("--unkeep", "x.dev"), paths, cfg) == 0
    assert "x.dev: check decides" in capsys.readouterr().out


def test_scheduled_off_when_index_off(paths: HubPaths, web: dict[str, Any]) -> None:
    cfg = cfgmod.StudyConfig(site_index=False)
    assert csa.run(_args("--scheduled"), paths, cfg) == 0
    assert "sites" not in web


def test_show_prints_the_last_check(
    paths: HubPaths, web: dict[str, Any], capsys: Any
) -> None:
    alive.save(
        paths,
        {
            "a.dev": {"state": "ok"},
            "b.dev": {"state": "moved", "final": "b.io"},
            "gone.dev": {"state": "parked", "detail": "for sale"},
            "mine.dev": {"state": "kept"},
        },
    )
    assert csa.run(_args("--show"), paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("ok: 1  moved: 1  dead: 0  parked: 1")
    assert "kept: 1" in out
    assert "b.dev" in out and "-> b.io" in out
    assert "gone.dev" in out and "parked" in out and "for sale" in out
    assert "sites" not in web


def test_no_match(paths: HubPaths, web: dict[str, Any], capsys: Any) -> None:
    assert csa.run(_args("zzz"), paths, cfgmod.StudyConfig()) == 0
    assert "no websites match" in capsys.readouterr().out


def test_check_reports_changes_and_saves(
    paths: HubPaths, web: dict[str, Any], capsys: Any
) -> None:
    alive.save(paths, {"a.dev": {"state": "dead"}, "b.dev": {"state": "kept"}})
    args = _args("--workers", "3", "--scheduled")
    assert csa.run(args, paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert "visiting 3 websites (3 at once)" in out
    assert web["workers"] == 3 and web["bad"] == {"evil.dev"}
    assert web["dry_run"] is False and web["relisted"] == 1
    assert "Changed since the last check (1):" in out
    assert "  a.dev: dead -> ok" in out and "b.dev: kept" not in out
    assert out.index("b.dev") < out.index("Left out")  # moved before gone
    assert "list updated:" in out


def test_dry_run_with_limit_and_filter(
    paths: HubPaths, web: dict[str, Any], capsys: Any
) -> None:
    alive.save(paths, {"b.dev": {"state": "ok"}})
    args = _args(".dev", "--limit", "2", "--dry-run")
    assert csa.run(args, paths, cfgmod.StudyConfig()) == 0
    out = capsys.readouterr().out
    assert web["sites"] == ["a.dev", "b.dev"] and web["dry_run"] is True
    assert "b.dev: ok -> moved b.io" in out
    assert "(dry run: nothing saved)" in out and web["relisted"] == 0


def test_relist_without_a_list(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(siteindex_list, "refresh", lambda p: None)
    csa._relist(paths)
    assert capsys.readouterr().out == ""
