# SPDX-License-Identifier: Apache-2.0
"""Goal gaps of the website index (§39.7): word meanings, the high-scale
track, thin topics read first, incidents told as stories."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_depth as depth
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_goaltree as tree
from workgraph.agents.study import siteindex_score as score
from workgraph.agents.study import siteindex_seedpacks as packs
from workgraph.agents.study import siteindex_star as star
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import siteindex_thin as thin


def _topic(goal: gm.Goal, label: str) -> dict:
    return next(t for t in goal.topics if t["label"] == label)


# -- 1. one word, two meanings ---------------------------------------------


def test_palindrome_partitioning_is_not_system_design_partitioning() -> None:
    """Real false match in the index (2026-11-30)."""
    sd = gm.from_text("sd", "", preset="system-design")
    t = _topic(sd, "partition")
    assert t["not"] and t["with"]
    title = "Buttercola: Leetcode: Palindrome Partitioning"
    assert depth.depth(("partition",), "https://x.com/p", title, [], topic=t) == ""
    # without the topic's meaning words it matched, as before
    assert depth.depth(("partition",), "https://x.com/p", title, []) == depth.FOCUS
    ok = "Database partitioning: range and hash partitioning of an array of shards"
    assert depth.depth(("partition",), "https://x.com/p", ok, [], topic=t)
    assert "partition" not in score.field_score(sd, title)[1]
    assert "partition" in score.field_score(sd, ok)[1]


def test_meanings_for_behavioural_and_dsa_topics() -> None:
    beh = gm.from_text("b", "", preset="behavioral")
    assert not score.field_score(beh, "Rust ownership and borrowing explained")[1]
    assert score.field_score(beh, "Ownership: a leadership principle story")[1]
    git = "Conflict resolution in git merge and rebase"
    assert "conflict resolution" not in score.field_score(beh, git)[1]
    dsa = gm.from_text("d", "", preset="dsa")
    assert "slid window" not in score.field_score(dsa, "TCP sliding window")[1]
    assert "slid window" in score.field_score(dsa, "Sliding window on a subarray")[1]


def test_a_topic_without_meanings_matches_as_before() -> None:
    g = gm.from_text("x", "partitioning")  # manual text, no preset
    assert "not" not in _topic(g, "partition")
    assert score.field_score(g, "Palindrome Partitioning")[1] == ["partition"]


# -- 2. high-scale track ---------------------------------------------------


def test_high_scale_track_from_the_goal_text() -> None:
    text = "system design for very high scale in billions, very low latency"
    names = [t["preset"] for t in tree.tracks_from_text(text)]
    assert "high-scale" in names
    g = gm.from_text("h", "", preset="high-scale")
    labels = {t["label"] for t in g.topics}
    assert {"tail latency", "hot partition", "load shedd"} <= labels
    assert g.targets == {"learn": 1, "read": 2}
    power = "Load shedding schedule: Eskom electricity power cuts"
    assert "load shedd" not in score.field_score(g, power)[1]
    srv = "Load shedding: dropping requests when a server is overloaded"
    assert "load shedd" in score.field_score(g, srv)[1]
    assert packs.PACKS["high-scale"]
    assert any("cheat" in u for u, _ in packs.PACKS["system-design"])


# -- 5. thin topics are read first -----------------------------------------


def _grid(goal: gm.Goal, done: set[str]) -> dict:
    return {
        "goals": [
            {
                "goal": goal.name,
                "topics": [
                    {"topic": t["label"], "complete": t["label"] in done}
                    for t in goal.topics
                ],
            }
        ]
    }


def test_thin_topics_lift_their_queued_links_once(tmp_path: Path) -> None:
    lld = gm.from_text("o/lld", "", preset="lld")
    every = {t["label"] for t in lld.topics}
    t = thin.from_grid(_grid(lld, every - {"solid principl"}), [lld])
    assert [x.get("label") for x in t] == ["solid principl"]
    assert thin.hit(t, "", "https://a.io/learn/lld/solid-principles-exercises")
    assert not thin.hit(t, "Design a parking lot", "https://a.io/lld/parking-lot")
    # a folder named after the topic does not lift every page in it
    assert not thin.hit(t, "", "https://a.io/solid-principles/join-community")

    paths = HubPaths(home=tmp_path)
    with store.connect(paths, "a.io") as con:
        for url, est in (
            ("https://a.io/learn/lld/solid-principles-exercises", 0.8),
            ("https://a.io/lld/parking-lot", 0.9),
        ):
            con.execute("INSERT INTO inventory(url, est) VALUES (?, ?)", (url, est))
            store.enqueue(con, url, 1, est, "sitemap")
        store.enqueue(con, "https://a.io/solid-principles", 0, 0.1, "bookmark")
        assert thin.lift(con, t) == 1
        assert thin.lift(con, t) == 0  # running it again changes nothing
        top = store.pop(con, 1)[0]["url"]
        assert top.endswith("solid-principles-exercises")
        prio = con.execute("SELECT prio FROM queue WHERE via='bookmark'").fetchone()[0]
        assert prio == 0.1  # bookmarks keep their place

        fr = frontier.Frontier([lld], lambda u: True, thin=t)
        fr.offer(con, "https://a.io/solid-principles-quiz", "", "link", 1)
        fr.offer(con, "https://a.io/clean-code-quiz", "", "link", 1)
        got = dict(con.execute("SELECT url, prio FROM queue").fetchall())
        assert (
            got["https://a.io/solid-principles-quiz"]
            > got["https://a.io/clean-code-quiz"]
        )


def test_a_role_most_topics_lack_lifts_links_of_that_kind() -> None:
    """Every system-design topic lacked a cheat sheet (role recall)."""
    sd = gm.from_text("o/sd", "", preset="system-design")
    grid = {
        "goals": [
            {
                "goal": sd.name,
                "topics": [
                    {"topic": t["label"], "complete": False, "missing": {"recall": 1}}
                    for t in sd.topics
                ],
            }
        ]
    }
    t = thin.from_grid(grid, [sd])
    assert {"role": "recall", "goal": sd} in t
    assert thin.hit(t, "", "https://d.io/blog/system-design-cheat-sheet")
    assert not thin.hit(t, "", "https://d.io/blog/react-hooks-cheat-sheet")
    half = dict(grid)
    half["goals"] = [dict(grid["goals"][0])]
    half["goals"][0]["topics"] = [
        dict(x, missing={}) if i else x
        for i, x in enumerate(grid["goals"][0]["topics"])
    ]
    assert not [x for x in thin.from_grid(half, [sd]) if "role" in x]


# -- 3. incidents told as a story ------------------------------------------

WE = " ".join(["We checked the pool again and we saw the same thing."] * 12)
STORY = f"""# Battling database performance

