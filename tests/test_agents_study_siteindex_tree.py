# SPDX-License-Identifier: Apache-2.0
"""Goal tree of the website index (ADR-0077 §39.4): presets, tracks, JD,
quality and age, coverage grid, planner, semantic scores, sources, cross-site
copies, learning route, gold check, weekly report, feeds, run, CLI."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex_goal import (
    DAY,
    GOAL_TEXT,
    LESSONS,
    B,
    FakeWeb,
    H,
    _cli,
    _crawl,
    _page,
    _paths,
    _words,
    site_pages,
)
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_goaltree as tree
from workgraph.agents.study import siteindex_grid as gridmod
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_quality as qual
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_semantic as semantic
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_extract import extract

OFFER = (
    "Secure offer from Product companies by upskilling in Software Engineering, "
    "AI Engineering, Interview Preperation, SDE, FDE, Computer Science, "
    "Engineering Blogs, Engineering in AI Era."
)


def long_pages() -> dict[str, Any]:
    """The goal tests' site with lessons as long as real ones (not thin)."""
    p = site_pages()
    for slug, title in LESSONS:
        p[f"{B}/courses/sd/{slug}"] = _page(
            title,
            f"<h1>{title}</h1><h2>{title} in practice</h2><h2>Trade-offs</h2>"
            + _words(title.lower(), 400),
        )
    return p


def _sd_tree(paths: HubPaths, **kw: Any) -> list[gm.Goal]:
    track = {"preset": "", "text": GOAL_TEXT, "weight": 1.0, **kw}
    return tree.save(paths, "prep", "system design", [track])


# -- presets and tree ------------------------------------------------------


def test_new_presets_aliases_and_meta() -> None:
    for name in ("cs-fundamentals", "behavioral", "fde", "ai-era", "eng-blogs"):
        assert name in gm.PRESETS and presets.meta(name)["targets"]
    assert gm.presets_in("I want FDE and computer science") == [
        "cs-fundamentals",
        "fde",
    ] or set(gm.presets_in("I want FDE and computer science")) == {
        "cs-fundamentals",
        "fde",
    }
    assert presets.meta("ai-engineer")["half_life"] > 0
    assert presets.meta("dsa")["half_life"] == 0
    g = gm.from_text("x", "", preset="dsa")
    assert g.targets["practice"] == 3 and g.plan == ""


def test_tracks_from_the_offer_goal_cover_every_area() -> None:
    names = {t["preset"] for t in tree.tracks_from_text(OFFER)}
    assert {
        "dsa",
        "system-design",
        "lld",
        "behavioral",
        "backend",
        "ai-engineer",
        "fde",
        "cs-fundamentals",
        "eng-blogs",
        "ai-era",
    } <= names


