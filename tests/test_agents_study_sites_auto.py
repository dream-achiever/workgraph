# SPDX-License-Identifier: Apache-2.0
"""``sites_auto``: learning sites found, repaired and retired on their own."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from workgraph.agents import HubPaths
from workgraph.agents.study import heal, sites, sites_auto

DAY = dt.date(2026, 11, 25)
EMPTY = {"listed": 0, "fetched": 0, "kept": 0, "unchanged": 0, "skipped": 0}
GOOD = {**EMPTY, "listed": 5, "kept": 3}


def _hosts(paths: HubPaths) -> dict[str, dict]:
    return {sites.host_of(s["url"]): s for s in sites.load(paths)}


def test_path_limited_site_is_widened_after_two_empty_syncs(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites.add(paths, "https://mine.dev/", ["/blog/"], "expert")
    sites._stamp(paths, "https://mine.dev/", DAY)
    sites_auto.after_sync(paths, {"mine.dev": EMPTY}, DAY)
    assert _hosts(paths)["mine.dev"]["paths"] == ["/blog/"]
    done = sites_auto.after_sync(paths, {"mine.dev": EMPTY}, DAY)
    assert done == ["widened mine.dev"]
    assert _hosts(paths)["mine.dev"]["paths"] == []
    assert "mine.dev" in {sites.host_of(s["url"]) for s in sites.due(paths, DAY)}
    assert heal.journal(paths)[-1]["kind"] == "site-widened"


def test_a_good_sync_resets_the_count(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites.add(paths, "https://mine.dev/", ["/blog/"], "expert")
    sites_auto.after_sync(paths, {"mine.dev": EMPTY}, DAY)
    sites_auto.after_sync(paths, {"mine.dev": GOOD}, DAY)
    sites_auto.after_sync(paths, {"mine.dev": EMPTY}, DAY)
    assert _hosts(paths)["mine.dev"]["paths"] == ["/blog/"]


def test_auto_site_removed_after_four_empty_syncs_yours_never(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites.add(paths, "https://auto.dev/", [], "expert")
    sites.add(paths, "https://mine.dev/", [], "expert")
    data = sites_auto.load(paths)
    data["hosts"]["auto.dev"] = {"source": sites_auto.AUTO, "verdict": "added"}
    sites_auto._save(paths, data)
    for _ in range(sites_auto.DROP_AFTER):
        sites_auto.after_sync(paths, {"auto.dev": EMPTY, "mine.dev": EMPTY}, DAY)
    assert set(_hosts(paths)) == {"mine.dev"}
    row = sites_auto.load(paths)["hosts"]["auto.dev"]
    assert row["verdict"] == "rejected" and row["retry"] > DAY.isoformat()
    kinds = [r["kind"] for r in heal.journal(paths)]
    assert "site-removed" in kinds and kinds.count("site-empty") == 1


def test_unused_auto_site_is_retired_used_one_kept(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = (DAY - dt.timedelta(days=sites_auto.UNUSED_DAYS + 1)).isoformat()
    data = sites_auto.load(paths)
    for host in ("idle.dev", "useful.dev"):
        sites.add(paths, f"https://{host}/", [], "expert")
        data["hosts"][host] = {
            "source": sites_auto.AUTO,
            "verdict": "added",
            "added": old,
        }
    sites_auto._save(paths, data)
    sites_auto.record_use(paths, {"useful.dev"}, DAY)
    assert sites_auto.retire_unused(paths, DAY) == ["idle.dev"]
    assert set(_hosts(paths)) == {"useful.dev"}


def _bookmarks(home: Path, urls: list[tuple[str, str]]) -> None:
    root = home / "Library/Application Support/Google/Chrome"
    (root / "Default").mkdir(parents=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {}}}})
    )
    kids = [{"type": "url", "name": t, "url": u} for t, u in urls]
    bar = {"type": "folder", "name": "Interview", "children": kids}
    (root / "Default" / "Bookmarks").write_text(json.dumps({"roots": {"bar": bar}}))


def _site(host: str) -> dict[str, bytes]:
    art = ("<html><main>" + "consensus " * 400 + "</main></html>").encode()
    return {
        f"https://{host}/robots.txt": f"Sitemap: https://{host}/sitemap.xml".encode(),
        f"https://{host}/sitemap.xml": (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(
                f"<url><loc>https://{host}/blog/post-{i}</loc></url>" for i in range(6)
            )
            + "</urlset>"
        ).encode(),
        **{f"https://{host}/blog/post-{i}": art for i in range(6)},
    }


def test_find_adds_readable_rejects_others_and_waits_a_week(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "hub")
    home = tmp_path / "home"
    _bookmarks(home, [
        ("Raft consensus", "https://good.dev/blog/raft-consensus"),
        ("Leader election", "https://good.dev/blog/leader-election"),
        ("Raft consensus", "https://empty.dev/blog/raft-consensus"),
        ("Leader election", "https://empty.dev/blog/leader-election"),
    ])  # fmt: skip
    pages = _site("good.dev")

    def get(url: str) -> bytes:
        if url in pages:
            return pages[url]
        raise OSError(url)

    added = sites_auto.find(paths, DAY, get=get, home=home, resolves=lambda h: True)
    assert added == ["good.dev"] and set(_hosts(paths)) == {"good.dev"}
    ledger = sites_auto.load(paths)["hosts"]
    assert ledger["good.dev"]["source"] == sites_auto.AUTO
    assert ledger["empty.dev"]["verdict"] == "rejected"
    # a week has not passed: nothing read; later the rejected host is skipped
    assert (
        sites_auto.find(paths, DAY, get=get, home=home, resolves=lambda h: True) == []
    )
    later = DAY + dt.timedelta(days=sites_auto.FIND_DAYS)
    assert (
        sites_auto.find(paths, later, get=get, home=home, resolves=lambda h: True) == []
    )
    assert "empty.dev" not in _hosts(paths)


def test_find_offline_changes_nothing(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path / "hub")
    home = tmp_path / "home"
    _bookmarks(home, [
        ("Raft consensus", "https://good.dev/blog/raft-consensus"),
        ("Leader election", "https://good.dev/blog/leader-election"),
    ])  # fmt: skip

    def get(url: str) -> bytes:
        raise OSError(url)

    assert (
        sites_auto.find(paths, DAY, get=get, home=home, resolves=lambda h: False) == []
    )
    assert sites_auto.load(paths) == {"hosts": {}}  # not stamped: tried next run


def test_damaged_ledger_starts_over_and_run_never_raises(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites_auto.ledger_path(paths).parent.mkdir(parents=True)
    sites_auto.ledger_path(paths).write_text("{broken")
    assert sites_auto.load(paths)["hosts"] == {}

    def get(url: str) -> bytes:
        raise OSError(url)

    bad = {"x.dev": "not a dict"}
    sites_auto.run(paths, bad, DAY, home=tmp_path, get=get)  # type: ignore[arg-type]
    assert sites_auto.load(paths)["found"] == DAY.isoformat()  # find still ran


def test_field_weights_follow_usage() -> None:
    data = {"hosts": {
        "a": {"topics": ["llm", "agents"], "used": 3},
        "b": {"topics": ["databases"], "used": 0},
    }}  # fmt: skip
    assert sites_auto.field_weights(data) == {"llm": 3, "agents": 3}
