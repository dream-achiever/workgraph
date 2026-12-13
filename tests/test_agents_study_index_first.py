# SPDX-License-Identifier: Apache-2.0
"""index_first: indexed pages are the daily pack's source (concept pick,
reference texts, questions), with the switch off giving the old behaviour."""

from __future__ import annotations

from pathlib import Path

from test_agents_study import FakeChat, _roles
from test_agents_study_siteindex_ground import _page
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import (
    curriculum,
    index_questions,
    notes_out,
    refs,
    render,
    runner,
)
from workgraph.agents.study import generate as gen

WIKI = refs.Doc(
    "Consistent hashing", "https://en.wikipedia.org/wiki/CH", "reference", "x"
)
ARXIV = refs.Doc("Consistent hashing", "https://arxiv.org/abs/1", "papers", "x")


def _switch(paths: HubPaths, on: bool) -> None:
    cfg = cfgmod.load(paths)
    cfg.index_first = on
    cfgmod.save(paths, cfg)


def _two_pages(paths: HubPaths) -> list[str]:
    return [
        _page(paths, "a.example.com", "/ch", "Consistent Hashing Explained", 0.9),
        _page(paths, "b.example.com", "/ch", "Consistent hashing at scale", 0.9),
    ]


# --------------------------------------------------------------- references
def test_index_backed_concept_drops_search_hits(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    urls = _two_pages(paths)
    docs = refs.with_sites(paths, "consistent hashing", [WIKI, ARXIV])
    assert sorted(d.url for d in docs) == sorted(urls)


def test_switch_off_keeps_search_hits(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _two_pages(paths)
    _switch(paths, False)
    docs = refs.with_sites(paths, "consistent hashing", [WIKI, ARXIV])
    assert [d.url for d in docs[:2]] == [WIKI.url, ARXIV.url] and len(docs) == 4


def test_one_index_page_is_not_enough_to_drop_search_hits(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _page(paths, "a.example.com", "/ch", "Consistent Hashing Explained", 0.9)
    docs = refs.with_sites(paths, "consistent hashing", [WIKI])
    assert WIKI in docs and len(docs) == 2


def test_chosen_references_stay(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _two_pages(paths)
    mine = refs.Doc("CH notes", "https://my.blog/ch", "expert", "x")
    docs = refs.with_sites(paths, "consistent hashing", [mine, WIKI])
    assert mine in docs and WIKI not in docs


# ---------------------------------------------------------------- the pick
def test_index_backed_concept_gets_the_bigger_bonus(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _two_pages(paths)
    cfg = cfgmod.load(paths)
    cfg.site_index = True
    bonus = runner._backed_bonus(paths, cfg, lambda m: None)
    assert bonus("consistent hashing") == runner.INDEX_FIRST_BONUS
    assert bonus("raft leader election") == 0.0
    cfg.index_first = False
    old = runner._backed_bonus(paths, cfg, lambda m: None)
    assert old("consistent hashing") == runner.BACKED_BONUS


# --------------------------------------------------------------- questions
PAGE = (
    "We use a ring. How do you add a node to a consistent hashing ring "
    "without moving every key?\n"
    "Q2: Why does consistent hashing need virtual nodes for balance?\n"
    "Ready to learn more about hashing?\n"
    "What is a bloom filter and when would you use it?\n"
    "Why consistent hashing?\n"
    "## What are virtual nodes in consistent hashing?\n"
    "Before we dive in, since we talk about consistent hashing, is it done?\n"
)


def test_asked_takes_real_questions_about_the_concept() -> None:
    page = refs.Doc("Interview at X", "https://a.example.com/exp", "expert", PAGE)
    got = index_questions.asked([page, WIKI], "Consistent hashing")
    assert [g["q"] for g in got] == [
        "How do you add a node to a consistent hashing ring without moving every key?",
        "Why does consistent hashing need virtual nodes for balance?",
        "What are virtual nodes in consistent hashing?",
    ]
    assert got[0]["url"] == page.url and got[0]["title"] == "Interview at X"


def test_asked_skips_search_hits_and_repeats() -> None:
    wiki = refs.Doc("CH", WIKI.url, "reference", PAGE)
    assert index_questions.asked([wiki], "Consistent hashing") == []
    page = refs.Doc("p", "https://a.example.com/p", "expert", PAGE)
    twice = index_questions.asked([page, page], "Consistent hashing")
    assert len(twice) == 3


def test_attach_links_only_kept_questions_each_once() -> None:
    asked = [{"q": "Why vnodes?", "url": "https://a.example.com/x", "title": "X"}]
    qs = [{"q": "Why vnodes?"}, {"q": "Why vnodes?"}, {"q": "What is a ring?"}]
    assert index_questions.attach(qs, asked) == 1
    assert qs[0]["asked"]["url"] == "https://a.example.com/x"
    assert "asked" not in qs[1] and "asked" not in qs[2]
    assert index_questions.attach([{"q": "x"}], []) == 0


def test_block_is_empty_without_questions() -> None:
    assert index_questions.block([]) == ""
    assert "- Why vnodes?" in index_questions.block([{"q": "Why vnodes?"}])


class _Seen(FakeChat):
    def __init__(self) -> None:
        super().__init__()
        self.outline = ""

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        if "Write the study outline" in user:
            self.outline = user
        return super().__call__(model, system, user, max_tokens)


def test_build_pack_uses_page_questions_and_renders_where(tmp_path: Path) -> None:
    pick = curriculum.Pick(_roles()["a"], "Consistent hashing", "curriculum")
    asked = [{"q": "Why vnodes?", "url": "https://a.example.com/x", "title": "X"}]
    chat = _Seen()
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None, asked=asked)
    assert "- Why vnodes?" in chat.outline
    q = pack["questions"][1]
    assert q["asked"]["url"] == "https://a.example.com/x"
    assert "asked" not in pack["questions"][0]
    md = notes_out.note_markdown(pack, "2026-12-13", tmp_path)
    assert md.count("*Asked on: [X](https://a.example.com/x)*") == 1
    assert 'Asked on: <a href="https://a.example.com/x">X</a>' in render.page(
        pack, "2026-12-13"
    )


def test_build_pack_without_page_questions_is_unchanged() -> None:
    pick = curriculum.Pick(_roles()["a"], "Consistent hashing", "curriculum")
    chat = _Seen()
    pack = gen.build_pack(chat, "big", "small", pick, 3, lambda m: None)
    assert "pages you indexed" not in chat.outline
    assert not any("asked" in q for q in pack["questions"])
    assert "Asked on" not in render.page(pack, "2026-12-13")


def test_where_md_needs_an_https_link() -> None:
    assert index_questions.where_md({"q": "x"}) == ""
    assert index_questions.where_md({"asked": {"url": "http://a/x"}}) == ""
    assert (
        index_questions.where_md({"asked": {"url": "https://a/x", "title": "A"}})
        == "*Asked on: [A](https://a/x)*"
    )
