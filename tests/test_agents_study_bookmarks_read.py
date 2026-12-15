# SPDX-License-Identifier: Apache-2.0
"""``study bookmarks read``: site readers and the library they fill (§38)."""

from __future__ import annotations

import datetime as dt
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import bookmarks, bookmarks_read, sites
from workgraph.agents.study import bookmarks_readers as rd

DAY = dt.date(2026, 11, 27)
LONG = "<main><h1>T</h1>" + "<p>Consistent hashing spreads keys. </p>" * 40 + "</main>"


def http(code: int) -> urllib.error.HTTPError:
    err = urllib.error.HTTPError("u", code, "x", {}, None)  # type: ignore[arg-type]
    err.close()
    return err


def fake_get(pages: dict[str, Any]) -> Any:
    def get(url: str, private: dict[str, str] | None = None) -> bytes:
        got = pages.get(url)
        if isinstance(got, BaseException):
            raise got
        if got is None:
            raise http(404)
        return got.encode() if isinstance(got, str) else got

    return get


# ------------------------------------------------------------------ readers
def test_leetcode_problem_and_post(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def post(url: str, body: dict[str, Any], headers: dict[str, str]) -> bytes:
        calls.append(body)
        if "topic(id" in body["query"]:
            return json.dumps(
                {
                    "data": {
                        "topic": {
                            "title": "OS questions",
                            "post": {"content": "Q1\\nWhat is paging?" * 40},
                        }
                    }
                }
            ).encode()
        similar = json.dumps(
            [{"titleSlug": "3sum", "title": "3Sum", "difficulty": "Medium"}]
        )
        q = {
            "title": "Two Sum",
            "difficulty": "Easy",
            "isPaidOnly": False,
            "content": "<p>Given an array " + "x " * 80 + "</p>",
            "topicTags": [{"name": "Array"}],
            "similarQuestions": similar,
        }
        return json.dumps({"data": {"question": q}}).encode()

    monkeypatch.setattr(rd, "POST", post)
    p = rd.read("https://leetcode.com/problems/two-sum/", fake_get({}))
    assert p.title == "Two Sum" and p.meta["difficulty"] == "Easy"
    assert p.meta["tags"] == ["Array"] and p.meta["similar"][0]["slug"] == "3sum"
    post_page = rd.read(
        "https://leetcode.com/discuss/interview-question/operating-system/3816083/x",
        fake_get({}),
    )
    assert post_page.title == "OS questions" and "paging" in post_page.text
    assert calls[-1]["variables"] == {"id": 3816083}
    with pytest.raises(rd.ReadError) as err:
        rd.read("https://leetcode.com/studyplan/leetcode-75/", fake_get({}))
    assert err.value.reason == "skipped"


def test_gfg_practice_reads_the_page_data() -> None:
    data = {
        "props": {
            "pageProps": {
                "initialState": {
                    "problemData": {
                        "allData": {
                            "probData": {
                                "problem_name": "Longest",
                                "slug": "longest",
                                "difficulty": "Hard",
                                "problem_question": "<p>"
                                + "Find the longest substring. " * 10,
                                "tags": {
                                    "topic_tags": ["Strings"],
                                    "company_tags": ["Amazon"],
                                },
                            }
                        }
                    }
                }
            }
        }
    }
    raw = f'<script id="__NEXT_DATA__" type="x">{json.dumps(data)}</script>'
    url = "https://practice.geeksforgeeks.org/problems/longest/1"
    p = rd.read(url, fake_get({url: raw}))
    assert p.reader == "gfg-practice" and p.meta["companies"] == ["amazon"]
    assert p.meta["difficulty"] == "Hard" and p.meta["tags"] == ["Strings"]


def test_github_reads_readme_with_fallback_spellings() -> None:
    raw = f"{rd.RAW}/notes/cs/main/networks/readme.md"
    p = rd.read(
        "https://github.com/notes/cs/tree/main/networks",
        fake_get({raw: "# Layers\n" + "OSI model. " * 60}),
    )
    assert p.reader == "github" and p.title == "notes/cs/main/networks"
    blob = f"{rd.RAW}/a/b/master/src/X.java"
    assert (
        rd.read(
            "https://github.com/a/b/blob/master/src/X.java",
            fake_get({blob: "class X {}" * 50}),
        ).reader
        == "github"
    )


def test_stackexchange_question_and_answers() -> None:
    q = json.dumps(
        {
            "items": [
                {
                    "title": "Why &amp; how",
                    "body": "<p>" + "q " * 300,
                    "tags": ["java"],
                    "score": 3,
                }
            ]
        }
    )
    a = json.dumps(
        {"items": [{"body": "<p>Use X</p>", "score": 9, "is_accepted": True}]}
    )
    get = fake_get(
        {
            f"{rd.SE_API}/questions/42?site=stackoverflow&filter=withbody": q,
            f"{rd.SE_API}/questions/42/answers?site=stackoverflow&order=desc&sort=votes"
            f"&filter=withbody&pagesize={rd.SE_ANSWERS}": a,
        }
    )
    p = rd.read("https://stackoverflow.com/questions/42/why", get)
    assert p.title == "Why & how" and "Answer 1, score 9 (accepted)" in p.text


def test_workat_practice_reads_its_editorial_and_old_addresses_move() -> None:
    ed = "https://workat.tech/problem-solving/editorial/coin-change"
    p = rd.read(
        "https://workat.tech/problem-solving/practice/coin-change", fake_get({ed: LONG})
    )
    assert p.reader == "workat" and p.meta["editorial"] == ed
    old = "https://workat.tech/problem-solving/approach/cc/coin-change"
    assert rd.known_move(old) == ed
    moved = rd.read(old, fake_get({ed: LONG}))
    assert moved.meta["moved_to"] == ed


def test_google_doc_needs_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://docs.google.com/document/d/1abcdefghijklmnopqrstuvw/edit"
    out = (
        "https://docs.google.com/document/d/1abcdefghijklmnopqrstuvw/export?format=txt"
    )
    monkeypatch.setattr(rd, "GOOGLE_COOKIE", lambda: "")
    with pytest.raises(rd.ReadError) as err:
        rd.read(url, fake_get({out: http(401)}))
    assert err.value.reason == "signin"
    assert rd.read(url, fake_get({out: "notes " * 100})).reader == "google-doc"


def test_video_without_ytdlp_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rd.shutil, "which", lambda name: None)
    with pytest.raises(rd.ReadError) as err:
        rd.read("https://www.youtube.com/watch?v=x", fake_get({}))
    assert err.value.reason == "video"
    assert (
        rd._vtt_text("WEBVTT\n\n00:01 --> 00:02\nhello\nhello\nworld") == "hello world"
    )


