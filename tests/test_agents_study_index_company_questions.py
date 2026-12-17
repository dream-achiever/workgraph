# SPDX-License-Identifier: Apache-2.0
"""Interview questions a company asked, from the website index, on the job
leads board (``study.index_company_questions``, ``GET /api/questions``).
Without an index the board shows no new section and serves what it did."""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from workgraph.agents.career.leads import board, serve
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.context import HubPaths
from workgraph.agents.study import index_company_questions as icq
from workgraph.agents.study import siteindex_store as store

AB = "https://www.ambitionbox.com/interviews/acme-interview-questions"
AB_TEXT = """# Acme Interview Questions
ASoftware Engineerwas asked

Q. How would you design a rate limiter for a public API?

Ans.
Use a token bucket ...read moreAnswered by AI
Add your answer

ASenior Security Engineerwas asked

Q. Describe your approach to real-time log analysis during an incident.

ATechnical Solutions Engineer 2was asked
Q1.\xa0Explain how traceroute uses ICMP messagesAdd your answer

Interview questions from similar companies
Q. What is the difference between TCP and UDP protocols?
"""
LC = "https://leetcode.com/discuss/post/123456/acme-sde-2-backend-onsite-abcd/"
LC_TEXT = """YOE: 4
# DSA round
**Q1.** Given an array of integers and an integer k, remove k elements from the ends.
Return maximum sum of integers that can be removed
Design a webcrawler which can crawl till depth \\'h\\'
Write heavy system .
Any tips for the final round, should I prepare system design?
How would you shard a counter that takes a million writes a second?
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    return HubPaths(home=tmp_path)


def _page(
    paths: HubPaths, host: str, url: str, title: str, text: str, kind: str = "post"
) -> None:
    with store.connect(paths, host) as con:
        store.save_page(
            con,
            {"url": url, "title": title, "kind": kind, "status": "ok",
             "headings": [title], "text": text},
        )  # fmt: skip
        con.commit()


def _seed(paths: HubPaths) -> None:
    _page(paths, "ambitionbox.com", AB, "Acme Interview Questions", AB_TEXT)
    _page(paths, "leetcode.com", LC, "Acme | SDE 2 | Backend onsite", LC_TEXT)
    _page(
        paths,
        "leetcode.com",
        "https://leetcode.com/discuss/topic/interview/acme/",
        "Acme interview posts",
        "Design a system that lists posts for you",
        "listing",
    )
    _page(paths, "leetcode.com", "https://leetcode.com/discuss/post/9/globex-sde/",
          "Globex SDE", "Design a parking lot with many floors please")  # fmt: skip
    _page(
        paths,
        "acme.com",
        "https://acme.com/blog/how-we-design",  # not an
        "Acme blog",
        "Design a blog post engine for many readers",
    )  # interview site


# ---------------------------------------------------------------- extraction
def test_questions_in_ambitionbox_keeps_roles_and_drops_chrome() -> None:
    got = icq.questions_in(AB_TEXT, "ambitionbox.com")
    assert got == [
        ("How would you design a rate limiter for a public API?", "Software Engineer"),
        ("Describe your approach to real-time log analysis during an incident.",
         "Senior Security Engineer"),
        ("Explain how traceroute uses ICMP messages", "Technical Solutions Engineer 2"),
    ]  # fmt: skip  # nothing after "similar companies"; "Add your answer" cut


def test_questions_in_a_post_keeps_tasks_not_fragments_or_reader_asks() -> None:
    got = [q for q, _ in icq.questions_in(LC_TEXT, "leetcode.com")]
    assert got == [
        "Given an array of integers and an integer k, remove k elements from the ends.",
        "Design a webcrawler which can crawl till depth 'h'",  # quote unescaped
        "How would you shard a counter that takes a million writes a second?",
    ]  # "Return ..." continuation, "Write heavy system .", the tips ask: out


def test_role_relation_by_family() -> None:
    backend = icq.families("Senior Software Engineer, Backend")
    assert backend == {"software", "backend"}
    assert icq.relation({"backend"}, "Software Engineer") == "role"  # software fits
    assert icq.relation(icq.families("Forward Deployed Engineer"),
                        "Technical Solutions Engineer 2") == "role"  # fmt: skip
    assert icq.relation(backend, "Senior Security Engineer") == "other"
    assert icq.relation(backend, "Acme interview") == "any"  # role not stated
    assert icq.relation(set(), "Software Engineer") == "any"


# ---------------------------------------------------------------- lookup
def test_for_company_this_role_first_then_unstated_then_others(
    paths: HubPaths,
) -> None:
    _seed(paths)
    got = icq.for_company(paths, "Acme", "Senior Backend Engineer")
    assert got["indexed"] is True
    fits = [(q["fit"], q["q"][:24]) for q in got["questions"]]
    assert fits == [
        ("role", "How would you design a r"),  # AmbitionBox: Software Engineer
        ("role", "Given an array of intege"),  # LeetCode page: SDE 2 Backend
        ("role", "Design a webcrawler whic"),
        ("role", "How would you shard a co"),
        ("other", "Describe your approach t"),
        ("other", "Explain how traceroute u"),
    ]  # no listing, no other company, no blog post
    assert {p["host"] for p in got["pages"]} == {"ambitionbox.com", "leetcode.com"}
    assert icq.cache_path(paths).is_file()


def test_for_company_is_cached_for_the_day(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(paths)
    first = icq.for_company(paths, "Acme", "Backend Engineer")

    def boom(*a: object) -> None:
        raise AssertionError("read the index again")

    monkeypatch.setattr(icq, "_pages", boom)
    assert icq.for_company(paths, "Acme", "Backend Engineer") == first


def test_meta_finds_pages_that_say_facebook(paths: HubPaths) -> None:
    _page(
        paths,
        "leetcode.com",
        "https://leetcode.com/discuss/post/7/facebook-e5/",
        "Facebook E5 onsite",
        "Design a news feed ranking service for friends",
    )
    got = icq.for_company(paths, "Meta", "Software Engineer")
    assert [q["q"] for q in got["questions"]] == [
        "Design a news feed ranking service for friends"]  # fmt: skip


def test_no_index_no_questions(paths: HubPaths) -> None:
    got = icq.for_company(paths, "Acme", "Backend Engineer")
    assert got["indexed"] is False and got["questions"] == [] and got["pages"] == []
    assert not icq.cache_path(paths).exists()


# ---------------------------------------------------------------- board
def _card(company: str = 'Acme "&" Co', on: bool = True) -> board.Card:
    lead = Lead(source="s", label="S", url="https://jobs.example/1",
                title="Backend <Engineer>", company=company, id="x1")  # fmt: skip
    return board.Card(lead, "2026-12-17", questions=on)


def test_card_has_the_section_only_with_an_index() -> None:
    html_on = board._card(_card(), [])
    assert '<details class="iq" data-company="Acme &quot;&amp;&quot; Co"' in html_on
    assert 'data-role="Backend &lt;Engineer&gt;"' in html_on
    assert "Interview questions at Acme" in html_on
    assert 'class="iq"' not in board._card(_card(on=False), [])  # as before
    assert 'class="iq"' not in board._card(_card(company=" "), [])


def test_board_marks_cards_only_when_the_index_is_on(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career.leads import config as lcfg

    cfg = lcfg.LeadsConfig()
    assert board.index_on(paths) is False  # empty home: no index
    monkeypatch.setattr(board, "index_on", lambda p: True)
    b = board.build(paths, cfg)
    assert all(c.questions for c in (*b.new, *b.earlier, *b.applied))
    js = board._JS  # a redraw keeps a loaded list and never opens another's
    assert "for(const k of ['fill','iq'])" in js
    assert "details[open]:not(.fill):not(.iq)" in js


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live(paths: HubPaths) -> Iterator[str]:
    port = _free_port()
    server = serve.make_server(paths, port)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def _get(url: str) -> tuple[int, dict[str, object]]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read())


def test_server_serves_questions_read_only(live: str, paths: HubPaths) -> None:
    _seed(paths)
    q = urllib.parse.urlencode({"company": "Acme", "role": "Backend Engineer"})
    code, data = _get(f"{live}/api/questions?{q}")
    assert code == 200 and data["company"] == "Acme"
    assert isinstance(data["questions"], list) and len(data["questions"]) == 6
    code, data = _get(f"{live}/api/questions?company=")
    assert code == 400 and "company" in str(data["error"])


# ---------------------------------------------------------------- index seeds
@pytest.fixture
def no_leads(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.study import siteindex_interview_exp as ie

    monkeypatch.setattr(ie, "_LEADS", frozenset())  # the process-wide set


def _leads_day(
    paths: HubPaths, day: str, rows: list[tuple[str, str]], new: list[str]
) -> None:
    from workgraph.agents.career.leads import config as lcfg
    from workgraph.agents.career.store import write_obj

    write_obj(
        lcfg.leads_dir(paths) / f"{day}.json",
        {"day": day, "new_ids": new,
         "leads": [{"id": i, "company": c, "title": "Backend Engineer"}
                   for i, c in rows]},
    )  # fmt: skip


def test_brand_of_a_lead_company() -> None:
    from workgraph.agents.study import siteindex_interview_exp as ie

    assert ie.brand("Okta, Inc.") == "okta"
    assert ie.brand("Scale AI") == "scale-ai"
    assert ie.brand("Box") == ""  # too short to name a company in a title
    assert ie.brand("Square") == ""  # an everyday word (AMBIGUOUS)
    assert ie.brand("Infosys Limited") == ""  # service company: never indexed
    assert ie.brand("Outsourced Pro Global") == ""  # staffing agency
    assert ie.brand("Stealth AI Agents Startup") == ""


def test_lead_companies_new_leads_and_applied_jobs(
    paths: HubPaths, no_leads: None
) -> None:
    from workgraph.agents.career import pipeline
    from workgraph.agents.study import siteindex_interview_exp as ie

    assert ie.lead_companies(paths) == []  # no leads: nothing, as before
    _leads_day(paths, "2026-12-16", [("a", "Okta"), ("b", "Kept Not New")], ["a"])
    _leads_day(paths, "2026-12-17", [("c", "Scale AI")], ["c"])
    data = pipeline.load(paths)
    data["jobs"].append({"lead": "z", "company": "Supabase", "stage": "applied"})
    pipeline.save(paths, data)
    assert ie.lead_companies(paths) == ["scale-ai", "okta", "supabase"]


def test_use_leads_puts_lead_companies_in_interview_scope(
    paths: HubPaths, no_leads: None
) -> None:
    from workgraph.agents.study import siteindex_interview_exp as ie

    url = "https://www.ambitionbox.com/interviews/okta-interview-questions"
    post = "https://leetcode.com/discuss/post/123456/okta-sde-2-onsite/"
    assert not ie.in_scope(url) and not ie.in_scope(post)  # before: out
    _leads_day(paths, "2026-12-17", [("a", "Okta"), ("b", "Scale AI")], ["a", "b"])
    assert ie.use_leads(paths) == {"okta", "scale-ai"}
    assert ie.in_scope(url) and ie.in_scope(post)
    assert ie.in_scope(
        "https://www.ambitionbox.com/interviews/scale-ai-interview-questions"
    )
    assert ie.lead_pack({"okta", "scale-ai"}) == [
        ("https://www.ambitionbox.com/interviews/okta-interview-questions", False),
        ("https://leetcode.com/discuss/topic/interview/okta/", False),
        ("https://www.ambitionbox.com/interviews/scale-ai-interview-questions", False),
    ]  # fmt: skip  # a two-word brand: no LeetCode title names it as one word


def test_crawl_adds_lead_seeds_only_to_planned_interview_sites(
    paths: HubPaths, no_leads: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_sources as sources

    _leads_day(paths, "2026-12-17", [("a", "Okta")], ["a"])
    row = sources._row(
        "https://www.ambitionbox.com/interviews/google-interview-questions",
        False,
        "pack",
    )
    monkeypatch.setattr(sources, "extra_sites", lambda p: [row])
    hosts = {s["host"]: s for s in crawl.candidates(paths, alive=False)}
    assert "https://www.ambitionbox.com/interviews/okta-interview-questions" in (
        hosts["ambitionbox.com"]["seeds"])  # fmt: skip
    assert "leetcode.com" not in hosts  # not planned: never added by a lead
