# SPDX-License-Identifier: Apache-2.0
"""Coverage counts topics the Porter-stemmed FTS missed; index pages back the
daily answers (ADR-0077 §39.9)."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import refs
from workgraph.agents.study import siteindex_coverage as cov
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_ground as ground
from workgraph.agents.study import siteindex_store as store

LONG = "word " * 400


def _page(paths: HubPaths, host: str, path: str, title: str, goal: float | None,
          **row: object) -> str:  # fmt: skip
    url = f"https://{host}{path}"
    with store.connect(paths, host) as con:
        store.save_page(
            con,
            {
                "url": url,
                "title": title,
                "kind": "post",
                "status": "ok",
                "headings": [title],
                "text": f"{title}. {LONG}",
            }
            | row,
        )
        if goal is not None:
            con.execute(
                "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'g', ?, 0, '[]')",
                (url, goal),
            )
        con.commit()
    return url


def test_coverage_counts_words_porter_stems_differently(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    g = gm.from_text("g", "dynamic programming, operating systems, performance")
    _page(paths, "a.example.com", "/dp", "Dynamic Programming Patterns", 0.9)
    _page(paths, "a.example.com", "/os", "Operating Systems: Processes", 0.9)
    _page(paths, "b.example.com", "/perf", "Backend Performance Tuning", 0.9)
    _page(paths, "b.example.com", "/low", "Dynamic programming", 0.2)  # not relevant
    out = cov.coverage(paths, [g])
    pages = {t["topic"]: t["pages"] for t in out["goals"][0]["topics"]}
    # before: FTS prefix "dynamic"* never matched the stored Porter stem "dynam"
    for topic in ("dynamic programm", "operat system", "performanc"):
        assert pages[topic] == 1, pages
    gaps = {x["topic"] for x in out["goals"][0]["gaps"]}
    assert not gaps & {"dynamic programm", "operat system", "performanc"}


def test_coverage_keeps_at_most_three_pages_per_site(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    g = gm.from_text("g", "consistent hashing")
    for i in range(5):
        _page(paths, "a.example.com", f"/ch{i}", f"Consistent hashing part {i}", 0.8)
    topic = cov.coverage(paths, [g])["goals"][0]["topics"][0]
    assert topic["pages"] == cov.PER_SITE


def test_ground_picks_public_relevant_articles_one_per_site(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    best = _page(paths, "a.example.com", "/ch", "Consistent Hashing Explained", 0.95)
    _page(paths, "a.example.com", "/ch2", "Consistent hashing again", 0.6)
    other = _page(paths, "b.example.com", "/ring", "Consistent hashing rings", 0.7)
    _page(paths, "c.example.com", "/paid", "Consistent Hashing", 0.99, signed=1)
    _page(paths, "d.example.com", "/list", "Consistent hashing", 0.99, kind="course")
    _page(paths, "e.example.com", "/stub", "Consistent hashing", 0.99, text="short")
    _page(paths, "f.example.com", "/off", "Consistent hashing", 0.1)
    _page(
        paths,
        "g.example.com",
        "/tag",
        "Tagged posts",
        0.9,
        headings=["consistent hashing"],
    )
    got = ground.pages_for(paths, "consistent hashing", k=5)
    assert [r["url"] for r in got] == [best, other]  # signed/listing/stub/off/tag out
    assert ground.pages_for(paths, "consistent hashing", skip={best})[0]["url"] == other
    assert ground.pages_for(paths, "", k=5) == []


def test_ground_site_without_goal_scores_still_counts(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    url = _page(paths, "a.example.com", "/rl", "Rate limiter design", None)
    assert [r["url"] for r in ground.pages_for(paths, "rate limiter")] == [url]


def test_with_sites_adds_index_pages_and_respects_switch(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    url = _page(paths, "a.example.com", "/ch", "Consistent Hashing Explained", 0.9)
    docs = refs.with_sites(paths, "consistent hashing", [])
    assert [d.url for d in docs] == [url] and docs[0].tier == "expert"
    assert refs.with_sites(paths, "consistent hashing", [docs[0]]) == [docs[0]]
    cfg = cfgmod.load(paths)
    cfg.site_ground = False
    cfgmod.save(paths, cfg)
    assert refs.with_sites(paths, "consistent hashing", []) == []


def test_uncovered_topics_count_as_empty_for_lift_and_planner(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_thin as thin

    paths = HubPaths(home=tmp_path)
    g = gm.from_text("g", "fan-out on write, consistent hashing")
    _page(paths, "a.example.com", "/ch", "Consistent hashing", 0.9)
    gaps = cov.uncovered(paths, [g])
    assert ("g", "fan out writ") in gaps and ("g", "consistent hash") not in gaps
    # the grid counted a 2-of-3-word hit, so on its own the topic is not empty
    cell = {"topic": "fan out writ", "roles": {"learn": 1}, "complete": False}
    grid = {"goals": [{"goal": "g", "topics": [cell]}]}
    assert thin.empty(grid, [g]) == []
    assert [t["label"] for t in thin.empty(grid, [g], gaps)] == ["fan out writ"]
    lifted = thin.from_grid(grid, [g], gaps)
    url = "https://x.example/fundamentals/celebrity-problem-and-hybrid-fanout"
    assert thin.hit(lifted, "", url) and not thin.hit(
        thin.from_grid(grid, [g]), "", url
    )


def test_ground_finds_a_long_concept_by_its_core_not_every_word(tmp_path: Path) -> None:
    # before: every word of "...: checkpoints and retries" had to be in a title
    paths = HubPaths(home=tmp_path)
    url = _page(paths, "a.example.com", "/de", "Durable execution for agents", 0.9)
    _page(paths, "b.example.com", "/x", "Checkpoints in video games", 0.9)
    got = ground.pages_for(
        paths, "Durable execution for long-running agents: checkpoints and retries"
    )
    assert [r["url"] for r in got] == [url]


def test_ground_words_keep_acronyms_drop_glued_and_stem_lightly() -> None:
    assert ground.words_of("Distributed KV caching for LLM inference") == [
        "distributed",
        "kv",
        "caching",
        "llm",
        "inference",
    ]
    assert ground.words_of("STAR and STAR+L answers") == ["star", "answer"]
    assert ground.words_of("C++ retries") == ["c++", "retr*"]
    assert ground.core_words("Raft consensus: leader election") == [
        "raft",
        "consensus",
    ]
    # one word before the colon is a course name: the whole concept counts
    assert ground.core_words("Go programming: Hello World") == [
        "programming",
        "hello",
        "world",
    ]


def test_ground_star_is_a_whole_word_not_start(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    star = _page(paths, "a.example.com", "/s", "The STAR method for answers", 0.9)
    _page(paths, "b.example.com", "/t", "Start answering interview questions", 0.9)
    got = ground.pages_for(paths, "STAR answers")
    assert [r["url"] for r in got] == [star]


def test_ground_rare_words_outweigh_common_ones(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for i in range(8):  # "answers" is everywhere, "star" on one page
        _page(paths, "c.example.com", f"/a{i}", f"Interview answers {i}", 0.9)
    star = _page(paths, "a.example.com", "/s", "STAR stories", 0.9)
    got = ground.pages_for(paths, "STAR answers", k=1)
    assert [r["url"] for r in got] == [star]


def test_searched_references_off_topic_are_dropped_curated_kept() -> None:
    doc = refs.Doc
    neil = doc(
        "Wikipedia: Neil Young",
        "https://en.wikipedia.org/wiki/Neil_Young",
        "basic",
        "x",
    )
    atm = doc(
        "Wikipedia: Asynchronous Transfer Mode",
        "https://en.wikipedia.org/wiki/ATM_net",
        "basic",
        "x",
    )
    ch = doc(
        "Wikipedia: Consistent hashing",
        "https://en.wikipedia.org/wiki/Consistent_hashing",
        "basic",
        "x",
    )
    opt = doc(
        "arXiv: An Inertial Newton Algorithm for Deep Learning",
        "https://arxiv.org/abs/1",
        "expert",
        "x",
    )
    mine = doc("My chosen page", "https://example.com/p", "expert", "x")
    assert refs.on_topic("Blue-green deployments", [neil, mine]) == [mine]
    assert refs.on_topic("Design an ATM", [atm]) == []
    assert refs.on_topic("Consistent hashing and virtual nodes", [ch]) == [ch]
    assert refs.on_topic("Machine learning: Generative AI Deep Dive", [opt]) == []


def test_a_part_backs_a_concept_only_when_a_page_names_the_part(tmp_path: Path) -> None:
    # 2026-12-10 "reading:" line: one word ("window") of the part "context
    # windows" pulled a Windows TCP post and sliding-window pages into the pack
    paths = HubPaths(home=tmp_path)
    good = _page(
        paths, "a.example.com", "/c",
        "Coding Agents Don't Need Bigger Context Windows", 0.9,
    )  # fmt: skip
    _page(
        paths, "b.example.com", "/d",
        "Boosting Dropbox upload speed and making Windows' TCP stack faster", 0.9,
    )  # fmt: skip
    _page(paths, "c.example.com", "/s", "Variable Length Sliding Window", 0.9)
    _page(paths, "d.example.com", "/i", "Sliding Window Interview Questions", 0.9)
    got = ground.pages_for(paths, "Tokenization and context windows")
    assert [r["url"] for r in got] == [good]
    assert ground.has_phrase(["context", "window"], "The Context-Window budget")
    assert not ground.has_phrase(["context", "window"], "context of a sliding window")


def test_a_compound_name_is_looked_up_by_its_main_ideas() -> None:
    from workgraph.agents.study import siteindex_ground as g

    assert g.parts_of("Large-scale incident command and organisational learning") == [
        "Large-scale incident command",
        "incident command",
        "organisational learning",
    ]
    # the setting after "for"/"in" is never searched alone
    assert g.parts_of("Distributed KV caching for LLM inference") == [
        "Distributed KV caching"
    ]
    assert g.parts_of("Bloom filters") == []
