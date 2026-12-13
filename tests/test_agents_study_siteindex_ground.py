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
    # a compound name keeps a title that names one of its parts as a phrase
    # (2 of 5 core words dropped "Incident Command System" before 2026-12-11)
    long = "Large-scale incident command and organisational learning"
    ics = doc("Wikipedia: Incident Command System",
              "https://en.wikipedia.org/wiki/ICS", "basic", "x")  # fmt: skip
    evac = doc("Wikipedia: Emergency evacuation",
               "https://en.wikipedia.org/wiki/Evac", "basic", "x")  # fmt: skip
    loose = doc("Wikipedia: Command line incident",
                "https://en.wikipedia.org/wiki/C2", "basic", "x")  # fmt: skip
    assert refs.on_topic(long, [ics, evac, loose]) == [ics]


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


# ------------------------------------------------------------------ meaning
# Pages that teach a concept in other words: their stored vectors (page_vec)
# back it when the word rules find too few pages. Toy 3-d vectors, no model.
def _vec(paths: HubPaths, url: str, vec: list[float], model: str = "emb") -> None:
    from workgraph.agents.study import siteindex_semantic as sem

    host = url.split("/")[2]
    with store.connect(paths, host) as con:
        con.execute(
            "INSERT OR REPLACE INTO page_vec(url, model, hash, vec) VALUES (?,?,?,?)",
            (url, model, "h", sem._pack(vec)),
        )
        con.commit()


def _meaning(vec: list[float]) -> ground.Meaning:
    return (lambda texts: [vec for _ in texts], "emb")


def test_meaning_fills_places_the_word_rules_leave_empty(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    # names "consensus" in a heading only: the title rule misses it
    near = _page(paths, "a.example.com", "/raft", "Raft leader election", 0.9,
                 headings=["How consensus is reached"])  # fmt: skip
    far = _page(paths, "b.example.com", "/css", "Consensus on CSS naming", 0.9)
    unnamed = _page(paths, "c.example.com", "/paxos", "Paxos made simple", 0.9)
    off_goal = _page(paths, "d.example.com", "/r2", "Raft consensus notes", 0.1)
    _vec(paths, near, [1.0, 0.1, 0.0])
    _vec(paths, far, [0.0, 1.0, 0.0])  # names the word, other meaning
    _vec(paths, unnamed, [1.0, 0.0, 0.0])  # close, but never names the concept
    _vec(paths, off_goal, [1.0, 0.0, 0.0])
    concept = "Consensus protocols"
    words = ground.pages_for(paths, concept)
    assert [p["url"] for p in words] == [far]  # words alone: the CSS page only
    got = ground.pages_for(paths, concept, meaning=_meaning([1.0, 0.0, 0.0]))
    assert [p["url"] for p in got] == [far, near]  # word page kept, meaning added
    assert got[1]["meaning"] >= ground.MEANING_MIN


def test_meaning_never_replaces_or_repeats_word_pages(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    word = _page(paths, "a.example.com", "/ch", "Consistent Hashing Explained", 0.9)
    same_site = _page(paths, "a.example.com", "/ring", "Hashing rings deep", 0.9)
    other = _page(paths, "b.example.com", "/r", "Hashing with virtual nodes", 0.9)
    for u in (word, same_site, other):
        _vec(paths, u, [1.0, 0.0, 0.0])
    got = ground.pages_for(paths, "Consistent hashing",
                           meaning=_meaning([1.0, 0.0, 0.0]))  # fmt: skip
    urls = [p["url"] for p in got]
    assert urls[0] == word and other in urls and same_site not in urls
    assert len(urls) == len(set(urls))


def test_meaning_failure_or_other_model_keeps_the_word_result(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    url = _page(paths, "a.example.com", "/raft", "Raft leader election", 0.9,
                headings=["Consensus"])  # fmt: skip
    _vec(paths, url, [1.0, 0.0, 0.0], model="old-model")

    def boom(_texts: list[str]) -> list[list[float]]:
        raise RuntimeError("model down")

    assert ground.pages_for(paths, "Consensus protocols", meaning=(boom, "emb")) == []
    other = _meaning([1.0, 0.0, 0.0])  # vectors of another model: never compared
    assert ground.pages_for(paths, "Consensus protocols", meaning=other) == []


def test_meaning_for_is_off_without_the_semantic_switch(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    assert ground.meaning_for(paths, cfgmod.StudyConfig()) is None


def test_short_parts_drop_the_leading_verb_and_never_repeat_parts_of() -> None:
    concept = "Writing a technical design doc and getting buy-in"
    assert ground.parts_of(concept) == ["Writing a technical design doc",
                                        "getting buy-in"]  # fmt: skip
    # "design" is a kb stop word, but a title writes "Design Docs"
    assert ground.short_parts(concept) == ["technical design doc", "design doc"]
    # a setting ("for LLM apps") is never looked up alone
    assert ground.short_parts("Deploying into customer VPCs for LLM apps") == [
        "customer VPCs"
    ]
    assert ground.short_parts("Customer discovery") == []


def test_word_parts_are_only_pieces_that_are_one_word() -> None:
    assert ground.word_parts("Webhooks, SSO and customer VPCs") == ["Webhooks", "SSO"]
    # "discovery" is part of a longer piece, so it names only part of it
    assert ground.word_parts("Customer discovery") == []


def test_one_word_part_found_only_when_rare(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for i in range(3):
        _page(paths, f"h{i}.example.com", "/w", f"Webhooks for customers {i}", 0.9)
    # in every indexed page: a common word names no idea of its own
    assert ground._pages_for(paths, "Webhooks", phrase=True, max_share=0.04) == []
    assert ground._pages_for(paths, "Webhooks", phrase=True)  # default: unchanged


def test_short_part_needs_another_word_of_the_whole_name(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    judge = _page(paths, "a.example.com", "/j", "Bias in model judges", 0.9)
    _page(paths, "b.example.com", "/r", "Bias in performance reviews", 0.9)
    got = ground._pages_for(paths, "bias", phrase=True, also=["model", "judge"])
    assert [r["url"] for r in got] == [judge]


def test_head_words_even_when_the_head_is_one_word() -> None:
    assert ground.head_words("Heaps: top-k, k-way merge") == ["heap"]
    assert ground.head_words("Webhooks, polling and integration") == []
    assert ground.plain_words("a technical design doc") == [
        "technical",
        "design",
        "doc",
    ]


def test_list_word_after_the_colon_needs_the_head_word(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for i in range(30):  # "top-k" stays rare among the indexed pages
        _page(paths, f"f{i}.example.com", "/f", f"Filler page about caching {i}", 0.9)
    heap = _page(paths, "a.example.com", "/h", "Top-k with heaps", 0.9)
    _page(paths, "b.example.com", "/r", "Top-k retrieval in RAG", 0.9)
    got = ground.pages_for(paths, "Heaps: top-k, k-way merge and two heaps", k=4)
    assert heap in [r["url"] for r in got]
    assert all("RAG" not in r["title"] for r in got)


def test_design_doc_phrase_finds_the_page(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    doc = _page(paths, "a.example.com", "/d", "Design Docs at Google", 0.9)
    got = ground.pages_for(paths, "Writing a technical design doc and getting buy-in")
    assert doc in [r["url"] for r in got]