## The initial investigation

Earlier this year we saw intermittent timeouts talking to our database. The
on-call engineer was paged twice and latency went up for customers. {WE}

## Repeated slowdown

Another incident: timeouts again, and an outage of the dashboard for ten
minutes. Error rates rose and the alert fired.

## The eventual fix

We decided to add an index on the events table. Latency fell by 80%.

## Wrap up

Next time we will profile first. Incidents like this take patience.

## See related articles

We spent two years building our product and it is great for incidents.
"""


def test_a_debugging_story_is_an_incident_and_keeps_the_footer_out() -> None:
    heads = [
        "The initial investigation",
        "Repeated slowdown",
        "The eventual fix",
        "Wrap up",
        "See related articles",
    ]
    assert star.is_incident("Battling database performance | Blog", heads, STORY)
    out = star.star(STORY)
    assert star.complete(out)
    assert not any("two years" in s for v in out.values() for s in v)
    assert out["result"][0].startswith("Next time")


def test_buyers_guides_and_agent_posts_are_not_incidents() -> None:
    """Real false positives on the index (2026-11-30)."""
    heads = ["Automated timeline construction", "Root cause analysis", "Timeline"]
    assert not star.is_incident(
        "Best incident postmortem software: Complete guide for 2026", heads, STORY
    )
    agent = " ".join(["We route the alert to the agent and we review it."] * 40)
    assert not star.is_incident(
        "Streamlining Security Investigations with Agents",
        ["Investigation Loop", "Investigation Flow", "Critic's Timeline"],
        agent,
    )


def test_a_contents_list_is_not_the_situation() -> None:
    text = (
        "Clouds and caches\nSpike in timeouts\nMemcache joins\nWhat did we learn?\n\n"
        "We moved our infrastructure into the cloud last month, all of it.\n"
    )
    assert star.star(text)["situation"] == [
        "We moved our infrastructure into the cloud last month, all of it."
    ]