def test_tree_saved_as_one_row_read_as_one_goal_per_track(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    gm.save(paths, gm.from_text("plain", "kubernetes"))
    goals = tree.save(
        paths,
        "offer",
        OFFER,
        [tree.parse_track("dsa:1"), tree.parse_track("fde:0.5")],
    )
    assert [g.name for g in goals] == ["offer/dsa", "offer/fde"]
    act = {g.name: g for g in gm.active(paths)}
    assert set(act) == {"plain", "offer/dsa", "offer/fde"}  # plain goal unchanged
    assert act["offer/fde"].weight == 0.5 and act["offer/fde"].plan == "offer"
    assert act["offer/fde"].half_life == 720
    rows = json.loads(gm.goals_path(paths).read_text())["goals"]
    assert len(rows) == 2 and rows[1]["tracks"][0]["preset"] == "dsa"
    with pytest.raises(ValueError):
        tree.parse_track("nope:1")
    with pytest.raises(ValueError):
        tree.save(paths, "e", "", [])


def test_job_description_weights_tracks_by_signal_words() -> None:
    jd = (
        "We need a forward deployed engineer: customer facing work with each "
        "client, solutions architect mindset, deployment of LLM agents and RAG. "
        "Strong data structures and algorithms. Python, SQL, APIs. "
        "LLM evaluation, embeddings, generative AI in production."
    )
    t = {x["preset"]: x for x in tree.from_jd(jd)}
    assert "fde" in t and "ai-engineer" in t
    assert max(x["weight"] for x in t.values()) == 1.0
    assert tree.from_jd("nothing relevant here") == []


# -- quality, age, paper kind ------------------------------------------------


def test_quality_signals_thin_pages_dates_and_citations() -> None:
    raw = (
        "<html><head><title>Raft</title>"
        "<meta property='article:published_time' content='2021-03-04T00:00'>"
        "</head><body><h1>Raft</h1><h2>Election</h2><h2>Log</h2><pre>x</pre>"
        "<img src='a.png'><a href='https://other.dev/post'>Paxos made simple</a>"
        "<a href='https://twitter.com/x'>tweet</a>"
        "<a href='https://me.substack.com/p/1'>my post</a>"
        "<a href='https://substack.com/'>substack</a>"
        "<a href='https://blog.example.org/x'>own sub</a>"
        f"<p>{'word ' * 1600}</p></body></html>"
    )
    ex = extract("https://example.org/raft", raw)
    assert ex.signals["published"] == "2021-03-04" and ex.signals["code"] == 1
    hosts = {u.split("/")[2] for u, _ in ex.cites}
    assert hosts == {"other.dev", "me.substack.com"}
    q = qual.quality(ex.signals, "post")
    assert q >= 0.9
    assert qual.quality({"words": 100}, "post") < 0.2
    assert qual.quality({"words": 60}, "problem") == 0.7
    assert qual.freshness("2024-11-30", 365, dt.date(2026, 11, 30)) < 0.3
    assert qual.freshness("", 365) == 1.0 and qual.freshness("2001-01-01", 0) == 1
    assert ex.as_page()["quality"] == q
    assert extract("https://arxiv.org/abs/2005.11401", raw).kind == "paper"


def test_thin_and_old_pages_score_lower_for_ageing_goals() -> None:
    g = gm.from_text("ai", "retrieval augmented generation, embeddings")
    g.half_life = 365
    row = {
        "url": "https://x.dev/rag",
        "title": "Retrieval augmented generation with embeddings",
        "headings": ["Retrieval augmented generation", "Embeddings"],
        "text": "retrieval augmented generation embeddings " * 50,
        "kind": "post",
        "today": dt.date(2026, 11, 30),
    }
    base = score.page([g], row)["ai"].content
    thin = score.page([g], {**row, "quality": 0.05})["ai"]
    # only news and version-bound pages age, a lasting idea does not (2026-12-28)
    idea = score.page([g], {**row, "published": "2021-01-01"})["ai"].content
    assert idea == base
    news = {**row, "title": f"Announcing {row['title']}"}
    old = score.page([g], {**news, "published": "2021-01-01"})["ai"]
    good = score.page([g], {**row, "quality": 0.9})["ai"].content
    assert thin.content < base and "thin page" in thin.why
    assert old.content < base and any("value left" in w for w in old.why)
    assert good > base
    g.half_life = 0  # ageless goal: the date does not matter
    assert score.page([g], {**row, "published": "2001-01-01"})["ai"].content == base


# -- grid, planner, route ----------------------------------------------------


def test_grid_counts_roles_against_targets_and_saves_snapshots(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    goals = _sd_tree(paths, targets={"learn": 1, "practice": 1})
    _crawl(paths, FakeWeb(long_pages()), goals)
    grid = gridmod.build(paths, goals)
    g = grid["goals"][0]
    topics = {t["topic"]: t for t in g["topics"]}
    assert topics["cach"]["roles"].get("learn", 0) >= 1
    assert topics["cach"]["missing"] == {"practice": 1}
    assert 0 < g["completeness"] < 1 and g["gap"] == round(1 - g["completeness"], 3)
    assert gridmod.gaps(grid) == {"prep/system-design-cach": g["gap"]} or set(
        gridmod.gaps(grid)
    ) == {g["goal"]}
    gridmod.save(paths, grid, DAY)
    gridmod.save(paths, grid, DAY)
    assert len(gridmod.history(paths)) == 1


def test_planner_orders_sites_by_gap_and_boosts_goals(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    goals = _sd_tree(paths)
    _crawl(paths, FakeWeb(site_pages()), goals, max_pages=3)
    sites = [{"host": "new.example"}, {"host": H}]
    assert planner.order(paths, list(sites), {}) == sites
    got = planner.order(paths, list(sites), {goals[0].name: 1.0})
    assert all("plan_value" in s for s in got)
    assert planner.boosts({"a": 0.0, "b": 1.0}) == {"a": 0.6, "b": 1.4}
    fr = frontier.Frontier(goals, lambda u: True, boost={goals[0].name: 1.4})
    with store.connect(paths, H) as con:
        s = score.Score(content=0.8, goal=goals[0].name)
        plain = frontier.Frontier(goals, lambda u: True)
        assert fr.prio(con, s, f"{B}/x", 1) > plain.prio(con, s, f"{B}/x", 1)


def test_route_steps_skip_done_pages(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_practice as practice
    from workgraph.agents.study import siteindex_route as route

    paths = _paths(tmp_path)
    goals = _sd_tree(paths)
    _crawl(paths, FakeWeb(long_pages()), goals)
    steps = route.next_steps(paths, goals, 5)
    assert steps and all(s["url"].startswith(B) for s in steps)
    assert len({s["url"] for s in steps}) == len(steps)
    practice.mark_done(paths, steps[0]["url"], DAY)
    assert steps[0]["url"] not in {s["url"] for s in route.next_steps(paths, goals, 5)}


# -- semantic ----------------------------------------------------------------


def _fake_embed(texts: list[str]) -> list[list[float]]:
    """Two meanings: 'consensus-like' text and anything else."""
    out = []
    for t in texts:
        low = t.lower()
        hit = any(w in low for w in ("consensu", "raft", "leader election"))
        out.append([1.0, 0.0] if hit else [0.0, 1.0])
    return out


def test_semantic_lifts_pages_words_miss_and_keeps_marks(tmp_path: Path) -> None:
    g = gm.from_text("sd", "consensus")
    sem = semantic.Semantic("fake", cal=(0.2, 0.9))
    assert sem.ensure_topics([g], _fake_embed) == 1
    assert sem.ensure_topics([g], _fake_embed) == 0  # kept
    s = {"sd": score.Score(content=0.2, goal="sd")}
    sem.adjust([g], s, [1.0, 0.0])
    assert s["sd"].content == pytest.approx(0.5) and "meaning" in s["sd"].why[-1]
    s = {"sd": score.Score(content=0.9, goal="sd")}
    sem.adjust([g], s, [0.0, 1.0])
    assert s["sd"].content == pytest.approx(0.75)  # at most MAX_DOWN lower
    s = {"sd": score.Score(content=1.0, why=["marked useful"], goal="sd")}
    sem.adjust([g], s, [0.0, 1.0])
    assert s["sd"].content == 1.0
    paths = HubPaths(home=tmp_path)
    sem.save(paths)
    last = semantic.Semantic.last(paths)
    assert last is not None and last.model == "fake" and "consensu" in last.topics


def test_semantic_embeds_pages_and_rescore_uses_stored_vectors(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    g = gm.from_text("sd", "consensus")
    goals = [g]
    _crawl(paths, FakeWeb(site_pages()), goals)
    sem = semantic.Semantic("fake", cal=(0.2, 0.9))
    sem.ensure_topics(goals, _fake_embed)
    with store.connect(paths, H) as con:
        urls = semantic.embed_pages(con, sem, _fake_embed)
        assert f"{B}/blog/raft" in urls
        assert semantic.embed_pages(con, sem, _fake_embed) == []  # unchanged
        semantic.rescore_pages(con, goals, sem, urls)
        raft = con.execute(
            "SELECT content, why FROM page_goal WHERE url=?", (f"{B}/blog/raft",)
        ).fetchone()
        assert "meaning" in raft[1]
        frontier.rescore(con, goals, sem)  # offline: no model needed
        again = con.execute(
            "SELECT content FROM page_goal WHERE url=?", (f"{B}/blog/raft",)
        ).fetchone()
        assert again[0] == pytest.approx(raft[0])
    sem.calibrate(goals, [[1.0, 0.0]] * 20 + [[0.0, 1.0]] * 20)
    assert sem.cal[1] > sem.cal[0]


def test_embedder_refused_outside_model_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import hours

    monkeypatch.setattr(hours, "allowed", lambda paths, now=None: False)
    embed, model, why = semantic.embedder(HubPaths(home=tmp_path))
    assert embed is None and model == "" and "model hours" in why


# -- sources -----------------------------------------------------------------


def _cited_site(tmp_path: Path) -> HubPaths:
    paths = _paths(tmp_path)
    for host in ("a.example", "b.example"):
        with store.connect(paths, host) as con:
            for i in range(2):
                con.execute(
                    "INSERT INTO cites(src, url, host, anchor) VALUES (?, ?, ?, ?)",
                    (
                        f"https://{host}/p{i}",
                        f"https://new.dev/consistent-hashing-{i}",
                        "new.dev",
                        "Consistent hashing explained",
                    ),
                )
    return paths


def test_discover_suggests_cited_sites_until_you_decide(tmp_path: Path) -> None:
    paths = _cited_site(tmp_path)
    goals = [gm.from_text("sd", GOAL_TEXT)]
    found = sources.discover(paths, goals, DAY)
    assert [f["host"] for f in found] == ["new.dev"] and found[0]["sites"] == 2
    assert sources.extra_sites(paths) == []  # suggested only: never crawled
    assert sources.decide(paths, "new.dev", "approved")
    rows = sources.extra_sites(paths)
    assert rows[0]["host"] == "new.dev" and rows[0]["source"] == "discovered"
    assert sources.discover(paths, goals, DAY) == []  # decided: not again
    assert not sources.decide(paths, "unknown.dev", "rejected")


def test_seed_packs_join_candidates_and_merge_seeds(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl

    paths = _paths(tmp_path)
    sources.add_pack(paths, "cs-fundamentals")
    hosts = {s["host"]: s for s in crawl.candidates(paths, alive=False)}
    assert "jvns.ca" in hosts and hosts["jvns.ca"]["source"] == "pack:cs-fundamentals"
    ostep = hosts["pages.cs.wisc.edu"]
    assert not ostep["whole"] and ostep["seeds"][0].endswith("/OSTEP/")
    assert H in hosts  # bookmarks stay
    assert sources.add_pack(paths, "cs-fundamentals", remove=True) == []
    with pytest.raises(ValueError):
        sources.add_pack(paths, "nope")


# -- cross-site copies, gold, weekly, feeds -----------------------------------


def test_same_article_on_two_sites_is_counted_once(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_dedup as dedup
    from workgraph.agents.study import siteindex_xdup as xdup

    paths = HubPaths(home=tmp_path)
    text = "consistent hashing ring nodes " * 120
    h = dedup.simhash(text)
    for host, bm in (("me.dev", 1), ("medium-copy.dev", 0)):
        with store.connect(paths, host) as con:
            store.save_page(
                con,
                {
                    "url": f"https://{host}/ch",
                    "status": "ok",
                    "text": text,
                    "bookmarked": bm,
                },
            )
            store.update_page(con, f"https://{host}/ch", hash=h)
    assert xdup.mark(paths) == {"pairs": 1, "marked": 1}
    with store.connect(paths, "medium-copy.dev") as con:
        assert store.page(con, "https://medium-copy.dev/ch")["xcanon"] == (
            "https://me.dev/ch"
        )
    with store.connect(paths, "me.dev") as con:
        assert store.page(con, "https://me.dev/ch")["xcanon"] == ""


def test_gold_check_scores_marked_pages_blind_and_flags_regressions(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_gold as gold

    paths = _paths(tmp_path)
    gm.save(paths, gm.from_text("sd", GOAL_TEXT))
    _crawl(paths, FakeWeb(long_pages()), gm.active(paths))
    gm.mark(paths, f"{B}/courses/sd/caching", "useful", "sd")
    gm.mark(paths, f"{B}/recipes/pasta-1", "not-useful", "sd")
    gm.mark(paths, f"{B}/courses/sd/sharding", "not-useful", "sd")  # wrong label
    res = gold.evaluate(paths, gm.active(paths))
    assert res["tp"] == 1 and res["fp"] == 1 and res["labels"] >= 2
    assert res["precision"] == 0.5
    assert gold.regressed({**res, "labels": 9, "precision": 0.4}, {"precision": 0.9})
    assert gold.regressed({**res, "labels": 1}, {"precision": 0.9}) == []
    gold.record(paths, res, DAY)
    assert gold.history(paths)[-1]["day"] == DAY.isoformat()


def test_weekly_report_lists_coverage_strong_pages_and_sources(
    tmp_path: Path,
) -> None:
    from workgraph.agents.study import siteindex_weekly as weekly

    paths = _cited_site(tmp_path)
    goals = _sd_tree(paths)
    _crawl(paths, FakeWeb(site_pages()), goals)
    sources.discover(paths, goals, DAY)
    assert weekly.due(paths, DAY)
    text = weekly.build(paths, goals, DAY, {"labels": 0})
    assert "## Coverage" in text and goals[0].name in text
    assert "new.dev" in text and "Strong pages" in text
    weekly.write(paths, text)
    assert not weekly.due(paths, dt.date.today())


def test_feed_is_polled_again_after_a_week(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_crawl_goal as cg

    paths = _paths(tmp_path)
    goals = [gm.from_text("sd", GOAL_TEXT)]
    web = FakeWeb(site_pages())
    _crawl(paths, web, goals)
    fr = frontier.Frontier(goals, lambda u: u.startswith(B))
    with store.connect(paths, H) as con:
        store.set_meta(con, "feed_day", DAY.isoformat())
        before = web.calls.count(f"{B}/feed.xml")
        cg.poll_feed(con, fr, web, DAY + dt.timedelta(days=3), lambda m: None)
        assert web.calls.count(f"{B}/feed.xml") == before
        cg.poll_feed(con, fr, web, DAY + dt.timedelta(days=8), lambda m: None)
        assert web.calls.count(f"{B}/feed.xml") == before + 1


# -- run and CLI -------------------------------------------------------------


def test_run_plans_by_gaps_and_does_daily_upkeep(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_run

    paths = _paths(tmp_path)
    _sd_tree(paths)
    logs: list[str] = []
    out = siteindex_run.run(
        paths,
        get=FakeWeb(site_pages()),
        is_signed=lambda h, host: False,
        today=DAY,
        pause=0,
        signin_first=False,
        pages=300,
        log=logs.append,
    )
    assert "goal" in out["sites"][H]
    assert "xdup" in out["goal"] and "weekly" in out["goal"]
    assert any(line.startswith("site plan: biggest gaps") for line in logs)
    assert (store.root(paths) / "weekly.md").is_file()


def test_run_with_semantic_on_scores_by_meaning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import siteindex_run

    paths = _paths(tmp_path)
    tree.save(paths, "p", "", [{"text": "consensus", "weight": 1}])
    cfg = cfgmod.load(paths)
    cfg.site_goal_semantic = True
    cfgmod.save(paths, cfg)
    monkeypatch.setattr(
        semantic, "embedder", lambda paths, configured="": (_fake_embed, "fake", "")
    )
    logs: list[str] = []
    siteindex_run.run(
        paths,
        get=FakeWeb(site_pages()),
        is_signed=lambda h, host: False,
        today=DAY,
        pause=0,
        signin_first=False,
        pages=300,
        log=logs.append,
    )
    assert any("pages scored by meaning" in line for line in logs)
    assert semantic.Semantic.last(paths) is not None


def test_cli_tree_grid_route_sources_eval_weekly_dedup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _paths(tmp_path)
    out = _cli(["site", "goal", OFFER, "--tree", "--name", "offer"], paths, capsys)
    assert "goal tree offer:" in out and "offer/fde" in out
    out = _cli(
        ["site", "goal", "--name", "sd", "--track", "system-design:1.0"], paths, capsys
    )
    assert "goal tree sd: 1 tracks" in out
    _crawl(paths, FakeWeb(long_pages()), gm.active(paths))
    out = _cli(["site", "grid", "--goal", "sd/"], paths, capsys)
    assert "## sd/system-design" in out and "topics complete" in out
    out = _cli(["site", "route", "--goal", "sd/", "-n", "3"], paths, capsys)
    assert f"{B}/" in out and "mark one done" in out
    out = _cli(["site", "sources", "--pack", "dsa"], paths, capsys)
    assert "packs in use: dsa" in out
    out = _cli(["site", "eval"], paths, capsys)
    assert "no marked pages" in out
    out = _cli(["site", "weekly"], paths, capsys)
    assert "## Coverage" in out and "written:" in out
    assert "copies of an article" in _cli(["site", "dedup"], paths, capsys)
    out = _cli(["site", "goal", "--semantic", "on"], paths, capsys)
    assert "semantic scoring: on" in out
    jd = tmp_path / "jd.txt"
    jd.write_text(
        "forward deployed engineer, customer facing, client deployment, "
        "solutions architect; LLM, RAG, embeddings, generative AI"
    )
    out = _cli(["site", "goal", "--name", "jd", "--from-jd", str(jd)], paths, capsys)
    assert "goal tree jd:" in out and "jd/fde" in out


def test_extract_page_quality_reaches_the_store(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    goals = [gm.from_text("sd", GOAL_TEXT)]
    _crawl(paths, FakeWeb(site_pages()), goals)
    with store.connect(paths, H) as con:
        p = store.page(con, f"{B}/courses/sd/caching")
        assert p["quality"] >= 0
    raw = _page("Caching", _words("caching"))
    assert extract(f"{B}/x", raw.decode()).signals["words"] > 0


def test_chosen_sections_and_packs_read_every_page_in_scope(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    goals = [gm.from_text("sd", GOAL_TEXT)]
    picky = frontier.Frontier(goals, lambda u: True)
    takes = frontier.Frontier(goals, lambda u: True, take_all=True)
    with store.connect(paths, H) as con:
        assert not picky.offer(con, f"{B}/guide/html/split/", "HTML", "link", 1)
        assert takes.offer(con, f"{B}/guide/html/split-wide/", "HTML", "link", 1)
        assert not takes.offer(con, f"{B}/account/", "Your account", "link", 1)


# A goal that names more areas than MAX_TRACKS (a real one, pasted as is)
WIDE = (
    "Secure an offer from top product companies by upskilling in: Software "
    "Engineering & AI Engineering; Interview Preparation (Senior SDE, Senior "
    "FDE roles); Computer Science Fundamentals; AI Engineering, Software "
    "Engineering Blogs; Engineering in the AI Era; System Design Case Studies "
    "(LLD & HLD) for very high scale in billions, very low latency and "
    "distributed systems; OOP, Design Patterns, and SOLID Principles; "
    "Discuss Prod Incidents in STAR format"
)


def test_star_format_and_prod_incidents_mean_behavioural() -> None:
    assert "behavioral" in gm.presets_in("tell prod incidents in STAR format")
    names = tree.named_in("discuss production incidents")
    assert names[:2] == ["behavioral", "eng-blogs"]


def test_over_the_cap_the_lowest_weight_track_is_left_out(monkeypatch) -> None:
    monkeypatch.setattr(tree, "MAX_TRACKS", 12)  # WIDE names 13 areas
    assert len(tree.named_in(WIDE)) > tree.MAX_TRACKS
    names = [t["preset"] for t in tree.tracks_from_text(WIDE)]
    assert len(names) == tree.MAX_TRACKS
    assert {"behavioral", "dsa", "lld", "high-scale", "fde", "ai-era"} <= set(names)
    # career: lowest weight (0.6, tied with ai-era, named later), implied by "offer"
    assert tree.left_out(WIDE) == ["career"]
    # the text's order is kept for the tracks that stay
    assert names == [n for n in tree.named_in(WIDE) if n in set(names)]


def test_under_the_cap_nothing_is_left_out() -> None:
    assert tree.left_out(OFFER) == []
    assert tree.left_out("") == [] and tree.tracks_from_text("") == []


# The same goal grown with agentic AI and inference engineering (2026-12-09)
WIDER = (
    "Secure offers from remote top product companies and AI companies by "
    "upskilling in:\n* Software Engineering, AI Engineering, Forward Deployed "
    "Engineer, Distributed Systems, Agentic AI, Inference Engineering\n"
    "* Interview Preparation (Principle SDE, Senior SDE, Senior FDE, Senior "
    "Agentic AI, Senior Inference Engineer roles)\n* Computer Science "
    "Fundamentals\n* Engineering in the AI Era\n* System Design Case Studies "
    "(LLD & HLD) for very high scale in billions, very low latency\n"
    "* OOP, Design Patterns, and SOLID Principles\n"
    "* Discuss Prod Incidents in STAR format"
)


def test_inference_and_agentic_ai_are_tracks_of_their_own() -> None:
    assert gm.presets_in("Senior Inference Engineer") == ["inference"]
    assert "inference" in gm.presets_in("LLM inference and model serving")
    assert "agentic-ai" in gm.presets_in("Senior Agentic AI roles")
    assert "agentic-ai" in gm.presets_in("building AI agents")
    for name in ("inference", "agentic-ai"):
        g = gm.from_text(name, "", preset=name)
        assert len(g.topics) >= 10 and g.targets == {"learn": 1, "read": 2}


def test_inference_and_agentic_ai_tracks_have_seed_packs(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study.siteindex_seedpacks import PACKS

    # before, these tracks had no pack: only your bookmarks could fill them
    assert sources.pack_of("offer/inference") == "inference"
    assert sources.pack_of("offer/agentic-ai") == "agentic-ai"
    inference = " ".join(u for u, _ in PACKS["inference"])
    assert "vllm.ai" in inference and "scaling-book" in inference
    assert "building-effective-agents" in " ".join(u for u, _ in PACKS["agentic-ai"])
    grid = {"goals": [{"goal": "offer/inference", "completeness": 0.3}]}
    paths = _paths(tmp_path)
    assert [p["pack"] for p in sources.gap_packs(paths, grid)] == ["inference"]
    sources.add_pack(paths, "inference")
    sources.add_pack(paths, "agentic-ai")
    hosts = {s["host"]: s for s in crawl.candidates(paths, alive=False)}
    assert hosts["kipp.ly"]["whole"] and hosts["kipp.ly"]["packs"] == ["inference"]
    book = hosts["jax-ml.github.io"]
    assert not book["whole"] and book["seeds"] == [
        "https://jax-ml.github.io/scaling-book/"
    ]
    assert hosts["philschmid.de"]["packs"] == ["agentic-ai"]
    # a host in both packs is one row with both packs' seeds
    hf = hosts["huggingface.co"]
    assert hf["packs"] == ["inference", "agentic-ai"] and len(hf["seeds"]) == 2
    assert H in hosts  # bookmarks stay


def test_wide_offer_goal_keeps_every_area_under_the_cap() -> None:
    names = [t["preset"] for t in tree.tracks_from_text(WIDER)]
    assert {"inference", "agentic-ai", "behavioral", "career", "lld"} <= set(names)
    assert tree.left_out(WIDER) == [] and len(names) <= tree.MAX_TRACKS


def test_oop_and_solid_mean_lld() -> None:
    assert gm.presets_in("OOP") == ["lld"]
    assert gm.presets_in("SOLID principles") == ["lld"]


def test_goal_pieces_that_name_no_track_are_reported() -> None:
    assert tree.unmatched(WIDER) == []
    assert tree.unmatched("system design, Haskell, quantum computing") == [
        "Haskell",
        "quantum computing",
    ]


def test_languages_and_tools_of_the_goal_get_tracks() -> None:
    goal = (
        "Languages: Python, Java, Go, Rust, SQL; Tools: Kafka, Redis, "
        "Kubernetes, Mongo, MySQL, Docker, LangChain, MCPs, AI Knowledge Base"
    )
    names = tree.named_in(goal)
    assert "languages" in names and "devops" in names
    # every piece but bare "Go" (a common word; "Golang" names it) has a track
    assert tree.unmatched(goal) == ["Go"]
    lang = " ".join(
        t["label"] for t in gm.from_text("a", "", preset="languages").topics
    )
    assert all(w in lang for w in ("python", "jvm", "golang", "rust", "sql"))
    assert "hello" not in lang  # senior depth, not syntax basics
    backend = [t["label"] for t in gm.from_text("b", "", preset="backend").topics]
    ai = [t["label"] for t in gm.from_text("c", "", preset="ai-engineer").topics]
    assert any("mongodb" in x for x in backend) and any("mysql" in x for x in backend)
    assert any("langchain" in x for x in ai) and any("knowledg" in x for x in ai)
    # filler pieces ("My goal", "Senior ... roles") are not areas
    assert tree.unmatched("My goal: senior roles") == []
    assert tree.unmatched("") == []


def test_agentic_react_never_matches_the_react_framework() -> None:
    g = gm.from_text("a", "", preset="agentic-ai")
    labels = [t["label"] for t in g.topics]
    assert "react" not in labels and "react agent" in labels


def test_fde_and_ai_platform_goal_words_get_tracks() -> None:
    goal = (
        "Main role: Senior Forward Deployed Engineer. Backup: Senior Backend. "
        "Stretch: Principal SDE. customer discovery, integration, demos; "
        "guardrails, prompt injection, observability; context engineering; "
        "transformers, embeddings, fine tuning; PostgreSQL, vector database, "
        "AWS, OpenTelemetry; design docs and communication"
    )
    assert tree.unmatched(goal) == []
    topics = {
        name: " ".join(t["label"] for t in gm.from_text("x", "", preset=name).topics)
        for name in ("backend", "devops", "agentic-ai", "ai-era", "system-design")
    }
    assert "postgresql" in topics["backend"] and "opentelemetry" in topics["backend"]
    assert "aw" in topics["devops"].split() or "aws" in topics["devops"]
    assert "prompt inject" in topics["agentic-ai"]
    assert "context engineer" in topics["ai-era"]
    assert "design doc" in topics["system-design"]


# -- career growth (goal v4 area 13, 2026-12-26) -------------------------------


def test_career_growth_in_a_goal_names_the_career_track() -> None:
    for text in (
        "Career growth: senior to staff scope",
        "technical leadership and influence without authority",
        "mentoring, promotion packet, brag document",
    ):
        assert "career" in gm.presets_in(text), text
    # the job-hunt words still name it, as before
    for text in ("an offer", "salary negotiation", "a resume"):
        assert "career" in gm.presets_in(text), text


def test_career_track_weighs_more_and_covers_staff_growth() -> None:
    assert presets.meta("career")["weight"] == 0.6  # 0.4 before 2026-12-26
    labels = {t["label"] for t in gm.from_text("c", "", preset="career").topics}
    assert {"career growth", "staff engineer", "promotion packet"} <= labels
    assert {"mock interview", "referral"} & labels  # job-hunt topics kept