def test_playlist_is_read_as_its_video_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """A playlist page took subtitles of every video, ran into the 2-min limit
    and was stored as `network` run after run (study.log, 2026-12-15)."""
    monkeypatch.setattr(rd.shutil, "which", lambda name: "/bin/yt-dlp")
    seen: list[list[str]] = []

    def out(cmd: list[str]) -> str:
        seen.append(cmd)
        return json.dumps({
            "title": "System design course", "description": "All lectures",
            "entries": [{"id": "a1", "title": "Consistent hashing", "url": ""},
                        {"id": "b2", "title": "Rate limiting",
                         "url": "https://www.youtube.com/watch?v=b2"}]
                       + [{"id": f"c{n}", "title": f"Lecture {n}: caching"}
                          for n in range(3, 13)]})  # fmt: skip

    monkeypatch.setattr(rd, "OUT", out)
    monkeypatch.setattr(rd, "RUN", lambda cmd, cwd: pytest.fail("subtitles fetched"))
    page = rd.read("https://www.youtube.com/playlist?list=PL1", fake_get({}))
    assert "--flat-playlist" in seen[0] and page.title == "System design course"
    assert "1. Consistent hashing (https://www.youtube.com/watch?v=a1)" in page.text
    assert "2. Rate limiting" in page.text and page.meta["videos"] == 12
    assert rd.is_playlist("https://www.youtube.com/playlist?list=PL1")
    assert not rd.is_playlist("https://www.youtube.com/watch?v=x&list=PL1")
    assert not rd.is_playlist("https://www.youtube.com/playlist")


