# SPDX-License-Identifier: Apache-2.0
"""Study history edge paths (ADR-0077 §33): profiles, bulk bursts, unreadable
History files, rebuild/explain on bad input and Takeout edge rows.

Only fake Chromium History SQLite files under tmp_path are read; the real
browser and home folder are never touched."""

from __future__ import annotations

import datetime as dt
import json
import zipfile
from pathlib import Path

import pytest

from test_agents_study_history import _us, chrome, make_history
from workgraph.agents import HubPaths
from workgraph.agents.study import history, sites_catalog


def _on(paths: HubPaths, **extra: object) -> None:
    cfg = history.config(paths)
    cfg.update(enabled=True, profiles=[], **extra)
    history.save_config(paths, cfg)


def test_job_company_from_companies_path() -> None:
    assert history._job_company("x.io", "/companies/acme-labs/jobs/1", "") == (
        "Acme Labs"
    )


def test_board_posting_is_a_job_and_general_index_is_dropped() -> None:
    table = sites_catalog.fields()
    row, why = history.classify_why(
        "https://example-board.io/jobs/98765-senior-backend",
        "Senior Backend | X",
        set(),
        table,
    )
    assert why == "job board posting"
    assert row is not None and row["key"] == "board:example-board.io:98765"
    assert row["role"] == "Senior Backend"
    assert history.classify_why("https://dev.to/tags", "tags", set(), table) == (
        None,
        "general site, not an article",
    )


def test_clean_url_keeps_only_the_video_id() -> None:
    assert (
        history._clean_url("https://www.youtube.com/watch?v=abc&t=10&utm_source=x")
        == "https://www.youtube.com/watch?v=abc"
    )


def test_not_reading_sign_in_pages() -> None:
    assert history._not_reading("https://leetcode.com/accounts/login/", set())
    assert history._not_reading("https://app.example.com/x", set())
    assert not history._not_reading("https://app.example.com/x", {"app.example.com"})


def test_profiles_lists_only_folders_with_history(tmp_path: Path) -> None:
    hist = chrome(tmp_path)
    make_history(hist, [])
    (hist.parent.parent / "Profile 2").mkdir()  # no History file
    assert history.profiles(tmp_path) == [("Chrome", "Default", "me@example.com")]
    # files(): a matching profile without History is skipped too
    assert history.files(tmp_path, []) == [("Chrome", "Default", hist)]


def test_bulk_burst_ends_at_a_gap() -> None:
    step = 1_000_000
    rows = [(i * step, history.AUTO_BOOKMARK) for i in range(5)]
    rows += [(20 * step, history.AUTO_BOOKMARK), (21 * step, 0)]
    assert history.bulk_opened(rows) == {0, 1, 2, 3, 4}


def test_visits_reads_a_copy_with_its_wal_file(tmp_path: Path) -> None:
    db = tmp_path / "p" / "History"
    make_history(db, [("https://leetcode.com/problems/a-b/", "A", "2026-11-20", 1)])
    (tmp_path / "p" / "History-journal").write_bytes(b"")
    vs, terms = history.visits(db)
    assert [v.url for v in vs] == ["https://leetcode.com/problems/a-b/"]
    assert terms == []


def test_merge_fills_missing_title_and_role() -> None:
    at = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)
    data: dict[str, dict[str, object]] = {
        "pages": {"k": {"url": "k", "host": "x.io", "title": "", "last": "2026-11-19"}},
        "searches": {},
    }
    v = history.Visit("https://x.io/a", "Real Title", at, 1)
    row = {"kind": "job", "canon": "k", "role": "SWE", "applied": True}
    assert history.merge(data, iter([(v, row)]), set()) == 0
    page = data["pages"]["k"]
    assert page["title"] == "Real Title" and page["role"] == "SWE"
    assert page["applied"] is True and page["last"] == "2026-11-20"


def test_merge_searches_needs_a_study_word() -> None:
    table = sites_catalog.fields()
    data: dict[str, dict[str, object]] = {"searches": {}}
    assert history.merge_searches(data, [("how do i cook pasta", 1)], table) == 0
    assert data["searches"] == {}


