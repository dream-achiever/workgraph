# SPDX-License-Identifier: Apache-2.0
"""Discovered websites are reviewed before they are read (ADR-0077 §39):
new never-kinds (affiliate/redirect hops, bug trackers, tech news), keep /
drop / keep-path-only decisions with a reason, apply and undo."""

from __future__ import annotations

import json

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import rescope, seed, signin, store, triage
from workgraph.agents.study.siteindex.never import kind, reason


@pytest.mark.parametrize(
    ("host", "want"),
    [
        # affiliate networks and shorteners (coursera.pxf.io, 2026-12-25)
        ("coursera.pxf.io", "redirect"),
        ("datacamp.pxf.io", "redirect"),
        ("bit.ly", "redirect"),
        ("t.co", "redirect"),
        ("click.example.com", "redirect"),
        ("go.skimresources.com", "redirect"),
        # bug trackers
        ("bugzilla.mozilla.org", "tracker"),
        ("bugs.openjdk.org", "tracker"),
        ("issues.apache.org", "tracker"),
        ("jira.mongodb.org", "tracker"),
        ("issuetracker.google.com", "tracker"),
        # tech trade press and tech-culture news
        ("www.404media.co", "news"),
        ("anandtech.com", "news"),
        ("www.computerworld.com", "news"),
        ("infoworld.com", "news"),
        ("tomshardware.com", "news"),
        ("bleepingcomputer.com", "news"),
        # never matched: blogs, docs and products with a near name
        ("bugsnag.com", ""),
        ("issuehunt.io", ""),
        ("blog.cloudflare.com", ""),
        ("atscaleconference.com", ""),
        ("pxf.dev", ""),
        ("jira.atlassian.engineering", "tracker"),
        ("tracking-pixels-explained.dev", ""),
        ("engineering.atspotify.com", ""),
    ],
)
def test_new_never_kinds(host: str, want: str) -> None:
    assert kind(host) == want


def test_new_kinds_have_a_reason() -> None:
    assert reason("coursera.pxf.io") == "affiliate or redirect link: never indexed"
    assert reason("bugzilla.mozilla.org") == "bug tracker: never indexed"


def _site(host: str, *seeds: str, **kw: object) -> dict:
    return {"host": host, "url": f"https://{host}/", "seeds": list(seeds),
            "whole": True, "source": "discovered", "bookmarks": 0} | kw  # fmt: skip


def test_decide_never_kind_and_review_rule_drop() -> None:
    row = triage.decide(_site("404media.co", "https://www.404media.co/a/"), [])
    assert (row["decision"], row["rule"]) == ("drop", "never:news")
    row = triage.decide(
        _site("bankrate.com", "https://bankrate.com/x/"), ["Best mortgage loans"]
    )
    assert row["decision"] == "drop" and row["rule"].startswith("review:")


def test_decide_keeps_what_you_kept_and_company_blogs() -> None:
    assert (
        triage.decide(_site("6figr.com", "https://6figr.com/a"), [], {"6figr.com"})[
            "rule"
        ]
        == "kept"
    )
    blog = _site("blog.example.com", "https://blog.example.com/p/1", blog_for=["x.com"])
    assert triage.decide(blog, [])["decision"] == "keep"


def test_decide_ads_only_is_dropped() -> None:
    s = _site("vendor.io", "https://vendor.io/?utm_source=sponsorship&utm_medium=cpc",
              "https://vendor.io/pricing")  # fmt: skip
    assert triage.decide(s, [])["rule"] == "ads"
    # a newsletter link (utm, not an ad) next to a post is kept
    s = _site("vendor.io", "https://vendor.io/?utm_source=latent.space&utm_medium=ainews",
              "https://vendor.io/docs/x")  # fmt: skip
    assert triage.decide(s, [])["decision"] == "keep"


def test_decide_path_only_when_every_link_is_in_the_post_section() -> None:
    s = _site(
        "bmc.com", "https://www.bmc.com/blogs/acid/", "https://www.bmc.com/blogs/mse/"
    )
    row = triage.decide(s, [])
    assert (row["decision"], row["roots"]) == ("path", ["/blogs/"])
    # a tutorial at the root next to blog links: the site stays whole
    s = _site("realpython.com", "https://realpython.com/blog/python/caching/",
              "https://realpython.com/cpython-source-code-guide/")  # fmt: skip
    assert triage.decide(s, [])["decision"] == "keep"
    # an image under /images/posts/ is not a post section
    s = _site(
        "pmem.io", "https://pmem.io/images/posts/numa.png", "https://pmem.io/pmdk/"
    )
    assert triage.decide(s, [])["decision"] == "keep"
    # an engineering blog host is never cut
    s = _site("engineering.example.com", "https://engineering.example.com/blog/a")
    assert triage.decide(s, [])["decision"] == "keep"


