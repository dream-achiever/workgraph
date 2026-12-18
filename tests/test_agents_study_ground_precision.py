# SPDX-License-Identifier: Apache-2.0
"""Pages that back a daily pack are about its concept (2026-12-18 packs).

- "Probing follow-ups a bar raiser asks and how to answer them" was backed by
  a forward-deployed question list: "how to answer them" counted "them";
- "Design a library management system" by "Create an infinite icon library
  ..." (one shared word) and "React state management library";
- one post on designgurus.io and designgurus.org was read and cited twice;
- sources read "X > X > Section" because the page's own heading repeated."""

from __future__ import annotations

from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.study import refs
from workgraph.agents.study import siteindex_ground as ground
from workgraph.agents.study import siteindex_store as store

LONG = "word " * 400


def _page(paths: HubPaths, host: str, path: str, title: str, goal: float) -> str:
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
            },
        )
        con.execute(
            "INSERT OR REPLACE INTO page_goal(url, goal, content, hub, why) "
            "VALUES (?, 'g', ?, 0, '[]')",
            (url, goal),
        )
        con.commit()
    return url


# ------------------------------------------------------------------ words
def test_pronouns_are_not_words_so_a_vague_part_is_not_looked_up() -> None:
    concept = "Probing follow-ups a bar raiser asks and how to answer them"
    assert "them" not in ground.words_of(concept)
    assert ground.parts_of(concept) == ["Probing follow-ups a bar raiser asks"]
    assert "answer them" not in ground.short_parts(concept)
    assert ground.plain_words("answer them") == ["answer"]
    # other words are kept as before
    assert ground.words_of("STAR answers for your incidents") == [
        "star",
        "answer",
        "incident",
    ]


def test_a_how_to_answer_them_title_no_longer_backs_the_concept(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _page(
        paths,
        "a.example.com",
        "/fde",
        "Forward Deployed Engineer Interview Questions, and How to Answer Them",
        0.9,
    )
    # the real index holds the other words too (each on some page)
    _page(paths, "b.example.com", "/p", "Probing questions in system design", 0.9)
    _page(paths, "c.example.com", "/b", "What a bar raiser is", 0.9)
    _page(paths, "d.example.com", "/f", "Follow-ups and what an interviewer asks", 0.9)
    got = ground.pages_for(
        paths, "Probing follow-ups a bar raiser asks and how to answer them"
    )
    assert "https://a.example.com/fde" not in [p["url"] for p in got]


# ------------------------------------------------------------------ pair
def test_a_two_word_name_needs_its_words_side_by_side(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    good = _page(
        paths, "a.example.com", "/lms", "Design a Library Management System", 0.9
    )
    _page(
        paths,
        "b.example.com",
        "/react",
        "Building a React state management library",
        0.9,
    )
    urls = [
        p["url"] for p in ground.pages_for(paths, "Design a library management system")
    ]
    assert urls == [good]


def test_pair_rule_is_only_for_design_problems(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    star = _page(paths, "a.example.com", "/s", "The STAR method for answers", 0.9)
    assert [p["url"] for p in ground.pages_for(paths, "STAR answers")] == [star]


def test_pair_rule_keeps_titles_that_name_the_phrase(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    a = _page(paths, "a.example.com", "/ch", "Consistent Hashing Explained", 0.9)
    b = _page(paths, "b.example.com", "/rl", "Rate limiting: token buckets", 0.9)
    assert [p["url"] for p in ground.pages_for(paths, "Consistent hashing")] == [a]
    assert [p["url"] for p in ground.pages_for(paths, "Rate limiting")] == [b]


# ------------------------------------------------------------------ mirrors
def test_a_mirror_on_another_host_of_the_brand_is_left_out(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    t = "Consistent Hashing Explained"
    io = _page(paths, "designgurus.io", "/ch", t, 0.95)
    org = _page(paths, "www.designgurus.org", "/ch", t, 0.95)
    other = _page(paths, "c.example.com", "/ring", "Consistent hashing rings", 0.7)
    urls = [p["url"] for p in ground.pages_for(paths, "Consistent hashing")]
    assert len([u for u in urls if u in (io, org)]) == 1
    assert other in urls


def test_mirror_key_brand_and_title() -> None:
    k = ground.mirror_key
    assert k("https://www.designgurus.io/b/x", "A  Post!") == k(
        "https://designgurus.org/b/x", "a post"
    )
    assert k("https://glassdoor.co.in/x", "T")[0] == "glassdoor"
    assert k("https://a.com/x", "T") != k("https://b.com/x", "T")
    assert k("https://a.com/x", "T") != k("https://a.org/x", "Other")


def test_distinct_keeps_untitled_rows_and_the_first_copy() -> None:
    rows = [
        {"url": "https://x.io/1", "title": "Same"},
        {"url": "https://x.org/1", "title": "Same"},
        {"url": "https://x.io/2", "title": ""},
        {"url": "https://x.org/2", "title": ""},
    ]
    assert [r["url"] for r in ground.distinct(rows)] == [
        "https://x.io/1",
        "https://x.io/2",
        "https://x.org/2",
    ]


def test_with_sites_lists_one_copy_of_a_mirrored_page() -> None:
    t = "Grokking Webhooks"
    docs = [
        refs.Doc(
            t, "https://www.designgurus.io/blog/grokking-webhooks", "expert", LONG
        ),
        refs.Doc(
            t, "https://www.designgurus.org/blog/grokking-webhooks", "expert", LONG
        ),
        refs.Doc(
            "Webhooks at Stripe", "https://stripe.com/blog/webhooks", "expert", LONG
        ),
    ]
    out = refs.distinct(docs)
    assert [d.url for d in out] == [docs[0].url, docs[2].url]


# ------------------------------------------------------------------ about
def _doc(title: str) -> refs.Doc:
    return refs.Doc(
        title,
        f"https://s.example/{len(title)}",
        "expert",
        f"{title}. library management members loans {LONG}",
    )


def test_learning_site_page_needs_two_core_words_in_its_title() -> None:
    c = "Design a library management system"
    icon = _doc("Create an infinite icon library by fine-tuning Stable Diffusion")
    lms = _doc("Library management system: classes and flows")
    assert refs.about(c, [icon, lms]) == [lms]


def test_one_word_core_still_needs_only_that_word() -> None:
    c = "Webhooks"
    page = refs.Doc(
        "Webhooks explained", "https://s.example/w", "expert", f"webhooks {LONG}"
    )
    assert refs.about(c, [page]) == [page]


# ------------------------------------------------------------------ label
def test_passage_label_drops_the_repeated_page_title() -> None:
    t = "Forward Deployed Engineer Interview Questions"
    assert refs.label(t, f"{t} > Discovery questions") == f"{t} > Discovery questions"
    assert refs.label(t, f"{t.upper()} > {t} > A > B") == f"{t} > A > B"
    assert refs.label(t, "") == t
    assert refs.label(t, "Intro") == f"{t} > Intro"
