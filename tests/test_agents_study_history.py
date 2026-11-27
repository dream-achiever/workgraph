# SPDX-License-Identifier: Apache-2.0
"""Study history (ADR-0077 §33): job pages, visit filtering, what is kept,
incremental sync from a fake Chromium profile, and recall cards. No network,
no real browser, no model: the History database and the chat are fakes."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import history, history_jobs, history_recall, srs

TODAY = dt.date(2026, 11, 26)
LEARN = {"eugeneyan.com", "hellointerview.com"}


def _us(day: str, hour: int = 10) -> int:
    t = dt.datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00")
    return int((t - history.EPOCH).total_seconds() * 1_000_000)


def make_history(
    path: Path,
    visits: list[tuple[str, str, str, int]],
    terms: list[tuple[str, str]] | None = None,
) -> None:
    """``visits``: (url, title, day, transition); ``terms``: (term, day)."""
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
    for i, (url, title, day, tr) in enumerate(visits, 1):
        con.execute("INSERT INTO urls VALUES (?,?,?,?)", (i, url, title, _us(day)))
        con.execute(
            "INSERT INTO visits VALUES (?,?,?,?)", (i, i, _us(day, 9 + i % 10), tr)
        )
    for j, (term, day) in enumerate(terms or [], 1000):
        con.execute(
            "INSERT INTO urls VALUES (?,?,?,?)",
            (j, f"https://g.com/s?q={j}", term, _us(day)),
        )
        con.execute(
            "INSERT INTO keyword_search_terms VALUES (1,?,?,?)", (j, term, term)
        )
    con.commit()
    con.close()


def chrome(home: Path, email: str = "me@example.com") -> Path:
    root = home / "Library/Application Support/Google/Chrome"
    root.mkdir(parents=True, exist_ok=True)
    (root / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": email}}}})
    )
    return root / "Default" / "History"


# ------------------------------------------------------------------ jobs
@pytest.mark.parametrize(
    ("url", "title", "company", "role"),
    [
        (
            "https://jobs.lever.co/acme/1b2c3d4e-5f/apply",
            "Acme - Agentic Systems Engineer",
            "Acme",
            "Agentic Systems Engineer",
        ),
        (
            "https://jobs.ashbyhq.com/zed/6871e6ed-0358/application",
            "Designer @ Zed",
            "Zed",
            "Designer",
        ),
        (
            "https://boards.greenhouse.io/stripe/jobs/123456",
            "Job Application for Backend Engineer at Stripe",
            "Stripe",
            "Backend Engineer",
        ),
        (
            "https://apply.workable.com/toloka-ai/j/07A6121198/apply/",
            "Senior Software Engineer - Agent Evaluation - Mindrift - Application",
            "Mindrift",
            "Senior Software Engineer - Agent Evaluation",
        ),
        (
            "https://www.linkedin.com/jobs/view/pod-lead-at-giantmind-4493713860",
            "Pod Lead | GiantMind Solutions | LinkedIn",
            "GiantMind Solutions",
            "Pod Lead",
        ),
        (
            "https://www.linkedin.com/jobs/view/4493713861",
            "Acme hiring Staff Engineer in Pune | LinkedIn",
            "Acme",
            "Staff Engineer",
        ),
        (
            "https://zillow.wd5.myworkdayjobs.com/External/job/Seattle/SWE_R123",
            "Software Engineer",
            "Zillow",
            "Software Engineer",
        ),
    ],
)
def test_job_pages_name_company_and_role(
    url: str, title: str, company: str, role: str
) -> None:
    job = history_jobs.parse(url, title)
    assert job is not None and (job.company, job.role) == (company, role)


@pytest.mark.parametrize(
    "url",
    [
        "https://jobs.ashbyhq.com/zed",  # the company's listing
        "https://jobs.workable.com/successful-unsubscribe",
        "https://www.google.com/search?q=site:greenhouse.io",
        "https://example.com/careers",
    ],
)
def test_listing_and_other_pages_are_not_jobs(url: str) -> None:
    assert history_jobs.parse(url, "Jobs") is None


def test_one_job_has_one_key_across_its_pages() -> None:
    a = history_jobs.parse("https://jobs.lever.co/acme/1b2c3d4e-5f", "Acme - SWE")
    b = history_jobs.parse(
        "https://jobs.lever.co/acme/1b2c3d4e-5f/thanks", "Acme - SWE"
    )
    assert a and b and a.key == b.key


def test_rounds_follow_the_role() -> None:
    assert "fde" in history_jobs.rounds_for("Senior Forward Deployed Engineer")
    assert "ai" in history_jobs.rounds_for("Applied AI Engineer")
    assert history_jobs.rounds_for("Software Engineer") == history_jobs.DEFAULT_ROUNDS


# ------------------------------------------------------------------ classify
def test_classify_keeps_only_study_kinds() -> None:
    table = {"system-design": {"design", "kafka"}}
    lc = history.classify(
        "https://leetcode.com/problems/two-sum/submissions/9/", "", LEARN, table
    )
    assert lc == {
        "kind": "leetcode",
        "key": "two-sum",
        "canon": "https://leetcode.com/problems/two-sum/",
    }
    vid = "https://www.youtube.com/watch?v=x"
    assert (
        history.classify(vid, "System Design Interview: Kafka", LEARN, table)["kind"]
        == "video"
    )
    assert history.classify(vid, "Funny cats", LEARN, table) is None
    art = "https://eugeneyan.com/writing/llm-patterns/"
    assert history.classify(art, "Patterns", LEARN, table) == {"kind": "read"}
    assert history.classify("https://eugeneyan.com/", "Home", LEARN, table) is None
    assert (
        history.classify(
            "https://mail.google.com/mail/u/0/#inbox", "Inbox", LEARN, table
        )
        is None
    )
    assert (
        history.classify(
            "https://netbanking.example.in/login-now", "Bank", LEARN, table
        )
        is None
    )


def test_searches_kept_only_when_a_concept_question() -> None:
    table = {"streaming": {"kafka", "rabbitmq"}, "databases": {"mongodb"}}
    data: dict[str, Any] = {"pages": {}, "searches": {}}
    n = history.merge_searches(
        data,
        [
            ("kafka vs rabbitmq", _us("2026-11-20")),
            ("mathieu mongodb", _us("2026-11-20")),
            ("netbanking login", _us("2026-11-20")),
            ("why does kafka need partitions", _us("2026-11-21")),
        ],
        table,
    )
    assert n == 2 and set(data["searches"]) == {
        "kafka vs rabbitmq",
        "why does kafka need partitions",
    }


# ------------------------------------------------------------------ sync
def test_sync_off_by_default_and_reads_only_opened_visits(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    hist = chrome(tmp_path)
    make_history(
        hist,
        [
            ("https://leetcode.com/problems/two-sum/", "Two Sum", "2026-11-20", 1),
            (
                "https://leetcode.com/problems/two-sum/description/",
                "Two Sum",
                "2026-11-21",
                0,
            ),
            (
                "https://leetcode.com/problems/lru-cache/",
                "LRU",
                "2026-11-21",
                8,
            ),  # reload
            ("https://jobs.lever.co/acme/1b2c3d4e-5f", "Acme - SWE", "2026-11-22", 0),
            (
                "https://jobs.lever.co/acme/1b2c3d4e-5f/apply",
                "Acme - SWE",
                "2026-11-22",
                7,
            ),
            (
                "https://jobs.lever.co/acme/1b2c3d4e-5f/thanks",
                "Acme - SWE",
                "2026-11-22",
                0,
            ),
            ("https://intra.corp.example/x/y-z", "Internal", "2026-11-22", 0),
        ],
        [("kafka vs rabbitmq", "2026-11-22")],
    )
    assert history.sync(paths, home=tmp_path) == {}  # off: nothing read
    cfg = history.config(paths)
    cfg.update(enabled=True, profiles=["me@example.com"])
    history.save_config(paths, cfg)
    out = history.sync(paths, home=tmp_path)
    assert out == {"leetcode": 1, "job": 1}
    data = history.load(paths)
    two = data["pages"]["https://leetcode.com/problems/two-sum/"]
    assert two["days"] == ["2026-11-20", "2026-11-21"] and two["last"] == "2026-11-21"
    job = next(r for r in data["pages"].values() if r["kind"] == "job")
    assert job["applied"] is True and job["company"] == "Acme"
    assert "lru-cache" not in json.dumps(data)  # a reload is not an opened visit
    assert "intra.corp" not in json.dumps(data)
    assert (history.folder(paths) / "pages.json").stat().st_mode & 0o077 == 0
    assert history.opened_problems(paths) == {"two-sum": "2026-11-21"}
    assert history.sync(paths, home=tmp_path) == {}  # the cursor: nothing new


def test_deny_and_unknown_profile(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    make_history(
        chrome(tmp_path), [("https://leetcode.com/problems/a-b/", "A", "2026-11-20", 1)]
    )
    logs: list[str] = []
    history.save_config(paths, {"enabled": True, "profiles": ["other@example.com"]})
    assert history.sync(paths, home=tmp_path, log=logs.append) == {}
    assert "no browser profile" in logs[0]
    history.save_config(
        paths, {"enabled": True, "profiles": [], "deny": ["leetcode.com"]}
    )
    assert history.sync(paths, home=tmp_path) == {}
    assert history.due(paths, dt.date.today() + dt.timedelta(days=1))


# ------------------------------------------------------------------ recall
TEXT = (
    "Retrieval augmented generation retrieves relevant passages from a vector index "
    "and adds them to the prompt so the model answers from current private data. "
    "Chunking splits documents into passages; embeddings map passages to vectors; "
    "a reranker orders the retrieved passages by relevance before generation. "
) * 6


def _read_page(paths: HubPaths, url: str, last: str = "2026-11-25") -> None:
    data = history.load(paths)
    data["pages"][url] = {
        "kind": "read",
        "host": "ex.com",
        "title": "RAG",
        "first": last,
        "last": last,
        "days": [last],
    }
    history.save(paths, data)


def fake_chat(cards: list[dict[str, str]]) -> Any:
    def chat(model: str, system: str, user: str, tokens: int) -> str:
        return json.dumps({"cards": cards})

    return chat


def test_grounded_gate() -> None:
    assert history_recall.grounded("retrieval passages reranker relevance", TEXT) == 1.0
    assert history_recall.grounded("quantum entanglement teleports photons", TEXT) < 0.3


def test_recall_writes_grounded_cards_into_spaced_review(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = "https://ex.com/learn/rag-basics"
    _read_page(paths, url)
    _read_page(paths, "https://ex.com/learn/old-post", last="2026-09-01")  # too old
    good = {
        "q": "Why does RAG add retrieved passages to the prompt?",
        "tldr": "So the model answers from current private data.",
        "answer": "Retrieval augmented generation retrieves relevant passages from a "
        "vector index and adds them to the prompt so the model answers from "
        "current private data.",
    }
    bad = {
        "q": "Who invented the transformer architecture first?",
        "tldr": "Vaswani et al.",
        "answer": "Attention Is All You Need was published at NeurIPS 2017 "
        "by Google Brain researchers.",
    }
    pages = {url: f"<html><title>RAG</title><main><p>{TEXT}</p></main></html>".encode()}
    n = history_recall.run(
        paths, fake_chat([good, bad]), "m", today=TODAY, get=pages.__getitem__
    )
    assert n == 1  # the ungrounded card is dropped
    deck = json.loads(history_recall.deck_path(paths).read_text())
    assert (
        deck["questions"][0]["source"] == url
        and "RAG" in deck["questions"][0]["answer_md"]
    )
    item = srs.load(paths)["items"]["deck:history-reads#1"]
    assert item["box"] == 0 and item["due"] == "2026-11-27"
    assert history.load(paths)["pages"][url]["cards"] == [1]
    assert (
        history_recall.run(
            paths, fake_chat([good]), "m", today=TODAY, get=pages.__getitem__
        )
        == 0
    )


def test_short_or_unreachable_pages_give_up_after_two_tries(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    url = "https://ex.com/learn/paywalled"
    _read_page(paths, url)

    def get(u: str) -> bytes:
        raise OSError("403")

    for _ in range(3):
        history_recall.run(paths, fake_chat([]), "m", today=TODAY, get=get)
    assert history.load(paths)["pages"][url]["card_tries"] == 2
    assert history_recall.todo(history.load(paths), TODAY) == []


# ------------------------------------------------- bulk opens, synced problems
def _raw_history(
    path: Path,
    visits: list[tuple[str, int, int]],
    url_only: list[tuple[str, str]] = (),  # type: ignore[assignment]
) -> None:
    """``visits``: (url, visit_time us, transition); ``url_only``: (url, day)
    pages the profile knows without a visit (synced from another device)."""
    make_history(path, [])
    con = sqlite3.connect(path)
    for i, (url, t, tr) in enumerate(visits, 1):
        con.execute("INSERT INTO urls VALUES (?,?,?,?)", (i, url, url, t))
        con.execute("INSERT INTO visits VALUES (?,?,?,?)", (i, i, t, tr))
    for j, (url, day) in enumerate(url_only, 500):
        con.execute("INSERT INTO urls VALUES (?,?,?,?)", (j, url, "P", _us(day)))
    con.commit()
    con.close()


def test_bulk_opened_needs_five_bookmark_opens_seconds_apart() -> None:
    t0 = _us("2026-11-26")
    burst = [(t0 + i * 400_000, 2) for i in range(5)]
    assert history.bulk_opened(burst) == {0, 1, 2, 3, 4}
    assert history.bulk_opened(burst[:4]) == set()  # four tabs: could be reading
    spread = [(t0 + i * 10_000_000, 2) for i in range(6)]  # 10 s apart
    assert history.bulk_opened(spread) == set()
    mixed = [(t0 + i * 400_000, 0 if i == 2 else 2) for i in range(6)]
    assert history.bulk_opened(mixed) == {0, 1, 3, 4, 5}  # links never bulk


def test_open_all_tabs_are_not_reading_but_a_later_click_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(history, "learning_hosts", lambda p: LEARN)
    t0 = _us("2026-11-26", 8)
    posts = [f"https://eugeneyan.com/writing/post-{i}/" for i in range(6)]
    _raw_history(
        chrome(tmp_path),
        [
            *[(u, t0 + i * 300_000, 2) for i, u in enumerate(posts)],
            (posts[0], _us("2026-11-26", 15), 0),  # clicked later: read
            ("https://leetcode.com/problems/two-sum/", t0 + 2_000_000, 2),
        ],
        [("https://leetcode.com/problems/lru-cache/description/", "2026-09-01")],
    )
    history.save_config(paths, {"enabled": True, "profiles": []})
    history.sync(paths, home=tmp_path)
    pages = history.load(paths)["pages"]
    reads = [u for u, r in pages.items() if r["kind"] == "read"]
    assert reads == [posts[0]] and pages[posts[0]]["days"] == ["2026-11-26"]
    # a problem opened in a burst still counts: you opened it
    assert history.opened_problems(paths) == {
        "two-sum": "2026-11-26",
        "lru-cache": "2026-09-01",  # synced, no visit of its own
    }


def test_rebuild_drops_bulk_only_reads_and_keeps_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(history, "learning_hosts", lambda p: LEARN)
    t0 = _us("2026-11-21", 8)
    bulk = [f"https://eugeneyan.com/writing/bulk-post-{i}/" for i in range(5)]
    _raw_history(
        chrome(tmp_path),
        [
            ("https://eugeneyan.com/writing/kept-post-one/", _us("2026-11-20"), 0),
            *[(u, t0 + i * 300_000, 2) for i, u in enumerate(bulk)],
        ],
        [("https://leetcode.com/problems/two-sum/", "2026-09-01")],
    )
    history.save_config(paths, {"enabled": True, "profiles": []})
    row = {"kind": "read", "first": "2026-11-21", "days": ["2026-11-21"]}
    data = history.load(paths)
    data["pages"] = {
        bulk[0]: dict(row),  # kept earlier, but only ever opened in bulk
        "https://eugeneyan.com/writing/kept-post-one/": {**row, "title": "Kept"},
        "https://eugeneyan.com/writing/old-post-one/": {**row, "first": "2026-05-01"},
    }
    history.save(paths, data)
    history.rebuild(paths, home=tmp_path)
    pages = history.load(paths)["pages"]
    assert bulk[0] not in pages
    assert pages["https://eugeneyan.com/writing/kept-post-one/"]["title"] == "Kept"
    assert "https://eugeneyan.com/writing/old-post-one/" in pages
    assert "https://leetcode.com/problems/two-sum/" in pages  # added by today's rules
