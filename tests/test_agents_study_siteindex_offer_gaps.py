# SPDX-License-Identifier: Apache-2.0
"""Website index §39.8: pack pull, short queue, off-track pages, shared
practice, your stories paired with public postmortems."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_offtrack as offtrack
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_pool as poolmod
from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study import siteindex_star_pair as pairmod
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_thin as thin


def _preset_goal(name: str, preset: str) -> gm.Goal:
    return gm.from_text(name, gm.PRESETS[preset]["text"], preset=preset)


# -- gap 1: seed-pack sites are pulled by their track's gap ------------------


def test_pack_site_is_pulled_by_its_tracks_gap(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    gaps = {"offer/high-scale": 0.8, "offer/dsa": 0.1}
    sites = [
        {"host": "bookmark.example"},
        {"host": "jepsen.io", "packs": ["high-scale"]},
    ]
    got = planner.order(paths, [dict(s) for s in sites], gaps)
    assert got[0]["host"] == "jepsen.io"
    assert got[0]["plan_value"] == 0.8  # its track's gap, not NEW_SITE x top
    assert got[1]["plan_value"] == planner.NEW_SITE * 0.8
    assert planner.pack_value({"packs": ["dsa", "high-scale"]}, gaps) == 0.9
    assert planner.pack_value({}, gaps) == 0.0


def test_read_pack_site_follows_its_own_yield(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "jepsen.io") as con:  # 6 pages read, none relevant
        for i in range(6):
            con.execute(
                "INSERT INTO pages(url, status) VALUES (?, 'ok')",
                (f"https://jepsen.io/{i}",),
            )
    got = planner.order(
        paths,
        [{"host": "jepsen.io", "packs": ["high-scale"]}],
        {"offer/high-scale": 0.8},
    )
    assert got[0]["plan_value"] < 0.8  # past YIELD_MIN_PAGES: no pull


def test_extra_sites_carry_packs_and_skips_are_reported(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    for p in ("system-design", "high-scale"):
        sources.add_pack(paths, p)
    rows = {r["host"]: r for r in sources.extra_sites(paths)}
    assert rows["highscalability.com"]["packs"] == ["system-design", "high-scale"]
    assert sources.skipped_pack_sites(paths) == []
    signin.choices_path(paths).parent.mkdir(parents=True, exist_ok=True)
    signin.choices_path(paths).write_text(json.dumps({"aws.amazon.com": "skip"}))
    skipped = sources.skipped_pack_sites(paths)
    assert [x["host"] for x in skipped] == ["aws.amazon.com"]
    assert skipped[0]["seeds"] == ["https://aws.amazon.com/builders-library/"]


# -- gap 4: a short queue, refilled from the inventory -----------------------


def _listed(con: Any, n: int, est: float = 0.6) -> None:
    for i in range(n):
        u = f"https://q.example/p{i}"
        con.execute(
            "INSERT INTO inventory(url, anchor, area, est, depth) VALUES (?,?,?,?,1)",
            (u, f"page {i}", "/p", est - i * 0.0001),
        )
        store.enqueue(con, u, 1, est - i * 0.0001, "sitemap")


def test_queue_keeps_its_best_rows_and_refills(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "q.example") as con:
        _listed(con, 50)
        store.enqueue(con, "https://q.example/", 0, 0.1, "home")
        assert frontier.trim(con, cap=10) == 40
        left = [r[0] for r in con.execute("SELECT url FROM queue ORDER BY prio DESC")]
        assert len(left) == 11 and "https://q.example/" in left  # home stays
        assert "https://q.example/p0" in left and "https://q.example/p49" not in left
        con.execute("DELETE FROM queue WHERE url LIKE '%/p%'")  # drained
        assert frontier.refill(con, [], cap=10) == 10
        assert con.execute("SELECT COUNT(*) FROM queue").fetchone()[0] == 11
        assert frontier.refill(con, [], cap=10) == 0  # full: nothing to add


def test_refill_puts_thin_topic_links_first(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "q.example") as con:
        _listed(con, 20)  # est 0.6: a thin link at 0.4 + BONUS beats them
        con.execute(
            "INSERT INTO inventory(url, anchor, area, est, depth) "
            "VALUES ('https://q.example/raft-consensus', 'Raft', '/', 0.4, 1)"
        )
        con.execute("DELETE FROM queue")
        thin = [{"goal": "g", "topic": "raft", "stems": ["raft"]}]
        frontier.refill(con, thin, cap=5)
        urls = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert "https://q.example/raft-consensus" in urls  # 0.4 + BONUS


def test_trim_never_drops_a_row_refill_cannot_bring_back(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "q.example") as con:
        _listed(con, 5)
        store.enqueue(con, "https://q.example/series-2", 2, 0.01, "link")  # unlisted
        frontier.trim(con, cap=1)
        urls = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert "https://q.example/series-2" in urls


# -- gap 2: pages for another role, salary pages, word meanings -------------


def test_off_track_pages_keep_a_share_unless_the_goal_asks() -> None:
    beh, career = _preset_goal("beh", "behavioral"), _preset_goal("c", "career")
    f, why = offtrack.penalty(beh, "Data Analyst Behavioral Interview Questions")
    assert f == offtrack.OFF and "data analyst" in why
    assert (
        offtrack.penalty(beh, "Behavioral Interview Tips for Software Engineers")[0]
        == 1.0
    )
    sal = "https://www.teamblind.com/company/X/salaries/solutions-architecture"
    assert offtrack.penalty(beh, "Solutions Architecture", sal) == (
        offtrack.OFF,
        "salary page",
    )
    assert offtrack.penalty(career, "Software Engineer Salary Negotiation")[0] == 1.0
    own = gm.from_text("da", "data analyst interview questions")
    assert (
        offtrack.penalty(own, "Data Analyst Behavioral Interview Questions")[0] == 1.0
    )


def test_page_score_drops_another_roles_page_below_relevant() -> None:
    g = _preset_goal("beh", "behavioral")
    row = {
        "url": "https://x.example/p/q",
        "title": "Behavioral interview questions: STAR method, conflict resolution",
        "headings": ["STAR method", "Conflict resolution", "Tell me about a time"],
        "text": "Use the STAR method. Conflict resolution with a teammate. " * 30,
        "kind": "interview",
    }
    on = score.page([g], row)["beh"]
    off = score.page([g], {**row, "title": "Data Analyst " + row["title"]})["beh"]
    assert on.content >= score.RELEVANT > off.content
    assert any("another role" in w for w in off.why)


def test_partition_numbers_is_not_database_partitioning() -> None:
    g = _preset_goal("sd", "system-design")
    t = next(t for t in g.topics if t["label"].startswith("partition"))
    bag = set(gm.terms.words("Partition Numbers Programming Praxis"))
    assert not score.senses.fits(t, bag)
    assert score.senses.fits(t, set(gm.terms.words("Kafka partition numbers")))


def test_rules_version_changes_the_goal_version() -> None:
    g = [_preset_goal("sd", "system-design")]
    before = gm.version(g)
    old, gm.RULES = gm.RULES, gm.RULES + 1
    try:
        assert gm.version(g) != before  # every index is scored again
    finally:
        gm.RULES = old


# -- gap 3: practice shared by a track's problems and katas ------------------


def test_lld_practice_pool_counts_problems_and_passed_katas(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from workgraph.agents.career import kata

    paths = HubPaths(home=tmp_path)
    g = _preset_goal("offer/lld", "lld")
    assert presets.meta("lld")["katas"] and poolmod.takes_katas(g)
    mc = next(t for t in g.topics if t["label"].startswith("machin"))
    cells = {
        (g.name, mc["label"]): {"practice_urls": {"https://a/lru", "https://a/pl"}}
    }
    monkeypatch.setattr(
        kata,
        "history",
        lambda p, name=None: [
            {"kata": "parking-lot", "tests_ok": True},
            {"kata": "rate-limiter", "tests_ok": False},
        ],
    )
    got = poolmod.shared(paths, g, cells)
    assert got["n"] == 3 and got["from"] == "2 problem pages + 1 kata"
    assert got["next"] and got["next"] != "parking-lot"
    other = _preset_goal("offer/dsa", "dsa")
    assert poolmod.shared(paths, other, {})["n"] == 0


# -- gap 5: your stories paired with public postmortems ----------------------


def test_stories_pair_with_postmortems_of_the_same_kind() -> None:
    mine = [
        {"id": "s1", "title": "Hot key melted the cache",
         "root_cause": "A hot key on one shard; a cache stampede followed."},
        {"id": "s2", "title": "Silent miscount",
         "impact": "Reach was under-estimated."},
    ]  # fmt: skip
    public = [
        {"title": "Thundering herd at X", "url": "u1", "complete": True,
         "outline": {"cause": ["thundering herd after a cold cache"]}},
        {"title": "Hot partition and herd", "url": "u2", "complete": False,
         "outline": {"cause": ["hot partition", "cache stampede"]}},
        {"title": "DNS outage", "url": "u3", "complete": True,
         "outline": {"cause": ["dns"]}},
    ]  # fmt: skip
    got = {r["id"]: r for r in pairmod.pair(mine, public)}
    assert [h["url"] for h in got["s1"]["pairs"]] == ["u2", "u1"]  # most shared
    assert got["s1"]["pairs"][0]["shared"] == ["cache stampede", "hot key or partition"]
    assert got["s2"]["pairs"] == [] and "silent wrong result" in got["s2"]["patterns"]
    text = "\n".join(pairmod.lines(list(got.values()), pack_on=True))
    assert "still being read" in text and "pairs with: Hot partition" in text


def _inventory(paths: HubPaths, host: str, links: dict[str, str]) -> None:
    with store.connect(paths, host) as con:
        for url, anchor in links.items():
            con.execute(
                "INSERT INTO inventory(url, anchor) VALUES (?, ?)", (url, anchor)
            )


def test_site_listing_empty_topic_links_is_pulled_first(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    g = gm.from_text("offer/high-scale", "thundering herd, load shedding, raft")
    grid = {
        "goals": [
            {
                "goal": g.name,
                "topics": [
                    {"topic": "thunder herd", "roles": {}},
                    {"topic": "load shedd", "roles": {"learn": 0}},
                    {"topic": "raft", "roles": {"learn": 2}},  # has pages
                ],
            }
        ]
    }
    empty = thin.empty(grid, [g])
    assert sorted(t["label"] for t in empty) == ["load shedd", "thunder herd"]
    assert all(t["goal_name"] == g.name for t in empty)
    _inventory(paths, "plain.example", {"https://plain.example/raft": "Raft"})
    _inventory(
        paths,
        "fills.example",
        {
            "https://fills.example/topics/thundering-herd/": "",
            "https://fills.example/p/load-shedding": "Load shedding at the edge",
        },
    )
    with store.connect(paths, "read.example") as con:  # already read: no pull
        con.execute(
            "INSERT INTO pages(url, status) VALUES ('https://read.example/herd', 'ok')"
        )
    _inventory(paths, "read.example", {"https://read.example/herd": "Thundering herd"})
    gaps = {g.name: 0.6}
    sites = [{"host": h} for h in ("plain.example", "read.example", "fills.example")]
    got = planner.order(paths, sites, gaps, empty)
    assert got[0]["host"] == "fills.example"
    assert got[0]["fills"] == ["load shedd", "thunder herd"]
    assert got[0]["plan_value"] == round(0.6 + planner.TOPIC_STEP, 4)
    assert "fills" not in got[1] and "fills" not in got[2]
    # without empty topics the order is what it was
    again = planner.order(paths, [{"host": h} for h in ("plain.example",)], gaps)
    assert "fills" not in again[0]


def test_empty_topic_link_matches_page_name_not_folder() -> None:
    g = gm.from_text("g", "thundering herd")
    t = [{**g.topics[0], "goal_name": "g"}]
    assert thin.named(t, "", "https://x.example/thundering-herd")
    assert not thin.named(t, "", "https://x.example/thundering-herd/join-community")


def test_closed_compounds_read_as_their_open_words() -> None:
    from workgraph.agents.study import siteindex_terms as terms

    assert terms.words("Hybrid fanout") == ["hybrid", "fan", "out"]
    assert terms.words("ratelimiter, hotkeys") == ["rate", "limiter", "hot", "keys"]
    assert terms.words("fan-out") == ["fan", "out"]  # open form unchanged


def test_empty_topic_takes_a_link_naming_most_of_it() -> None:
    g = gm.from_text("g", "fan-out on write")
    strict, loose = [g.topics[0]], [{**g.topics[0], "empty": True}]
    url = "https://algomaster.io/learn/system-design-interviews/fanout"
    assert thin.named(loose, "Fanning Out Updates", url)
    assert not thin.named(strict, "Fanning Out Updates", url)  # has pages: all words
    assert not thin.named(loose, "", "https://x.example/blog/write-ahead-log")
    grid = {"goals": [{"goal": "g", "topics": [
        {"topic": g.topics[0]["label"], "roles": {}, "complete": False}]}]}  # fmt: skip
    assert thin.from_grid(grid, [g])[0]["empty"] is True
    assert thin.empty(grid, [g])[0]["empty"] is True


# -- goal v4 wording: inference engines and AI evals are goal pages ----------


def _lesson(title: str, heads: list[str], body: str) -> dict[str, Any]:
    text = (body + " ") * 40  # a full lesson, not a thin page
    return {
        "url": "https://learn.example/chapters/" + title.lower().replace(" ", "-"),
        "title": title,
        "headings": json.dumps(heads),
        "text": text,
        "kind": "lesson",
        "tier": "",
        "outline": "",
        "links": [],
    }


def test_v4_inference_and_eval_pages_are_goal_pages() -> None:
    """Before: "Inference engines" and "AI evals: Start here" scored 0.21 and
    0.26 (dormant, kept out of search and cards) because the tracks did not
    name them; goal v4 areas 3 and 8 do."""
    inf = _preset_goal("offer/inference", "inference")
    ai = _preset_goal("offer/ai-engineer", "ai-engineer")
    engines = _lesson(
        "Inference engines",
        ["Inference engines", "GPU memory"],
        "An inference engine runs the model on GPU memory and schedules requests.",
    )
    evals = _lesson(
        "AI evals: Start here",
        ["AI evals", "LLM as a judge"],
        "Write an eval set, then use an LLM as a judge and read the traces.",
    )
    assert score.page([inf], engines)[inf.name].content >= score.RELEVANT
    assert score.page([ai], evals)[ai.name].content >= score.RELEVANT
    # a frontend page stays off the inference track
    css = _lesson("CSS grid layout", ["Grid"], "Lay out a page with CSS grid columns.")
    assert score.page([inf], css)[inf.name].content < score.RELEVANT
