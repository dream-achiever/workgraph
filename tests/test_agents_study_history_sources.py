# SPDX-License-Identifier: Apache-2.0
"""Study history sources: interview-prep sites, coding judges, AI chat titles,
AMP links, pages older than the browser's visits, Google Takeout and the
keep/drop explanation. Fake Chromium database; no network, no model."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import zipfile
from pathlib import Path

from workgraph.agents import HubPaths
from workgraph.agents.study import history, sites_catalog

TABLE = sites_catalog.fields()  # the shipped study fields, as sync uses


def _us(day: str, hour: int = 10) -> int:
    t = dt.datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00")
    return int((t - history.EPOCH).total_seconds() * 1_000_000)


def _db(path: Path, visits: list[tuple[str, str, str]],
        no_visit: list[tuple[str, str, str]]) -> None:  # fmt: skip
    """``visits``: opened (link) visits; ``no_visit``: url rows only (synced
    from another device or older than the browser's visits)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT, title TEXT, "
        "last_visit_time INTEGER);"
        "CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER,"
        " transition INTEGER);"
        "CREATE TABLE keyword_search_terms(keyword_id INTEGER, url_id INTEGER, "
        "term TEXT, normalized_term TEXT);"
    )
    for i, (url, title, day) in enumerate(visits, 1):
        con.execute("INSERT INTO urls VALUES (?,?,?,?)", (i, url, title, _us(day)))
        con.execute("INSERT INTO visits VALUES (?,?,?,?)", (i, i, _us(day, 9 + i), 0))
    for j, (url, title, day) in enumerate(no_visit, 500):
        con.execute("INSERT INTO urls VALUES (?,?,?,?)", (j, url, title, _us(day)))
    con.commit()
    con.close()


def _profile(home: Path) -> Path:
    root = home / "Library/Application Support/Google/Chrome"
    root.mkdir(parents=True, exist_ok=True)
    (root / "Local State").write_text(json.dumps(
        {"profile": {"info_cache": {"Default": {"user_name": "me@example.com"}}}}
    ))  # fmt: skip
    return root / "Default" / "History"


def _on(paths: HubPaths) -> None:
    cfg = history.config(paths)
    cfg.update(enabled=True, profiles=["me@example.com"])
    history.save_config(paths, cfg)


def _why(url: str, title: str = "") -> str:
    row, why = history.classify_why(url, title, set(), TABLE)
    return f"{row['kind']}: {why}" if row else f"drop: {why}"


def test_prep_sites_judges_and_general_sites() -> None:
    assert _why("https://www.geeksforgeeks.org/dsa/union-find-algorithm/") == (
        "read: article on a learning site"
    )
    assert _why("https://www.geeksforgeeks.org/").startswith("drop: learning site")
    assert _why("https://codeforces.com/problemset/problem/4/A").startswith("problem")
    row, _ = history.classify_why(
        "https://workat.tech/problem-solving/approach/mps/max-product-subarray",
        "Editorial", set(), TABLE,
    )  # fmt: skip
    assert row and row["key"] == "workat:max-product-subarray"
    lc = history.classify("https://leetcode.com/contest/weekly-contest-262/problems/"
                          "stock-price-fluctuation/", "", set(), TABLE)  # fmt: skip
    assert lc and lc["key"] == "stock-price-fluctuation"
    exp = "https://leetcode.com/discuss/interview-experience/123/acme-sde2-loop"
    assert _why(exp).startswith("read")
    assert _why("https://leetcode.com/u/someone").startswith("drop")
    medium = "https://medium.com/@a/system-design-interview-rate-limiter-1a2b"
    assert _why(medium, "System design interview: rate limiter").startswith("read")
    assert _why(medium, "My trip to the mountains").startswith(
        "drop: general site, title not"
    )
    assert _why("https://example.org/a/b-c") == "drop: not a learning site"


