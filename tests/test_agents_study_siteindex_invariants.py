"""Index invariants I1-I5 (siteindex_invariants, Phase 0, 2026-12-26): each
breaks on a fixture database, holds on a clean one, reaches health as one
issue per check, and closes once a fresh check passes again."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex import invariants as inv
from workgraph.agents.study.siteindex import metrics

H = "inv.example.org"
B = f"https://{H}"
LONG = "a real lesson about sharding and replication " * 60
VER = "v-now"


def _page(con: Any, path: str, *, title: str = "Sharding", text: str = LONG,
          ver: str = VER, goal: float = 0.9) -> str:  # fmt: skip
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": title, "text": text, "status": "ok", "depth": 1,
         "fetched": "2026-12-20", "kind": "page"},
    )  # fmt: skip
    con.execute("UPDATE pages SET goal_ver=?, content=? WHERE url=?", (ver, goal, url))
    con.execute(
        "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
        "VALUES (?, 'g', ?, 0, '')",
        (url, goal),
    )
    return url


def _clean(paths: HubPaths) -> None:
    with store.connect(paths, H) as con:
        _page(con, "/a")
        _page(con, "/b")
        store.enqueue(con, f"{B}/a", 1, 0.3, "refresh")


def _check(paths: HubPaths) -> dict[str, Any]:
    with store.connect(paths, H, create=False) as con:
        return inv.site(con, VER, strict=False)


def test_a_clean_site_holds_every_check(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _clean(paths)
    got = _check(paths)
    assert {k: got[k] for k in ("I1", "I2", "I3", "I4")} == dict.fromkeys(
        ("I1", "I2", "I3", "I4"), 0
    )


def test_i1_breaks_when_crawl_is_100_with_pages_waiting() -> None:
    assert inv.i1({"waiting": 4, "crawl_pct": 1.0}) == 4
    assert inv.i1({"waiting": 4, "crawl_pct": 0.999}) == 0
    # metrics never gives 100% with pages waiting
    assert metrics.crawl_pct(2000, 2001, 1) == 0.999


def test_i2_breaks_on_a_status_outside_the_lifecycle(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _clean(paths)
    with store.connect(paths, H) as con:
        con.execute(f"UPDATE pages SET status='weird' WHERE url='{B}/b'")
        n, samples = inv.i2(con)
    assert n == 1 and samples == ["status weird"]
    assert _check(paths)["I2"] == 1


def test_i2_breaks_on_an_indexed_page_also_queued_as_waiting(tmp_path: Path) -> None:
    """G5a (2026-12-26): the old I2 (outcomes + queue-only - known) is 0 by
    algebra (pages.url and queue.url are keys), so it never broke. An ``ok``
    page queued as waiting (any via but the weekly re-read) is counted as
    not read yet: crawl progress counts a read page as waiting."""
    paths = HubPaths(tmp_path)
    _clean(paths)  # /a is queued for its re-read (via refresh): holds
    assert _check(paths)["I2"] == 0
    with store.connect(paths, H) as con:
        store.enqueue(con, f"{B}/b", 0, 3.0, "bookmark")
        store.enqueue(con, f"{B}/new", 1, 1.0, "link")  # not read yet: fine
        n, samples = inv.i2(con)
    assert (n, samples) == (1, [f"{B}/b"])
    got = _check(paths)
    assert got["I2"] == 1 and got["samples"]["I2"] == [f"{B}/b"]
    assert "queued as waiting" in inv.CHECKS["I2"]


def test_i3_breaks_on_a_page_scored_for_an_older_goal(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _clean(paths)
    with store.connect(paths, H) as con:
        _page(con, "/old", ver="v-before")
    got = _check(paths)
    assert got["I3"] == 1 and got["samples"]["I3"] == [f"{B}/old"]
    with store.connect(paths, H, create=False) as con:
        assert inv.site(con, "", strict=False)["I3"] == 0  # no goals: holds


def test_i4_breaks_on_error_wall_and_listing_goal_pages(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _clean(paths)
    with store.connect(paths, H) as con:
        _page(con, "/gone", title="404 Not Found")
        _page(con, "/tag/sharding", title="Sharding")
        _page(con, "/low", title="404 Not Found", goal=0.1)  # not a goal page
    got = _check(paths)
    assert got["I4"] == 2
    assert set(got["samples"]["I4"]) == {f"{B}/gone", f"{B}/tag/sharding"}


def test_i5_breaks_when_doctor_totals_differ_from_status() -> None:
    rows = [{"host": H, "indexed": 2, "ok": 3, "known": 3, "done": 3,
             "handled": 3, "waiting": 0, "waiting_reread": 1, "queued": 1}]  # fmt: skip
    same = {H: dict(rows[0])}
    assert inv.i5(rows, same) == []
    old = {H: {"ok": 3, "queued": 1, "known": 3, "done": 3}}  # ok, not indexed
    assert "indexed 2!=3" in inv.i5(rows, old)


def test_the_doctor_checks_every_site_and_saves_totals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_doctor as doctor

    paths = HubPaths(tmp_path)
    _clean(paths)
    monkeypatch.setattr(inv, "goal_version", lambda *a: VER)
    doctor.daily(paths, {}, dt.date(2026, 12, 26), lambda m: None)
    data = inv.load(paths)
    assert data["hosts"][H]["I1"] == 0 and data["I5"]["diff"] == []
    assert data["totals"]["indexed"] == 2 and data["full"]
    assert inv.broken(data) == {}
    assert "2 pages indexed" in inv.totals_line(paths)


def test_health_raises_one_issue_per_broken_check_and_closes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph import clock
    from workgraph.agents.health import issues, providers

    paths = HubPaths(tmp_path)
    _clean(paths)
    with store.connect(paths, H) as con:
        _page(con, "/old", ver="v-before")
    inv.run(paths, None, None, ver=VER)
    found = providers.site_invariants(paths, dt.date(2026, 12, 20))
    assert [f.text for f in found] == [
        "I3 indexed pages scored for an older goal version: 1"
    ]
    assert providers.live_checks(paths) == {providers.INVARIANT}
    ledger: dict[str, Any] = {}
    now = clock.local().replace(tzinfo=None)
    issues.update(ledger, found, now, live=providers.live_checks(paths))
    (e,) = ledger.values()
    assert e.state in issues.ACTIVE
    with store.connect(paths, H) as con:  # the audit rescored the page
        con.execute("UPDATE pages SET goal_ver=?", (VER,))
    inv.run(paths, None, None, ver=VER)
    again = providers.site_invariants(paths, dt.date(2026, 12, 20))
    assert again == []
    issues.update(ledger, again, now, live=providers.live_checks(paths))
    assert e.state not in issues.ACTIVE and "gone from the check" in e.closed_by


def test_a_check_of_some_sites_only_does_not_close_issues(tmp_path: Path) -> None:
    from workgraph.agents.health import providers

    paths = HubPaths(tmp_path)
    _clean(paths)
    inv.run(paths, None, [H], ver=VER)  # a site run: not the whole truth
    assert providers.live_checks(paths) == set()


def test_brief_and_health_show_the_status_totals(tmp_path: Path) -> None:
    from workgraph.agents.brief import facts
    from workgraph.agents.health import providers
    from workgraph.agents.study import siteindex_query as query

    paths = HubPaths(tmp_path)
    _clean(paths)
    rows = query.status(paths)
    inv.remember_totals(paths, rows)
    line = metrics.line(metrics.totals(rows))
    items = facts._site_total_items(paths)
    assert len(items) == 1 and line in items[0].text
    assert line in providers.summaries(paths)["study-sites"]


# ------------------------------------------------------- G5b (2026-12-26)
G = "gone.example.org"  # a site the indexer no longer reads


def _gone_site(paths: HubPaths) -> None:
    with store.connect(paths, G) as con:
        for i in range(3):
            url = f"https://{G}/p{i}"
            store.save_page(con, {"url": url, "title": "P", "status": "ok"})
        for i in range(2):  # failed pages: stuck() must still see them
            url = f"https://{G}/f{i}"
            store.save_page(con, {"url": url, "title": "", "status": "network"})
        for i in range(7):  # a queue that never drains
            store.enqueue(con, f"https://{G}/q{i}", 1, 1.0, "link")


def test_i5_and_the_doctor_line_use_the_status_view_of_sites_no_longer_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``site status`` counts a site no longer read as done (waiting 0,
    known = handled); the doctor's line and invariants totals used the raw
    rows, so the brief and health totals changed with whichever ran last,
    and I5 (raw rows against a copy of them) could never see it."""
    import json

    from workgraph.agents.study import cli_site_status as st
    from workgraph.agents.study import siteindex_doctor as doctor
    from workgraph.agents.study import siteindex_query as query
    from workgraph.agents.study.siteindex import crawl
    from workgraph.agents.study.siteindex import signin as si

    paths = HubPaths(tmp_path)
    _clean(paths)
    _gone_site(paths)
    monkeypatch.setattr(crawl, "candidates", lambda p, alive=True: [{"host": H}])
    monkeypatch.setattr(si, "choices", lambda p: {})
    monkeypatch.setattr(inv, "goal_version", lambda *a: VER)
    raw = query.status(paths)
    view = query.status(paths)
    assert st._no_longer_read(paths, view) == {G}  # the CLI, unchanged
    want = metrics.totals(view)  # the totals `site status` prints
    assert want["waiting"] == 0 and metrics.totals(raw)["waiting"] == 7
    snap = {r["host"]: dict(r) for r in raw}
    assert inv.i5(raw, snap) == []  # the old I5: raw against raw, green
    # the doctor without the status view differs from status; with it, equal
    assert "waiting 0!=7" in inv.i5(view, snap)
    # past snapshots with G failing: stuck() reads the raw snapshot rows
    days = doctor.folder(paths) / "days"
    days.mkdir(parents=True)
    for d in ("2026-12-24", "2026-12-25"):
        (days / f"{d}.json").write_text(json.dumps({G: {"fixable": 2}}))
    state: dict[str, Any] = {}
    doctor.daily(paths, state, dt.date(2026, 12, 26), lambda m: None)
    data = inv.load(paths)
    assert data["totals"] == want  # brief and health show the status line
    assert data["I5"]["diff"] == [] and data["I5"]["no_longer_read"] == 1
    assert inv.i5(view, snap, {G}) == []
    saved = json.loads((days / "2026-12-26.json").read_text())
    assert saved[G]["waiting"] == 7 and saved[G]["queued"] == 7  # raw rows kept
    assert state["stuck"] == [G] and state["no_longer_read"] == [G]
    doctor.report(paths, state)
    text = (doctor.folder(paths) / "latest.md").read_text()
    assert f"- {metrics.line(want)}" in text  # the doctor line = status totals