def test_playlist_ytdlp_failure_is_a_read_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rd.shutil, "which", lambda name: "/bin/yt-dlp")
    monkeypatch.setattr(rd, "OUT", lambda cmd: "not json")
    with pytest.raises(rd.ReadError) as err:
        rd.read("https://www.youtube.com/playlist?list=PL1", fake_get({}))
    assert err.value.reason == "short"


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (http(404), "gone"),
        (http(403), "blocked"),
        (http(401), "signin"),
        (TimeoutError("slow"), "network"),
        ('<div id="root"></div><script>__NEXT_DATA__</script>', "scripts"),
        ("<main>Please sign in to continue</main>", "signin"),
        ("<main>tiny</main>", "short"),
    ],
)
def test_failure_reasons(page: Any, reason: str) -> None:
    url = "https://blog.dev/post/a-b"
    with pytest.raises(rd.ReadError) as err:
        rd.read(url, fake_get({url: page}))
    assert err.value.reason == reason


# --------------------------------------------------------------------- read
def _index(paths: HubPaths, rows: dict[str, dict[str, Any]]) -> None:
    items = {}
    for url, extra in rows.items():
        items[url] = {
            "title": extra.get("title", ""),
            "folders": extra.get("folders", []),
            "added": extra.get("added", "2026-01-01"),
            "position": 0,
            "host": bookmarks.host_of(url),
            **bookmarks.classify(url, extra.get("title", ""), extra.get("folders", [])),
        }
    bookmarks.save(paths, {"scanned": DAY.isoformat(), "items": items})