def test_ai_chat_titles_are_questions_not_pages() -> None:
    url = "https://chatgpt.com/c/68f0-ab"
    assert _why(url, "Singleton pattern design all implementation approaches") == (
        "ask: ai chat on a study topic"
    )
    assert _why(url, "New chat") == "drop: ai chat without a title"
    # one study-field word alone ("process") is not a topic
    assert _why(url, "Pluxee balance refund process").startswith("drop")
    assert _why(url, "Salesforce DSA questions").startswith("ask")
    assert _why(url, "Birthday gift ideas") == "drop: ai chat, not a study topic"
    pasted = (
        "subject: feedback on the project workflow - jane doe hi team, i am "
        "writing to share an update on my progress and the system design"
    )
    assert _why(url, pasted) == "drop: ai chat titled with a pasted message"


def test_amp_links_unwrap_to_the_page() -> None:
    amp = "https://www.google.co.in/amp/s/www.geeksforgeeks.org/data-types-in-c/amp/"
    assert history.unwrap(amp) == "https://www.geeksforgeeks.org/data-types-in-c/"
    assert history.unwrap("https://x.org/a") == "https://x.org/a"


def test_sync_keeps_pages_without_visits_and_chat_questions(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _db(
        _profile(tmp_path),
        [("https://chatgpt.com/c/1", "Kafka consumer lag interview question",
          "2026-11-20"),
         ("https://www.geeksforgeeks.org/lru-cache-implementation/", "LRU Cache",
          "2026-11-21")],
        [("https://www.google.co.in/amp/s/www.geeksforgeeks.org/"
          "operating-systems-need-and-functions/", "OS - GeeksforGeeks", "2026-07-01"),
         ("https://bank.example/login", "Bank", "2026-07-02")],
    )  # fmt: skip
    _on(paths)
    out = history.sync(paths, home=tmp_path)
    assert out == {"read": 2}
    data = history.load(paths)
    assert (
        "https://www.geeksforgeeks.org/operating-systems-need-and-functions/"
        in (data["pages"])
    )
    q = data["searches"]["kafka consumer lag interview question"]
    assert q["source"] == "chat" and q["n"] == 1
    assert not any("bank" in u for u in data["pages"])
    rep = history.explain(paths, home=tmp_path)
    assert rep["kept"] == 3 and rep["totals"]["kept:ask"] == 1
    assert rep["totals"]["drop:sign-in, redirect or account page"] == 1


def test_takeout_import_adds_old_history_without_moving_cursors(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _db(_profile(tmp_path), [], [])
    _on(paths)
    rows = [
        {"url": "https://www.geeksforgeeks.org/consistent-hashing/",
         "title": "Consistent Hashing", "time_usec": 1_600_000_000_000_000,
         "page_transition": "LINK"},
        {"url": "https://leetcode.com/problems/two-sum/", "title": "Two Sum",
         "time_usec": 1_600_000_100_000_000, "page_transition": "TYPED"},
        {"url": "https://www.geeksforgeeks.org/consistent-hashing/",
         "title": "Consistent Hashing", "time_usec": 1_600_000_200_000_000,
         "page_transition": "RELOAD"},
        {"url": "chrome://settings", "title": "", "time_usec": 1, "page_transition":
         "TYPED"},
    ]  # fmt: skip
    z = tmp_path / "takeout.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Takeout/Chrome/History.json", json.dumps({"Browser History": rows}))
    out = history.import_takeout(paths, z)
    assert out == {"read": 1, "leetcode": 1}
    page = history.load(paths)["pages"]["https://leetcode.com/problems/two-sum/"]
    assert page["first"] == "2020-09-13"
    assert history.config(paths)["cursors"] == {}
    assert history.import_takeout(paths, z) == {}  # again: nothing new
    bad = tmp_path / "x.json"
    bad.write_text("{}")
    try:
        history.import_takeout(paths, bad)
    except ValueError as exc:
        assert "Browser History" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("a non-Takeout file must be refused")