def test_each_broken_check_has_its_own_health_issue_id() -> None:
    """``issue_id`` folds digits: "site invariant I3" and "... I4" gave one
    id (dad1d5) for all five checks until each got a check word."""
    from workgraph.agents.health import issues, providers

    assert set(inv.WORDS) == set(inv.CHECKS)
    data = {
        "checked": "2026-12-26T10:00:00",
        "hosts": {H: {k: 1 for k in ("I1", "I2", "I3", "I4")}},
        "I5": {"diff": ["indexed: 1 != 2"]},
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(inv, "load", lambda _p: data)
        found = providers.site_invariants(
            HubPaths(Path("/nonexistent")), dt.date(2026, 12, 20)
        )
    assert len(found) == 5
    assert len({f.id for f in found}) == 5
    assert all(issues.issue_id(f.feature, f.name, f.sig) == f.id for f in found)


def test_health_is_not_green_on_results_for_an_older_goal(tmp_path: Path) -> None:
    """After a goal change the saved checks read 0 with every page out of
    date, and health closed the issue, until a site run counted again
    (2026-12-27: 31,000 pages)."""
    from workgraph.agents.health import providers
    from workgraph.agents.study.siteindex import goal as gm

    paths, day = HubPaths(tmp_path), dt.date(2026, 12, 20)
    gm.save(paths, gm.from_text("backend", "kafka"))
    ver = gm.version(gm.active(paths))
    _clean(paths)
    with store.connect(paths, H) as con:
        con.execute("UPDATE pages SET goal_ver=?", (ver,))
    inv.run(paths, None, None, ver=ver)
    inv.remember_totals(paths, [])
    assert inv.current(paths) == inv.load(paths)
    assert providers.live_checks(paths) == {providers.INVARIANT}
    assert "out of date" not in providers.summaries(paths)["study-sites"]

    gm.save(paths, gm.from_text("backend", "kafka, raft"))  # nothing counted since
    assert inv.current(paths)["stale"] == [H]
    assert inv.load(paths)["stale"] == []  # the saved file is only read
    assert providers.live_checks(paths) == set()  # closes no issue
    assert "1 sites out of date" in providers.summaries(paths)["study-sites"]

    inv.run(paths, None, None, ver=gm.version(gm.active(paths)))
    (found,) = providers.site_invariants(paths, day)
    assert found.text.startswith("I3") and found.text.endswith(": 2")


def test_without_goals_or_with_unreadable_ones_the_saved_result_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    assert inv.current(paths) == inv.load(paths)  # never checked
    _clean(paths)
    inv.run(paths, None, None, ver=VER)
    assert inv.current(paths) == inv.load(paths)  # no goals

    def unreadable(*_: Any) -> str:
        raise ValueError("goals")

    monkeypatch.setattr(inv, "goal_version", unreadable)
    assert inv.current(paths) == inv.load(paths)