def test_decide_indexed_site_with_goal_pages_outside_stays_whole() -> None:
    s = _site(
        "afteracademy.com",
        "https://afteracademy.com/blog/a",
        "https://afteracademy.com/blog/b",
    )
    goal = ["/blog/a", "/course/x", "/course/y"]  # 2 of 3 outside /blog/
    assert triage.decide(s, [], goal_paths=goal)["decision"] == "keep"
    assert triage.decide(s, [], goal_paths=["/blog/a", "/blog/b"])["decision"] == "path"


def test_your_decision_wins() -> None:
    s = _site(
        "asana.com",
        "https://asana.com/inside-asana/x",
        "https://asana.com/resources/okr",
    )
    manual = {
        "asana.com": {"decision": "path", "why": "eng posts", "roots": ["inside-asana"]}
    }
    row = triage.decide(s, [], manual=manual)
    assert (row["decision"], row["roots"], row["rule"]) == (
        "path",
        ["/inside-asana/"],
        "manual",
    )


def test_restrict_cuts_to_the_roots_and_marks_for_prune() -> None:
    s = _site(
        "asana.com", "https://asana.com/inside-asana/x", "https://asana.com/apps/y"
    )
    other = _site("other.dev", "https://other.dev/a")
    got = triage.restrict([s, other], {"asana.com": ("/inside-asana/",)})
    cut = got[0]
    assert cut["seeds"] == [
        "https://asana.com/inside-asana/x",
        "https://asana.com/inside-asana/",
    ]
    assert cut["whole"] is False and cut["company_posts"] and cut["goal_only"]
    assert seed._in_scope("https://asana.com/inside-asana/new-post", cut)
    assert not seed._in_scope("https://asana.com/apps/z", cut)
    assert got[1] == other
    # nothing saved: the list is the same object (today's behaviour)
    sites = [other]
    assert triage.restrict(sites, {}) is sites


def test_rescope_keeps_the_roots_you_chose(hub: HubPaths) -> None:
    s = triage.restrict(
        [_site("bmc.com", "https://www.bmc.com/blogs/a/")], {"bmc.com": ("/blogs/",)}
    )[0]
    with store.connect(hub, "bmc.com") as con:
        assert rescope.with_roots(con, s) is s


def test_apply_and_undo(hub: HubPaths) -> None:
    rows = [
        {"host": "clay.com", "decision": "drop", "rule": "manual", "roots": []},
        {
            "host": "coursera.pxf.io",
            "decision": "drop",
            "rule": "never:redirect",
            "roots": [],
        },
        {"host": "bmc.com", "decision": "path", "rule": "posts", "roots": ["/blogs/"]},
        {"host": "keep.dev", "decision": "keep", "rule": "goal", "roots": []},
    ]
    from datetime import datetime

    now = datetime(2026, 12, 25, 21, 0)
    got = triage.apply(hub, rows, now)
    assert got["skip"] == ["clay.com"]  # never-kinds are left to the sweep
    assert signin.choices(hub)["clay.com"] == "skip"
    assert triage.kept_paths(hub) == {"bmc.com": ("/blogs/",)}
    data = json.loads(triage.path_of(hub).read_text())
    assert data["applied"]["2026-12-25"]["skip"] == ["clay.com"]
    back = triage.undo(hub, "2026-12-25")
    assert back["skip"] == ["clay.com"]
    assert "clay.com" not in signin.choices(hub)
    assert triage.kept_paths(hub) == {}


def test_candidates_unchanged_without_a_triage_file(hub: HubPaths) -> None:
    assert triage.kept_paths(hub) == {}
    assert triage.load(hub) == {"manual": {}, "paths": {}, "applied": {}}


def test_a_broken_triage_file_is_set_aside_not_dropped(hub: HubPaths) -> None:
    """ADR-0102: triage.json is read with state.read_json, so a broken file
    is kept as ``triage.json.corrupt-<time>`` (your keep/drop/path decisions
    stay recoverable) instead of being read as empty and overwritten."""
    p = triage.path_of(hub)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"manual": {"clay.com": ', encoding="utf-8")
    assert triage.load(hub) == {"manual": {}, "paths": {}, "applied": {}}
    assert not p.exists()
    [kept] = p.parent.glob("triage.json.corrupt-*")
    assert kept.read_text(encoding="utf-8").startswith('{"manual"')


@pytest.mark.parametrize(
    ("argv", "dest", "want"),
    [
        (["--keep-host", "a.com"], "keep", "a.com"),
        (["--keep", "a.com"], "keep", "a.com"),  # today's spelling still works
        (["--path-only", "a.com", "/blog/"], "path", ["a.com", "/blog/"]),
        (["--path", "a.com", "/blog/"], "path", ["a.com", "/blog/"]),
    ],
)
def test_triage_decision_flags_keep_their_old_spellings(
    argv: list[str], dest: str, want: object
) -> None:
    """--keep/--path clashed with ``backup prune --keep N`` and ``worktree pin
    --path`` (CLI lint flag-meaning); the new names keep the old ones as
    argparse prefixes, so nothing typed today breaks."""
    from workgraph.__main__ import build_parser

    ns = build_parser().parse_args(["agents", "study", "site", "triage", *argv])
    assert getattr(ns, dest) == want