def test_sync_skips_an_unreadable_profile(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    hist = chrome(tmp_path)
    hist.parent.mkdir(parents=True)
    hist.write_bytes(b"not a sqlite file at all" * 50)
    _on(paths)
    logs: list[str] = []
    assert history.sync(paths, home=tmp_path, log=logs.append) == {}
    assert any("unreadable" in m for m in logs)
    assert history.oldest_visit(hist) is None


def test_oldest_visit_is_the_first_day(tmp_path: Path) -> None:
    db = tmp_path / "History"
    make_history(
        db,
        [
            ("https://leetcode.com/problems/a-b/", "A", "2026-11-20", 1),
            ("https://leetcode.com/problems/c-d/", "C", "2026-11-02", 1),
        ],
    )
    assert history.oldest_visit(db) == dt.date(2026, 11, 2)


def test_rebuild_off_and_without_readable_profile(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert history.rebuild(paths, home=tmp_path) == {}
    hist = chrome(tmp_path)
    hist.parent.mkdir(parents=True)
    hist.write_bytes(b"garbage" * 100)
    _on(paths)
    logs: list[str] = []
    assert history.rebuild(paths, home=tmp_path, log=logs.append) == {}
    assert logs == ["history: no readable profile; nothing rebuilt"]


def test_rebuild_drops_chat_titles_todays_rules_refuse(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    make_history(
        chrome(tmp_path),
        [("https://leetcode.com/problems/a-b/", "A", "2026-11-20", 1)],
    )
    _on(paths)
    data = history.load(paths)
    long_title = "please review this email " * 10
    data["searches"][long_title] = {"source": "chat", "first": "2026-11-01"}
    data["searches"]["what is a kafka partition"] = {"source": "chat"}
    history.save(paths, data)
    logs: list[str] = []
    history.rebuild(paths, home=tmp_path, log=logs.append)
    searches = history.load(paths)["searches"]
    assert long_title not in searches
    assert "what is a kafka partition" in searches
    assert any("1 chat title(s) today's rules drop" in m for m in logs)


def test_explain_counts_each_page_once_and_bulk_opens(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    good = chrome(tmp_path)
    article = "https://eugeneyan.com/writing/system-design-for-recsys/"
    visits = [(article, "Recsys system design", "2026-11-20", 1)] * 2
    make_history(good, visits)
    # a second profile whose History is unreadable is skipped
    bad = good.parent.parent / "Profile 1" / "History"
    bad.parent.mkdir()
    bad.write_bytes(b"garbage" * 100)
    _on(paths)
    rep = history.explain(paths, home=tmp_path)
    assert rep["pages"] == 1


def test_explain_marks_bulk_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    db = chrome(tmp_path)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    _on(paths)
    at = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)
    v = history.Visit("https://x.io/a", "t", at, 1, bulk=True)
    monkeypatch.setattr(history, "read_db", lambda f, since=0: ([v], [], []))
    monkeypatch.setattr(
        history, "classify_why", lambda *a: ({"kind": "read"}, "article")
    )
    rep = history.explain(paths, home=tmp_path)
    assert rep["totals"] == {"drop:opened in a bulk 'Open all' burst": 1}
    assert rep["kept"] == 0


def test_takeout_skips_bad_rows_and_counts_questions(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    rows = [
        "not a row",
        {"url": "https://leetcode.com/problems/a-b/", "time_usec": -1},
        {"url": "https://leetcode.com/problems/a-b/", "time_usec": "x"},
        {
            "url": "https://chatgpt.com/c/123",
            "title": "what is a kafka partition",
            "time_usec": 1_600_000_000_000_000,
            "page_transition": "LINK",
        },
    ]
    f = tmp_path / "History.json"
    f.write_text(json.dumps({"Browser History": rows}))
    with pytest.raises(ValueError, match="history is off"):
        history.import_takeout(paths, f)
    _on(paths)
    assert history.import_takeout(paths, f) == {"questions": 1}


def test_takeout_zip_without_history(tmp_path: Path) -> None:
    z = tmp_path / "t.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Takeout/Other.json", "{}")
    with pytest.raises(ValueError, match=r"no Chrome/History\.json"):
        history.read_takeout(z)


def test_us_helper_matches_epoch() -> None:
    assert _us("1601-01-01", 0) == 0