def test_read_saves_bookmarked_pages_and_remembers_failures(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    good = "https://blog.dev/guides/consistent-hashing-explained"
    bad = "https://blog.dev/guides/gone-page-old"
    mine = "https://blog.dev/guides/must-read"
    _index(paths, {good: {}, bad: {}, mine: {"folders": ["Must Do"]}})
    order = [u for u, _ in bookmarks_read.todo(paths, DAY)]
    assert order[0] == mine  # a "Must" folder comes first
    get = fake_get({good: LONG, mine: LONG, "https://blog.dev/robots.txt": ""})
    out = bookmarks_read.read(paths, get, today=DAY, pause=0, resolves=lambda h: True)
    assert out["ok"] == 2 and out["failed:gone"] == 1
    saved = json.loads(sites._file(paths, good).read_text())
    assert saved["bookmarked"] and saved["type"] == "tutorial" and saved["ladder"]
    assert "blog.dev" in bookmarks_read.bookmarked_hosts(paths)
    state = bookmarks_read.load(paths)["pages"][bad]
    assert state["reason"] == "gone" and state["retry"] > DAY.isoformat()
    assert bookmarks_read.todo(paths, DAY) == []  # nothing due again today
    assert bookmarks_read.summary(paths) == {
        "to_read": 3,
        "read": 2,
        "failed": {"gone": 1},
        "waiting": 0,
    }
    # the daily answers prefer what you bookmarked
    assert {p["url"] for p in sites.pages(paths)} == {good, mine}
    plain = {"title": "Consistent hashing", "text": "consistent hashing"}
    words = ["consistent", "hashing"]
    assert sites.score(words, {**plain, "bookmarked": True}) > sites.score(words, plain)


def test_a_gone_page_is_found_under_its_new_address(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    old = "https://blog.dev/old/raft-consensus-in-practice"
    new = "https://blog.dev/posts/raft-consensus-in-practice"
    _index(paths, {old: {}})
    sitemap = f"<urlset><url><loc>{new}</loc></url><url><loc>https://blog.dev/a</loc></url></urlset>"
    get = fake_get(
        {
            new: LONG,
            "https://blog.dev/robots.txt": "",
            "https://blog.dev/sitemap.xml": sitemap,
        }
    )
    bookmarks_read.read(paths, get, today=DAY, pause=0, resolves=lambda h: True)
    state = bookmarks_read.load(paths)["pages"][old]
    assert state["status"] == "ok" and state["moved_to"] == new
    assert bookmarks_read.moved_to(old, ["https://blog.dev/x/raft"]) == ""


def test_read_stops_when_offline(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _index(paths, {f"https://s{n}.dev/post/a-b": {} for n in range(4)})
    out = bookmarks_read.read(
        paths,
        fake_get({}),
        today=DAY,
        resolves=lambda h: False,
        online=lambda: False,
    )
    assert out == {"stopped": 1}


def test_dead_domains_first_in_the_list_do_not_stop_the_run(tmp_path: Path) -> None:
    """Two bookmarks on dead domains led the list (github.com.cnpmjs.org,
    javatpoint.com): every run said "offline" and read none of 3,682."""
    paths = HubPaths(tmp_path)
    dead1 = "https://dead-one.dev/guides/a-b"
    dead2 = "https://dead-two.dev/guides/a-b"
    good = "https://blog.dev/guides/consistent-hashing-explained"
    later = "https://dead-three.dev/guides/a-b"
    _index(
        paths,
        {
            dead1: {"folders": ["Must Do"]},
            dead2: {"folders": ["Must Do"]},
            good: {},
            later: {},
        },
    )
    get = fake_get({good: LONG, "https://blog.dev/robots.txt": ""})
    out = bookmarks_read.read(
        paths,
        get,
        today=DAY,
        pause=0,
        resolves=lambda h: h == "blog.dev",
        online=lambda: True,
    )
    assert "stopped" not in out and out["ok"] == 1 and out["failed:dns"] == 3
    state = bookmarks_read.load(paths)["pages"]
    assert state[dead1]["reason"] == "dns" and state[dead1]["retry"] > DAY.isoformat()
    assert [u for u, _ in bookmarks_read.todo(paths, DAY)] == []  # not first again


def test_a_dead_domain_after_a_live_one_is_set_aside_without_a_probe(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    good = "https://blog.dev/guides/consistent-hashing-explained"
    dead = "https://dead-one.dev/guides/a-b"
    _index(paths, {good: {"folders": ["Must Do"]}, dead: {}})
    probes: list[int] = []
    out = bookmarks_read.read(
        paths,
        fake_get({good: LONG, "https://blog.dev/robots.txt": ""}),
        today=DAY,
        pause=0,
        resolves=lambda h: h == "blog.dev",
        online=lambda: probes.append(1) or False,
    )
    assert out["ok"] == 1 and out["failed:dns"] == 1 and probes == []


def test_a_probe_that_says_no_just_after_wake_does_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real log, study tick 2026-12-09: "[15:37:36] bookmarks: offline; the
    rest wait for the next run", then at 15:38:55 the same run's probe said the
    internet worked. The default probe now asks again before saying offline."""
    from workgraph.agents.study import siteindex_outage as outage

    answers = iter([False, False, True])  # DNS back on the third ask
    monkeypatch.setattr(outage, "internet_up", lambda *a, **k: next(answers, True))
    monkeypatch.setattr("time.sleep", lambda s: None)
    paths = HubPaths(tmp_path)
    dead1 = "https://javatpoint.com/guides/a-b"
    dead2 = "https://dead-two.dev/guides/a-b"
    good = "https://blog.dev/guides/consistent-hashing-explained"
    _index(paths, {dead1: {}, dead2: {}, good: {}})
    logs: list[str] = []
    out = bookmarks_read.read(
        paths,
        fake_get({good: LONG, "https://blog.dev/robots.txt": ""}),
        log=logs.append,
        today=DAY,
        pause=0,
        resolves=lambda h: h == "blog.dev",
    )
    assert "stopped" not in out and out["ok"] == 1 and out["failed:dns"] == 2
    assert not any("offline" in m for m in logs)
