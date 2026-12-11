# SPDX-License-Identifier: Apache-2.0
"""``goal_only``: search, explain and the bookmark reader keep only what
serves a goal; the scorer reads video titles and "balancer" correctly."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents import HubPaths
from workgraph.agents.study import bookmarks, bookmarks_read, goal_fit, sites
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_query as q
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_terms as terms

DAY = dt.date(2026, 12, 11)
GOAL = "system design: caching, sharding, consistent hashing, load balancing"


def _goals() -> list[gm.Goal]:
    return [gm.from_text("sd", GOAL)]


def _goal_only(paths: HubPaths, on: bool = True) -> None:
    gm.save(paths, gm.from_text("sd", GOAL))
    cfg = cfgmod.load(paths)
    cfg.goal_only = on
    cfgmod.save(paths, cfg)


# ------------------------------------------------------------------- scorer
def test_balancer_stems_like_balancing() -> None:
    assert terms.stem("balancer") == terms.stem("balancing") == "balanc"
    assert terms.stem("sequencer") == terms.stem("sequencing")
    assert terms.stem("server") == "server"  # only -ancer/-encer change


def test_video_tab_titles_lose_count_and_site_name() -> None:
    t = "(7936) Proxy vs Reverse Proxy vs Load Balancer | Simply Explained - YouTube"
    assert score.clean_title(t).startswith("Proxy vs Reverse")
    assert not score.clean_title(t).endswith("YouTube")
    yt = [gm.from_text("cases", "design youtube, design netflix, url shortener")]
    url = "https://www.youtube.com/watch?v=x"
    # before: "YouTube" matched the topic "design youtube" (0.3 for any video)
    assert score.link(yt, url, "How to increase PPF returns? - YouTube").content == 0
    lb = score.link(_goals(), url, t)
    assert lb.content >= score.RELEVANT and "load balanc" in lb.why[0]


# -------------------------------------------------------------------- judge
def _embedder(vec: dict[str, list[float]]) -> Any:
    """A fake embedding model: topic labels and texts by their first word."""

    def make(paths: Any, model: str) -> tuple[Any, str, str]:
        def embed(texts: list[str]) -> list[list[float]]:
            return [vec.get(t.split()[0].lower(), [0.0, 1.0, 0.0]) for t in texts]

        return embed, "fake-embed", ""

    return make


def test_judge_keeps_by_words_or_meaning_and_waits_without_model(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    near = {w: [1.0, 0.0, 0.0] for w in ("caching", "sharding", "consistent")}
    near |= {"load": [1.0, 0.0, 0.0], "word": [0.95, 0.31, 0.0]}
    near["how"] = [0.0, 0.0, 1.0]  # far from every topic
    j = goal_fit.Judge(paths, _goals(), embedder=_embedder(near))
    # words alone: the title names a goal topic, no model needed
    assert j.verdict("u1", "Consistent hashing explained", "ring of nodes") == "keep"
    assert j._tried is False
    # meaning: no topic word, but close to a goal topic
    assert j.verdict("u2", "Word Break Editorial", "dp over prefixes") == "keep"
    # far from every topic
    assert j.verdict("u3", "How to increase PPF returns", "tax saving") == "off-goal"
    none = goal_fit.Judge(
        paths, _goals(), embedder=lambda p, m: (None, "", "outside the model hours")
    )
    assert none.verdict("u4", "Word Break Editorial", "dp") == "goal-check"
    assert "model hours" in none.why_not


def test_no_judge_unless_goal_only_and_goals(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    assert cfgmod.load(paths).goal_only is False  # default: keep everything
    assert goal_fit.judge(paths) is None
    _goal_only(paths, on=False)
    assert goal_fit.judge(paths) is None
    _goal_only(paths)
    j = goal_fit.judge(paths)
    assert j is not None and [g.name for g in j.goals] == ["sd"]


# ------------------------------------------------------------ bookmark read
def _index(paths: HubPaths, urls: dict[str, str]) -> None:
    items = {
        u: {
            "title": t,
            "folders": [],
            "added": "2026-01-01",
            "position": 0,
            "host": bookmarks.host_of(u),
            **bookmarks.classify(u, t, []),
        }
        for u, t in urls.items()
    }
    bookmarks.save(paths, {"scanned": DAY.isoformat(), "items": items})


def _page(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title></head><main><h1>{title}</h1>" + (
        f"<p>{body} </p>" * 40 + "</main></html>"
    )


class _Fixed:
    """A judge with fixed verdicts by URL."""

    def __init__(self, verdicts: dict[str, str]) -> None:
        self.verdicts, self.why_not = verdicts, "outside the model hours"

    def verdict(self, url: str, title: str, text: str, kind: str = "page") -> str:
        return self.verdicts.get(url, "keep")


def test_reader_saves_only_kept_pages_and_retries_the_rest(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    good = "https://blog.dev/guides/consistent-hashing-explained"
    off = "https://blog.dev/guides/ppf-returns-explained"
    wait = "https://blog.dev/guides/word-break-editorial"
    _index(paths, {good: "Consistent hashing", off: "PPF", wait: "Word Break"})
    pages = {
        good: _page("Consistent hashing", "Consistent hashing spreads keys."),
        off: _page("PPF returns", "Tax saving with PPF."),
        wait: _page("Word Break", "Split a string into dictionary words."),
    }
    judge = _Fixed({off: "off-goal", wait: "goal-check"})
    out = bookmarks_read.read(
        paths,
        lambda u, private=None: pages[u].encode(),
        today=DAY,
        pause=0,
        resolves=lambda h: True,
        keep=judge,
    )
    assert out["ok"] == 1 and out["failed:off-goal"] == 1
    assert out["failed:goal-check"] == 1
    assert {p["url"] for p in sites.pages(paths)} == {good}
    state = bookmarks_read.load(paths)["pages"]
    assert state[off]["retry"] == (DAY + dt.timedelta(days=30)).isoformat()
    assert state[wait]["retry"] == (DAY + dt.timedelta(days=1)).isoformat()
    assert "model hours" in state[wait]["detail"]
    assert bookmarks_read.todo(paths, DAY) == []


def test_reader_keeps_everything_when_goal_only_is_off(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _goal_only(paths, on=False)
    off = "https://blog.dev/guides/ppf-returns-explained"
    _index(paths, {off: "PPF"})
    page = _page("PPF returns", "Tax saving with PPF.").encode()
    out = bookmarks_read.read(
        paths, lambda u, private=None: page, today=DAY, pause=0, resolves=lambda h: True
    )
    assert out["ok"] == 1  # as before: no judge, the page is saved
    assert json.loads(sites._file(paths, off).read_text())["bookmarked"]


# ---------------------------------------------------------- search, explain
def _site(paths: HubPaths) -> tuple[str, str]:
    on = "https://sd.dev/sharding-guide"
    off = "https://sd.dev/sharding-pricing-news"
    with store.connect(paths, "sd.dev") as con:
        for url, title, c in ((on, "Sharding guide", 0.8), (off, "Sharding news", 0.2)):
            store.save_page(
                con,
                {"url": url, "title": title, "text": "sharding keys " * 30,
                 "status": "ok", "kind": "blog"},
            )  # fmt: skip
            con.execute(
                "INSERT INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'sd', ?, 0, '')",
                (url, c),
            )
    return on, off


def test_explain_keeps_goal_pages_only_when_asked(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    on, off = _site(paths)
    assert {p["url"] for p in q.explain(paths, "sharding")["pages"]} == {on, off}
    got = q.explain(paths, "sharding", goal_only=True)["pages"]
    assert [p["url"] for p in got] == [on]


def test_site_search_defaults_to_any_goal_with_goal_only(tmp_path: Path) -> None:
    from workgraph.mcp.server import build_site_explore

    paths = HubPaths(home=tmp_path)
    on, off = _site(paths)
    before = build_site_explore("sharding", paths=paths)
    assert on in before and off in before  # goal_only off: every page
    _goal_only(paths)
    after = build_site_explore("sharding", paths=paths)
    assert on in after and off not in after


def test_preview_judges_read_pages_and_unread_videos_without_changes(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    page = "https://blog.dev/guides/ppf-returns-explained"
    video = "https://www.youtube.com/watch?v=abc"
    _index(paths, {page: "PPF", video: "Load balancer explained - YouTube"})
    body = _page("PPF returns", "Tax saving with PPF.").encode()
    bookmarks_read.read(
        paths, lambda u, private=None: body, today=DAY, pause=0,
        resolves=lambda h: True, only="blog.dev",
    )  # fmt: skip
    before = bookmarks_read.load(paths)
    j = goal_fit.Judge(paths, _goals(), embedder=_embedder({"ppf": [0, 0, 1.0]}))
    out = goal_fit.preview(paths, j)
    by = {r["url"]: r for r in out["rows"]}
    assert by[video]["verdict"] == "keep" and by[video]["from"] == "title"
    assert by[video]["words"] >= score.RELEVANT and by[video]["meaning"] is None
    assert by[page]["from"] == "text" and by[page]["verdict"] == "off-goal"
    assert by[page]["meaning"] == 0.0
    assert out["counts"] == {"keep": 1, "off-goal": 1}
    assert bookmarks_read.load(paths) == before  # nothing changed


# ---------------------------------------------------------------------- cli
def _config(paths: HubPaths, *argv: str) -> int:
    import argparse

    from workgraph.agents.study import cli as study_cli

    parser = argparse.ArgumentParser()
    study_cli.add_study_parser(parser.add_subparsers(dest="cmd"))
    return study_cli.cmd_study(parser.parse_args(["study", "config", *argv]), paths)


def test_config_goal_only_flag_turns_it_on_and_off(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    assert not cfgmod.load(paths).goal_only  # default off
    assert _config(paths, "--goal-only", "on") == 0
    assert cfgmod.load(paths).goal_only
    assert _config(paths, "--primer", "off") == 0  # other flags leave it alone
    assert cfgmod.load(paths).goal_only
    assert _config(paths, "--goal-only", "off") == 0
    assert not cfgmod.load(paths).goal_only


def test_meaning_only_does_not_keep_on_a_goal_word(tmp_path: Path) -> None:
    """talks_strict: one goal word in a video title is not enough."""
    paths = HubPaths(home=tmp_path)
    none = goal_fit.Judge(
        paths, _goals(), embedder=lambda p, m: (None, "", "outside the model hours")
    )
    title = "Consistent hashing explained"
    assert none.verdict("u1", title, "") == "keep"  # default: as before
    assert none.fit("u1", title, "", "video", meaning_only=True)["verdict"] == (
        "goal-check"
    )
    near = {"consistent": [1.0, 0.0, 0.0], "how": [0.0, 0.0, 1.0]}
    j = goal_fit.Judge(paths, _goals(), embedder=_embedder(near))
    assert j.fit("u1", title, "", "video", meaning_only=True)["verdict"] == "keep"
    far = j.fit("u2", "How consistent hashing ads pay", "", "video", meaning_only=True)
    assert far["verdict"] == "off-goal"
