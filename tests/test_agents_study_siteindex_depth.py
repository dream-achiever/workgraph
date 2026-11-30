# SPDX-License-Identifier: Apache-2.0
"""Website index §39.5: page depth (about / section / mention), worked
solutions, pages per site by yield, and seed packs for thin goal tracks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_study_siteindex_goal import (
    DAY,
    FakeWeb,
    H,
    _cli,
    _paths,
    site_pages,
)
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_depth as depth
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_goaltree as tree
from workgraph.agents.study import siteindex_grid as gridmod
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_route as route
from workgraph.agents.study import siteindex_sources as sources
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_terms as terms

S = "https://cases.example.com"
LIST_HEADS = [
    "Amazon Low Level Design Interview Questions",
    "1. Design a Parking Lot",
    "2. Design LRU Cache",
    "3. Design WhatsApp Read Receipts",
    "4. Design Splitwise",
    "5. Design Chess Game",
    "6. Design Elevator System",
]
PEER_HEADS = [
    "Top Low Level Design Round Interview Questions",
    "Design a Parking Lot",
    "Design a Rate Limiter",
    "Design WhatsApp",
    "Design Splitwise",
    "Design HashMap",
    "Design Chess",
]
SOLUTION_HEADS = [
    "Design WhatsApp",
    "Functional Requirements",
    "Non-Functional Requirements",
    "Data Model",
    "API Endpoints",
    "High Level Design",
    "Deep Dive",
]
STEPS_HEADS = [
    "What happens when you type a URL",
    "1. DNS lookup",
    "2. TCP handshake",
    "3. TLS",
    "4. HTTP request",
    "5. Rendering",
]


def _st(topic: str) -> tuple[str, ...]:
    return tuple(terms.words(topic))


# -- depth -------------------------------------------------------------------


def test_depth_tells_about_section_and_mention_apart() -> None:
    wa = _st("design whatsapp")
    assert depth.depth(wa, f"{S}/whatsapp", "Design WhatsApp", SOLUTION_HEADS) == (
        depth.FOCUS
    )
    t = LIST_HEADS[0]
    assert depth.depth(wa, f"{S}/amazon-lld", t, LIST_HEADS) == depth.MENTION
    assert depth.depth(wa, f"{S}/top-lld", PEER_HEADS[0], PEER_HEADS) == depth.MENTION
    assert depth.depth(_st("parking lot"), f"{S}/x", "Notes", ["Intro"]) == ""
    # numbered sections of one subject teach it: no list-like title
    tcp = _st("tcp handshake")
    assert depth.depth(tcp, f"{S}/url", STEPS_HEADS[0], STEPS_HEADS) == depth.SECTION
    # page 2 of a blog and a blog's own root list posts
    h = ["Latest", "Consistent hashing algorithm", "Kafka 101"]
    ch = _st("consistent hashing")
    assert depth.depth(ch, f"{S}/page/2/", "Blog (Page 2)", h) == depth.MENTION
    assert depth.depth(ch, f"{S}/blog", "Blog", h, "blog") == depth.MENTION
    # a post with a short path also gets kind "blog": it is not a list
    assert depth.depth(ch, f"{S}/blog/ch", "Notes", h, "blog") == depth.SECTION
    assert depth.depth(ch, f"{S}/p", "Problems", h, "problem-list") == depth.MENTION
    assert depth.depth(ch, f"{S}/", "Learn system design", h) == depth.MENTION


def test_solves_needs_two_solution_headings() -> None:
    assert depth.solves(SOLUTION_HEADS)
    assert not depth.solves(["Design WhatsApp", "Functional Requirements"])
    assert not depth.solves(["Requirements", "Functional Requirements"])  # one signal
    assert not depth.solves(LIST_HEADS)


# -- grid and route ----------------------------------------------------------


def _goal(paths: HubPaths) -> gm.Goal:
    goals = tree.save(
        paths,
        "c",
        "",
        [
            {
                "text": "design whatsapp, parking lot",
                "weight": 1.0,
                "targets": {"read": 1, "practice": 1},
            }
        ],
    )
    return goals[0]


def _put(
    paths: HubPaths, goal: str, url: str, title: str, heads: list[str], kind: str
) -> None:
    host = "cases.example.com"
    with store.connect(paths, host) as con:
        con.execute(
            "INSERT INTO pages(url, title, kind, headings, text, status, tier, "
            "quality) VALUES (?, ?, ?, ?, ?, 'ok', 'intermediate', 0.7)",
            (url, title, kind, json.dumps(heads), "x " * 400),
        )
        con.execute(
            "INSERT INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, ?, 0.8, 0, '[]')",
            (url, goal),
        )


def test_grid_counts_worked_solutions_not_lists(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    g = _goal(paths)
    _put(paths, g.name, f"{S}/amazon-lld", LIST_HEADS[0], LIST_HEADS, "interview")
    _put(paths, g.name, f"{S}/top-lld", PEER_HEADS[0], PEER_HEADS, "interview")
    grid = gridmod.build(paths, [g])
    t = {x["topic"]: x for x in grid["goals"][0]["topics"]}
    wa = next(v for k, v in t.items() if "whatsapp" in k)
    assert wa["roles"] == {} and wa["mentions"] == 2 and wa["best"] is None
    assert grid["goals"][0]["completeness"] == 0
    # a worked solution counts to read and to practise
    _put(paths, g.name, f"{S}/whatsapp", "Design WhatsApp", SOLUTION_HEADS, "problem")
    t = {x["topic"]: x for x in gridmod.build(paths, [g])["goals"][0]["topics"]}
    wa = next(v for k, v in t.items() if "whatsapp" in k)
    assert wa["roles"] == {"practice": 1, "read": 1} and wa["complete"]
    assert wa["best"]["url"] == f"{S}/whatsapp" and wa["best"]["depth"] == "focus"
    # callers that did not ask for mentions never see list pages
    found = gridmod.pages_by_topic(paths, [g])
    assert all(p["depth"] != "mention" for v in found.values() for p in v)
    steps = route.route(paths, g, done=set())
    assert {s["step"] for s in steps if "whatsapp" in s["topic"]} == {
        "read",
        "practice",
    } or [s["url"] for s in steps] == [f"{S}/whatsapp"]


# -- pages per site by yield -------------------------------------------------


def test_page_factor_follows_yield() -> None:
    assert planner.page_factor(10, 10, True) == pytest.approx(2.33, abs=0.01)
    assert planner.page_factor(43, 9, True) == pytest.approx(0.94, abs=0.01)
    assert planner.page_factor(40, 0, True) == pytest.approx(0.55, abs=0.01)
    assert planner.page_factor(3, 3, True) == 1.0  # too few pages to judge
    assert planner.page_factor(30, 30, False) == planner.FACTOR_MIN  # nothing left
    assert planner.pages_for({"page_factor": 2.33}, 10) == 23
    assert planner.pages_for({}, 10) == 10
    assert planner.pages_for({"page_factor": 0.5}, 1) == 1
    assert planner.pages_for({"page_factor": 2.5}, 0) == 0  # sign-in only run


def test_order_sets_page_factor_and_run_uses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_run

    paths = _paths(tmp_path)
    tree.save(paths, "p", "", [{"text": "consistent hashing", "weight": 1}])
    sites = planner.order(paths, [{"host": "new.example"}], {"p/x": 1.0})
    assert sites[0]["page_factor"] == 1.0
    seen: dict[str, int] = {}
    real = siteindex_run.crawl.crawl

    def spy(paths: HubPaths, site: dict[str, Any], **kw: Any) -> dict[str, Any]:
        seen[site["host"]] = kw["max_pages"]
        return real(paths, site, **kw)

    monkeypatch.setattr(siteindex_run.crawl, "crawl", spy)
    monkeypatch.setattr(
        planner,
        "order",
        lambda paths, s, gaps, *rest: [{**x, "page_factor": 2.0} for x in s],
    )
    logs: list[str] = []
    siteindex_run.run(
        paths,
        get=FakeWeb(site_pages()),
        is_signed=lambda h, host: False,
        today=DAY,
        pause=0,
        signin_first=False,
        pages=5,
        log=logs.append,
    )
    assert seen[H] == 10
    assert any(f"site {H}: 10 pages this run (yield x2.0)" in m for m in logs)


# -- seed packs for thin tracks ----------------------------------------------


def _grid(*rows: tuple[str, float]) -> dict[str, Any]:
    return {"goals": [{"goal": g, "completeness": c} for g, c in rows]}


def test_gap_packs_suggest_packs_of_thin_tracks_not_in_use(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    grid = _grid(("offer/fde", 0.24), ("offer/eng-blogs", 0.3), ("offer/dsa", 0.9))
    grid["goals"].append({"goal": "my own goal", "completeness": 0.0})
    got = sources.gap_packs(paths, grid)
    assert [p["pack"] for p in got] == ["fde", "eng-blogs"]
    tip = sources.hint(got)
    assert "fde (24%)" in tip and "site sources --gaps" in tip
    sources.add_pack(paths, "fde")
    assert [p["pack"] for p in sources.gap_packs(paths, grid)] == ["eng-blogs"]
    assert sources.hint([]) == ""
    assert sources.pack_of("offer/fde") == "fde" and sources.pack_of("x/nope") == ""


def test_thin_track_packs_cover_their_missing_topics() -> None:
    from workgraph.agents.study.siteindex_seedpacks import PACKS

    fde = " ".join(u for u, _ in PACKS["fde"])
    assert "azure/architecture" in fde and "lethain.com" in fde
    blogs = " ".join(u for u, _ in PACKS["eng-blogs"])
    assert "post-mortem" in blogs and "sre.google" in blogs


def test_cli_sources_gaps_adds_packs_and_grid_shows_the_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _paths(tmp_path)
    tree.save(paths, "offer", "", [tree.parse_track("fde:1")])
    out = _cli(["site", "grid"], paths, capsys)
    assert "seed packs would fill thin tracks: fde (0%)" in out
    out = _cli(["site", "sources", "--gaps"], paths, capsys)
    assert "pack fde: added (offer/fde 0%)" in out
    assert sources.load(paths)["packs"] == ["fde"]
    assert "no thin track" in _cli(["site", "sources", "--gaps"], paths, capsys)
    assert "seed packs would" not in _cli(["site", "grid"], paths, capsys)


def test_weekly_report_names_packs_for_thin_tracks(tmp_path: Path) -> None:
    from workgraph.agents.study import siteindex_weekly as weekly

    paths = HubPaths(home=tmp_path)
    goals = tree.save(paths, "offer", "", [tree.parse_track("eng-blogs:1")])
    text = weekly.build(paths, goals, DAY)
    assert "seed packs would fill thin tracks: eng-blogs" in text


def test_long_write_up_on_a_blog_host_is_a_post_not_a_tutorial() -> None:
    from workgraph.agents.study.siteindex_extract import extract, is_blog_host

    body = "".join(f"<h2>Part {i}</h2><p>{'detail ' * 120}</p>" for i in range(7))
    raw = f"<html><head><title>How we fixed it</title></head><body>{body}</body>"
    blog = extract("https://blog.example.com/how-we-fixed-it", raw)
    assert blog.kind == "post"
    assert extract("https://docs.example.com/how-we-fixed-it", raw).kind == "tutorial"
    assert is_blog_host("slack.engineering") and is_blog_host("netflixtechblog.com")
    assert not is_blog_host("sre.google") and not is_blog_host("baeldung.com")


def test_eng_blogs_preset_names_outages() -> None:
    labels = {t["label"] for t in gm.from_text("e", "", preset="eng-blogs").topics}
    assert any(x.startswith("outag") for x in labels)
