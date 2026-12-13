# SPDX-License-Identifier: Apache-2.0
"""The site doctor audits every goal page of every site daily and fixes
what it finds (siteindex_pageaudit)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_doctor as doctor
from workgraph.agents.study import siteindex_frontier as frontier
from workgraph.agents.study import siteindex_pageaudit as pa
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_refresh import VIA as REREAD

H = "blog.example.com"
B = f"https://{H}"
DAY = dt.date(2026, 12, 14)
LONG = "Paged attention stores the KV cache in fixed-size blocks. " * 20
EMOJI = "\\uD83D\\uDD25"  # an escaped fire emoji, as LeetCode's JSON holds it


def _page(con: Any, path: str, text: str, goal: float = 0.8, **kw: Any) -> str:
    url = f"{B}{path}"
    store.save_page(
        con,
        {"url": url, "title": path, "text": text, "status": "ok", "depth": 2,
         "fetched": "2026-12-01", "kind": "page"} | kw,
    )  # fmt: skip
    con.execute(
        "INSERT INTO page_goal(url, goal, content, hub, why) VALUES (?, 'g', ?, 0, '')",
        (url, goal),
    )
    return url


def _site(paths: HubPaths) -> dict[str, str]:
    with store.connect(paths, H) as con:
        u = {
            "good": _page(con, "/kv-cache", LONG),
            "thin": _page(con, "/problems/rate-limiter", "Get Pro Access Sign In"),
            "pdf": _page(con, "/paxos.pdf", "%PDF-1.4 " + "x" * 900),
            "nosearch": _page(con, "/raft", LONG),
            "untitled": _page(con, "/notes", "# Consistent hashing\n" + LONG, title=""),
            "emoji": _page(con, "/hot-take", f"Great post {EMOJI} " + LONG),
            "code": _page(con, "/go-tests", 'fmt.Println("a\\nb")\n' + LONG),
            "offgoal": _page(con, "/careers", "x", goal=0.2),
            "dup": _page(con, "/kv-cache-copy", "x"),
        }
        con.execute("DELETE FROM fts WHERE url=?", (u["nosearch"],))
        con.execute("UPDATE pages SET xcanon=? WHERE url=?", (u["good"], u["dup"]))
        con.execute(
            "UPDATE pages SET etag='abc', modified='m' WHERE url=?", (u["thin"],)
        )
    return u


def test_issues_are_precise() -> None:
    assert pa.issues_of(f"{B}/a", "T", LONG, True) == []
    assert pa.issues_of(f"{B}/a", "T", "short", True) == ["thin"]
    assert pa.issues_of(f"{B}/a", "", LONG, False) == ["search", "untitled"]
    assert pa.issues_of(f"{B}/a", "T", "%PDF-1.4 " + "x" * 900, True) == ["pdf"]
    assert pa.issues_of(f"{B}/a", "T", EMOJI + LONG, True) == ["escaped"]
    # a code sample's \n on a normal page is the post as written
    assert pa.issues_of(f"{B}/a", "T", "a\\nb\\nc\\nd\\ne\\nf " + LONG, True) == []
    # an empty page has nothing to put in search: only "thin"
    assert pa.issues_of(f"{B}/a", "T", "", False) == ["thin"]


def test_short_post_from_the_site_api_is_not_thin() -> None:
    url = "https://leetcode.com/discuss/post/6287118/stripe-staff-round/"
    assert pa.issues_of(url, "T", "A complete 170-character post.", True) == []
    lit = "line\\n" * 6
    assert pa.issues_of(url, "T", lit + LONG, True) == ["escaped"]
    assert "\\n" not in pa.unescape(url, lit)


def test_audit_fixes_offline_and_queues_rereads(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    with store.connect(paths, H) as con:
        got = pa.audit(con, DAY)
        assert got["pages"] == 7  # off-goal and duplicate pages are not goal pages
        assert got["fixed"] == {"search": 1, "untitled": 1, "escaped": 1}
        assert got["queued"] == {"thin": 1, "pdf": 1}
        q = dict(con.execute("SELECT url, via FROM queue").fetchall())
        assert q == {u["thin"]: REREAD, u["pdf"]: REREAD}
        prio = con.execute("SELECT prio FROM queue WHERE url=?", (u["thin"],))
        assert prio.fetchone()[0] == pa.PRIO
        # the whole page is asked for again, never a "not modified"
        row = store.page(con, u["thin"])
        assert row is not None and row["etag"] == "" and row["modified"] == ""
        assert con.execute("SELECT 1 FROM fts WHERE url=?", (u["nosearch"],)).fetchone()
        title = con.execute("SELECT title FROM pages WHERE url=?", (u["untitled"],))
        assert title.fetchone()[0] == "Consistent hashing"
        text = con.execute("SELECT text FROM pages WHERE url=?", (u["emoji"],))
        assert text.fetchone()[0].startswith("Great post \U0001f525 ")
        hit = con.execute("SELECT url FROM fts WHERE fts MATCH 'hashing'").fetchall()
        assert u["untitled"] in [r[0] for r in hit]
        code = con.execute("SELECT text FROM pages WHERE url=?", (u["code"],))
        assert code.fetchone()[0].startswith('fmt.Println("a\\nb")')
        assert pa.waiting(con)
        # a second audit the same day changes nothing more
        again = pa.audit(con, DAY)
        assert again["fixed"] == {} and again["queued"] == {}
        assert again["waiting"] == 2


def test_still_wrong_after_max_tries_is_listed_and_retried_weekly(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    day = DAY
    got: dict[str, Any] = {}
    with store.connect(paths, H) as con:
        for _ in range(pa.MAX_TRIES):
            got = pa.audit(con, day)
            con.execute("DELETE FROM queue")  # the crawl read it: still thin
            day += dt.timedelta(days=1)
        wrong = {w["url"]: w for w in got["wrong"]}
        assert set(wrong) == {u["thin"], u["pdf"]}
        assert wrong[u["thin"]]["cause"] == "script"
        assert wrong[u["pdf"]]["cause"] == "pdf"
        assert pa.audit(con, day)["queued"] == {}  # not every day any more
        later = pa.audit(con, day + dt.timedelta(days=pa.RETRY_DAYS))
        assert later["queued"] == {"thin": 1, "pdf": 1}
        assert len(later["wrong"]) == 2  # listed until it heals


def test_healed_pages_are_counted(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    with store.connect(paths, H) as con:
        pa.audit(con, DAY)
        con.execute("DELETE FROM queue")
        healed = "Token bucket rate limiters refill at a fixed rate. " * 20
        con.execute("UPDATE pages SET text=? WHERE url=?", (healed, u["thin"]))
        got = pa.audit(con, DAY + dt.timedelta(days=1))
    assert got["healed"] == 1 and got["open"] == 1  # the PDF is still raw


def test_site_scored_for_an_older_goal_is_scored_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths)
    calls: list[int] = []
    monkeypatch.setattr(frontier, "rescore", lambda con, g, sem=None: calls.append(1))
    with store.connect(paths, H) as con:
        store.set_meta(con, "goal_ver", "old")
        assert pa.realign(con, ["goal"], "new", None)
        store.set_meta(con, "goal_ver", "new")
        assert not pa.realign(con, ["goal"], "new", None)
        assert not pa.realign(con, [], "", None)  # no goals: the classic crawl
        con.execute("DELETE FROM meta WHERE key='goal_ver'")
        assert not pa.realign(con, ["goal"], "new", None)  # its goal crawl scores it
    assert calls == [1]


def test_run_covers_every_site_and_names_the_ones_it_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths)
    with store.connect(paths, "other.example.org") as con:
        _page(con, "/x", LONG)
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    got = pa.run(paths, SimpleNamespace(), DAY, lambda m: None)
    assert got["sites"] == 2 and got["audited"] == 2 and got["failed"] == []
    assert got["pages"] == 8
    text = "\n".join(pa.lines(got))
    assert "audited 8 goal pages on 2 of 2 sites (100%)" in text
    assert "fixed now: " in text and "queued to be read again now" in text


def test_planner_visits_a_site_with_audit_rereads_first(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _site(paths)
    with store.connect(paths, H) as con:
        store.set_meta(con, "last_run", {"day": DAY.isoformat()})
        assert not planner._stale(con, DAY)
        pa.audit(con, DAY)
        assert planner._stale(con, DAY)


def test_doctor_runs_the_audit_once_a_day_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    monkeypatch.setattr(frontier, "for_run", lambda paths, cfg, today=None: [])
    cfg = SimpleNamespace(site_goal_semantic=True, models={})
    no_model = lambda paths, m: (None, "", "outside the model hours")  # noqa: E731
    logs: list[str] = []
    state = doctor.run(paths, cfg, DAY, logs.append, embedder=no_model)
    assert state["page_audit"]["pages"] == 7
    saved = json.loads((doctor.folder(paths) / "page_audit.json").read_text())
    assert saved["day"] == DAY.isoformat() and saved["queued"] == {"thin": 1, "pdf": 1}
    report = (doctor.folder(paths) / "latest.md").read_text()
    assert "## Goal pages audit (every page that fits your goal)" in report
    assert "audited 7 goal pages on 1 of 1 sites (100%)" in report
    assert any(m.startswith("goal page audit: 7 goal pages") for m in logs)
    # nothing removed: every page keeps its status
    with store.connect(paths, H) as con:
        st = dict(con.execute("SELECT url, status FROM pages").fetchall())
    assert set(st.values()) == {"ok"} and u["thin"] in st


# ---------------------------------------------------------- 2026-12-13 (2)
WALL = "Member-only story\n\n# Dual boot is dead\n\nI used to have a laptop. " * 3


def test_new_issues_are_precise() -> None:
    url = f"{B}/a"
    ent = "if a &gt; b &amp;&amp; c: pass\n" + LONG
    assert pa.issues_of(url, "T", ent, True) == ["entities"]
    # a post about HTML escaping shows entities on purpose
    about = "HTML entities like &amp; and &lt; stop XSS. " + LONG
    assert pa.issues_of(url, "T", about, True) == []
    assert pa.issues_of(url, "T", "one &amp; only " + LONG, True) == []
    assert pa.issues_of(url, "T", "Itâ€™s " + LONG, True) == ["mojibake"]
    # a times sign then a dash, a real e-acute: never mojibake
    assert pa.issues_of(url, "T", "2×–3× café " + LONG, True) == []  # noqa: RUF001
    assert pa.issues_of(url, "T", WALL + "x" * 300, True) == ["wall"]
    # the whole post with a wall line further down is the post
    assert pa.issues_of(url, "T", LONG * 3 + "Member-only story", True) == []
    assert pa.issues_of(url, "404 Page Not Found | Okta", LONG, True) == ["error"]
    # a problem numbered 404 is a real page
    assert pa.issues_of(url, "404. In-Memory File System", LONG, True) == []


def test_entities_and_mojibake_are_fixed_in_text_and_title(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        u = _page(
            con,
            "/rust",
            "fn f(a: &amp;str) -&gt; bool\nItâ€™s fine. " + LONG,
            title="Rust &amp; Itâ€™s",
        )
        got = pa.audit(con, DAY)
        assert got["fixed"] == {"entities": 1, "mojibake": 1}
        title, text = con.execute(
            "SELECT title, text FROM pages WHERE url=?", (u,)
        ).fetchone()
        assert title == "Rust & It’s"  # noqa: RUF001
        assert text.startswith("fn f(a: &str) -> bool\nIt’s fine.")  # noqa: RUF001
        hit = con.execute("SELECT url FROM fts WHERE fts MATCH 'fine'").fetchall()
        assert [r[0] for r in hit] == [u]  # search holds the fixed text
        assert pa.audit(con, DAY)["fixed"] == {}


def test_wall_and_error_pages_are_read_again_and_listed_with_their_cause(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    day = DAY
    got: dict[str, Any] = {}
    with store.connect(paths, H) as con:
        wall = _page(con, "/p/migrations", WALL + "x" * 300)
        err = _page(con, "/blog/x/developer.okta.com", LONG, title="404 Page Not Found")
        for _ in range(pa.MAX_TRIES):
            got = pa.audit(con, day)
            con.execute("DELETE FROM queue")
            day += dt.timedelta(days=1)
        wrong = {w["url"]: w["cause"] for w in got["wrong"]}
        assert wrong == {wall: "paid", err: "broken"}
    text = "\n".join(pa.lines(pa.run(paths, None, day, lambda m: None)))
    assert "a paid or members-only post" in text
    assert "the link is likely broken" in text


def test_a_reread_refused_with_404_replaces_a_stored_error_page() -> None:
    from workgraph.agents.study import siteindex_refresh as refresh

    q = {"via": REREAD}
    good = {"status": "ok", "title": "Paged attention"}
    bad = {"status": "ok", "title": "404 Page Not Found | Okta Developer"}
    assert refresh.keeps_copy(q, good)  # type: ignore[arg-type]
    assert not refresh.keeps_copy(q, bad)  # type: ignore[arg-type]
    assert not refresh.keeps_copy({"via": "link"}, good)  # type: ignore[arg-type]


def test_completeness_counts_found_goal_links_not_read_yet(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    u = _site(paths)
    with store.connect(paths, H) as con:
        store.enqueue(con, f"{B}/new-goal-post", 2, 0.9, "link")
        store.enqueue(con, f"{B}/careers/2", 2, 0.2, "link")  # predicted off-goal
        store.enqueue(con, u["good"], 2, 2.0, REREAD)  # indexed: a re-read
    got = pa.run(paths, SimpleNamespace(site_pages_per_day=2000), DAY, lambda m: None)
    assert got["unread"] == 1
    assert got["complete"] == {H: {"indexed": 7, "unread": 1, "pct": 87.5}}
    text = "\n".join(pa.lines(got))
    assert "complete: 87.5% of known goal pages indexed" in text
    assert "0 of 1 sites have every goal page they found indexed" in text
    assert "not read yet: 1, about 1 days at 2000 pages a day" in text
    assert f"  - {H}: 87.5% (7 indexed, 1 to read)" in text
    assert pa.complete_pct(0, 0) == 100.0


def _goal_site(paths: HubPaths, host: str, indexed: int, unread: int) -> None:
    with store.connect(paths, host) as con:
        for i in range(indexed):
            url = f"https://{host}/post-{i}"
            store.save_page(
                con,
                {"url": url, "title": "t", "text": LONG, "status": "ok", "depth": 1,
                 "fetched": "2026-12-01", "kind": "page"},
            )  # fmt: skip
            con.execute(
                "INSERT INTO page_goal(url, goal, content, hub, why) "
                "VALUES (?, 'g', 0.9, 0, '')",
                (url,),
            )
        for i in range(unread):
            store.enqueue(con, f"https://{host}/new-{i}", 2, 0.9, "link")
        store.set_meta(con, "last_run", {"day": DAY.isoformat()})


def test_planner_visits_the_least_complete_sites_first(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    _goal_site(paths, "full.example.com", 4, 0)  # 100%
    _goal_site(paths, "most.example.com", 9, 1)  # 90%
    _goal_site(paths, "least.example.com", 1, 9)  # 10%
    with store.connect(paths, "most.example.com") as con:
        assert pa.completeness(con) == 90.0
    sites: list[dict[str, Any]] = [
        {"host": "full.example.com"},
        {"host": "most.example.com"},
        {"host": "least.example.com"},
        {"host": "new.example.com"},  # never indexed: keeps its value place
        {"host": "daily.example.com", "daily": True},
    ]
    got = planner.order(paths, sites, {"g": 1.0}, today=DAY)
    hosts = [s["host"] for s in got]
    assert hosts[0] == "daily.example.com"  # daily sites still go first
    indexed = [h for h in hosts if h.split(".")[0] in ("full", "most", "least")]
    assert indexed == ["least.example.com", "most.example.com", "full.example.com"]
    done = {s["host"]: s["complete"] for s in got}
    assert done["new.example.com"] is None
    assert [done[h] for h in indexed] == [10.0, 90.0, 100.0]
    # the new site keeps the slot its value gave it before this ordering
    before = sorted((dict(s) for s in got[1:]), key=lambda s: -s["plan_value"])
    new_at = [s["host"] for s in before].index("new.example.com") + 1
    assert hosts[new_at] == "new.example.com"
    # a site with audit re-reads waiting still goes before the incomplete ones
    with store.connect(paths, "full.example.com") as con:
        store.set_meta(con, pa.META, {"https://full.example.com/post-0": {}})
        store.enqueue(con, "https://full.example.com/post-0", 1, pa.PRIO, REREAD)
    got = planner.order(paths, [dict(s) for s in sites], {"g": 1.0}, today=DAY)
    assert [s["host"] for s in got][:2] == ["daily.example.com", "full.example.com"]


PAID = "## Keep reading with a 7-day free trial\n\nSubscribe to keep reading."
SHELL = "Accessing Utils File and Helper Functions. Open the notebook menu. " * 8


def test_shared_text_paid_tail_and_site_title_are_precise() -> None:
    url = f"{B}/p/kubernetes-architecture"
    # a paid post cut at its end is a preview however long the preview is
    assert pa.issues_of(url, "T", LONG * 4 + PAID, True) == ["wall"]
    top = "This post is for paid subscribers " + LONG
    assert pa.issues_of(url, "T", top, True) == ["wall"]
    # a post that only mentions paid plans further in is the whole post
    mid = LONG * 4 + "Keep reading with a 7-day free trial. " + LONG * 4
    assert pa.issues_of(url, "T", mid, True) == []
    assert pa.issues_of(url, "T", LONG, True, shared=True) == ["shared"]
    assert pa.issues_of(url, "T", "short", True, shared=True) == ["thin"]
    assert pa.issues_of(url, "Site", LONG, True, sitetitle=True) == ["sitetitle"]
    assert pa.issues_of(url, "", LONG, True, sitetitle=True) == ["untitled"]


def test_better_title_names_the_page_not_the_site() -> None:
    heads = json.dumps(["System Design Interview", "Design A Web Crawler", "Step 1"])
    url = "https://bytebytego.com/courses/system-design-interview/design-a-web-crawler"
    assert pa.better_title(url, heads, LONG) == "Design A Web Crawler"
    medium = "https://medium.com/pub/ray-batch-inference-part-3-4faeb652e385"
    heads = json.dumps(["Pinterest Engineering Blog", "Ray Batch Inference (Part 3)"])
    assert pa.better_title(medium, heads, LONG) == "Ray Batch Inference (Part 3)"
    lesson = "https://neetcode.io/courses/advanced-algorithms/0"
    assert pa.better_title(lesson, "[]", "# Kadane's Algorithm\n" + LONG) == (
        "Kadane's Algorithm"
    )
    # a course index opens with its first lesson: not that lesson's name
    index = "https://neetcode.io/courses/advanced-algorithms"
    assert pa.better_title(index, "[]", "# Kadane's Algorithm\n" + LONG) == ""
    # a nav list of every chapter names no one page
    nav = json.dumps(["Caching", "CDNs", "Proxies"])
    assert pa.better_title("https://x.io/c/system-design/12", nav, LONG) == ""
    # the title is one of the page's own headings: it is the page's name
    docs = json.dumps(["Travis CI", "Overview"])
    url = "https://docs.semaphoreci.com/getting-started/migration/travis"
    assert not pa.site_titled(url, "Travis CI | Semaphore", docs, LONG)
    # a home page is rightly named after its site
    assert not pa.site_titled("https://praxistao.com/", "Praxis", "[]", "# Hi\n" + LONG)


def test_audit_reads_shared_text_again_and_renames_site_titled_pages(
    tmp_path: Path,
) -> None:
    paths = HubPaths(home=tmp_path)
    with store.connect(paths, H) as con:
        shells = [_page(con, f"/lesson/{i}", SHELL) for i in range(pa.SHARED_MIN)]
        named = [
            _page(con, f"/courses/{slug}", f"Intro to {slug}. " + LONG, title="Site",
                  headings=["Course", slug.replace("-", " ").title()])
            for slug in ("design-a-web-crawler", "design-a-chat-system",
                         "design-a-rate-limiter")
        ]  # fmt: skip
        paid = _page(con, "/p/dns", LONG * 4 + PAID)
        got = pa.audit(con, DAY)
        assert got["queued"] == {"shared": pa.SHARED_MIN, "wall": 1}
        assert got["fixed"] == {"sitetitle": 3}
        q = {r[0] for r in con.execute("SELECT url FROM queue")}
        assert q == {*shells, paid}
        titles = [
            con.execute("SELECT title FROM pages WHERE url=?", (u,)).fetchone()[0]
            for u in named
        ]
        assert titles == ["Design A Web Crawler", "Design A Chat System",
                          "Design A Rate Limiter"]  # fmt: skip
        hit = con.execute("SELECT url FROM fts WHERE fts MATCH 'crawler'").fetchall()
        assert named[0] in [r[0] for r in hit]
        # renamed pages no longer share a title: nothing more to fix
        assert pa.audit(con, DAY)["fixed"] == {}
        for _ in range(pa.MAX_TRIES):
            con.execute("DELETE FROM queue")
            got = pa.audit(con, DAY + dt.timedelta(days=1 + _))
        causes = {w["url"]: w["cause"] for w in got["wrong"]}
        assert causes == {**dict.fromkeys(shells, "shared"), paid: "paid"}
    assert "sign in, render it" in pa.causes()["shared"]
