# SPDX-License-Identifier: Apache-2.0
"""Career coding (ADR-0088): AtCoder, "why it failed" notes, study deck cards."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_career_coding import NOW, _fake_site, jar
from workgraph.agents import HubPaths
from workgraph.agents.career import cli_coding
from workgraph.agents.career.coding import explain, net, report, sync
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.career.coding.atcoder import AtCoder, difficulty
from workgraph.agents.career.coding.leetcode import LeetCode, plain_text
from workgraph.agents.career.coding.net import Client
from workgraph.agents.study import srs
from workgraph.agents.study.config import study_dir

DAY = 86400
TODAY = dt.date(2027, 1, 15)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def client(fake: Any) -> Client:
    return Client(fake, pace_s=0, sleep=lambda s: None)


# --------------------------------------------------------------------- AtCoder
class FakeAtCoder:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows  # oldest first
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        self.urls.append(url)
        self.headers.append(headers)
        if url.endswith("problems.json"):
            return [
                {"id": "abc300_a", "contest_id": "abc300", "title": "A. N-choice"},
                {"id": "abc300_d", "contest_id": "abc300", "title": "D. AABCC"},
                {"id": "other_z", "contest_id": "other", "title": "Z"},
            ]
        if url.endswith("problem-models.json"):
            return {"abc300_a": {"difficulty": -900}, "abc300_d": {"difficulty": 1250}}
        since = int(url.rpartition("from_second=")[2])
        return [r for r in self.rows if r["epoch_second"] >= since][:500]


def ac_row(sid: int, pid: str, result: str, ts: int) -> dict[str, Any]:
    return {
        "id": sid,
        "epoch_second": ts,
        "problem_id": pid,
        "contest_id": pid.split("_")[0],
        "language": "Python (CPython 3.11)",
        "result": result,
        "execution_time": 12,
    }


def test_atcoder_maps_verdicts_skips_judging_and_pages() -> None:
    rows = [ac_row(i, "abc300_d", "WA", 1000 + i) for i in range(500)]
    rows += [ac_row(900, "abc300_d", "AC", 3000), ac_row(901, "abc300_a", "WJ", 3001)]
    fake = FakeAtCoder(rows)
    got = AtCoder(client(fake), "me").submissions(set(), 0)
    assert len(got) == 501 and got[-1]["status"] == "AC"  # WJ left out
    assert sum("from_second=" in u for u in fake.urls) == 2  # a full page, then more
    assert all(h.get("Accept-Encoding") == "gzip" for h in fake.headers)
    cat = AtCoder(client(fake), "me").catalog({"abc300_a", "abc300_d"})
    assert set(cat) == {"abc300_a", "abc300_d"}
    assert cat["abc300_a"]["difficulty"] == "Easy"
    assert cat["abc300_d"]["difficulty"] == "Medium"
    assert difficulty(None) == "" and difficulty(2400) == "Hard"


def test_sync_with_atcoder_only(paths: HubPaths) -> None:
    fake = FakeAtCoder(
        [
            ac_row(1, "abc300_d", "WA", NOW - 3 * DAY),
            ac_row(2, "abc300_d", "AC", NOW - 3 * DAY + 600),
        ]
    )
    cfg = cstore.CodingConfig(leetcode=False, atcoder_user="me")
    res = sync.run(paths, cfg, transport=fake, pace_s=0, now=NOW)
    assert res.new == {"atcoder": 2} and res.mode == "weekly"
    subs = cstore.load(paths, "atcoder", "submissions")["items"]
    assert subs["1"]["title"] == "D. AABCC"
    text = res.report.read_text() if res.report else ""
    assert "Solved **1**" in text and "from 2 submissions" in text
    # the next sync asks only from the newest known second; nothing new
    res = sync.run(paths, cfg, force=True, transport=fake, pace_s=0, now=NOW)
    assert res.new == {"atcoder": 0}
    assert "from_second=" + str(NOW - 3 * DAY + 600) in fake.urls[-1]


def test_transport_reads_gzip(monkeypatch: pytest.MonkeyPatch) -> None:
    class Resp:
        def __init__(self) -> None:
            self.headers = {"Content-Encoding": "gzip"}

        def read(self) -> bytes:
            return gzip.compress(b'{"ok": 1}')

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(net.urllib.request, "urlopen", lambda req, timeout: Resp())
    assert net.urllib_transport("https://x.test/a", None, {}) == {"ok": 1}


# ------------------------------------------------------------- LeetCode code
def test_leetcode_code_and_statement_as_text() -> None:
    fake = _fake_site()
    fake.code["7"] = "def f(): pass"
    got = LeetCode(client(fake), {"LEETCODE_SESSION": "s"}).code("7")
    assert got == {"code": "def f(): pass", "lang": "python3", "statement": "Sum < k"}
    assert plain_text("<p>a</p><p>b&amp;c</p>") == "a\nb&c"


def test_sync_fetches_code_of_failed_then_accepted_pairs(paths: HubPaths) -> None:
    fake = _fake_site()
    res = sync.run(
        paths, cstore.CodingConfig(), transport=fake, cookie_fn=jar, pace_s=0, now=NOW
    )
    assert res.synced
    doc = cstore.load(paths, "leetcode", "code")
    pairs = explain.pairs(
        list(cstore.load(paths, "leetcode", "submissions")["items"].values()), set()
    )
    want = {s["id"] for p in pairs for s in (p.failed, p.accepted)}
    assert want and want <= set(doc["items"])
    assert doc["statements"]  # one statement per problem
    # a second sync fetches nothing again
    fake.calls.clear()
    sync._code_pairs(
        paths,
        cstore.CodingConfig(),
        LeetCode(client(fake)),
        cstore.load(paths, "leetcode", "submissions")["items"],
        lambda m: None,
    )
    assert not any("code" in c for c in fake.calls)


def test_code_budget_limits_requests(paths: HubPaths) -> None:
    fake = _fake_site()
    cfg = cstore.CodingConfig(code_per_sync=1)
    sync.run(paths, cfg, transport=fake, cookie_fn=jar, pace_s=0, now=NOW)
    assert len(cstore.load(paths, "leetcode", "code")["items"]) == 1


# ---------------------------------------------------------------------- pairs
def s(sid: str, slug: str, status: str, ts: int, site: str = "leetcode") -> Any:
    return {
        "id": sid,
        "slug": slug,
        "title": slug,
        "status": status,
        "ts": ts,
        "site": site,
    }


def test_pairs_take_the_last_failure_before_the_first_later_accept() -> None:
    subs = [
        s("1", "a", "WA", 10),
        s("2", "a", "TLE", 20),
        s("3", "a", "AC", 30),
        s("4", "a", "AC", 40),
        s("5", "b", "AC", 5),  # first try: nothing to explain
        s("6", "c", "WA", 50),  # never solved: no pair
        s("7", "d", "WA", 60, "codeforces"),
        s("8", "d", "AC", 70, "codeforces"),  # no code from Codeforces
        s("9", "e", "RE", 80),
        s("10", "e", "AC", 90),
    ]
    got = explain.pairs(subs, set())
    assert [(p.slug, p.failed["id"], p.accepted["id"]) for p in got] == [
        ("e", "9", "10"),
        ("a", "2", "3"),
    ]
    assert [p.slug for p in explain.pairs(subs, {"leetcode:e"})] == ["a"]


# ------------------------------------------------------------------ the notes
GOOD = {
    "why_failed": "The loop stopped at n-1, so the last element was never compared.",
    "fix": "The accepted code loops to n.",
    "lesson": "Check the last index of every loop bound.",
    "question": "How do you check a loop bound for an off-by-one mistake?",
    "answer": "Trace the first and last iteration with a two-element input.",
}


class FakeChat:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = replies
        self.prompts: list[str] = []

    def __call__(self, model: str, system: str, user: str, tokens: int) -> str:
        self.prompts.append(user)
        r = self.replies.pop(0) if self.replies else GOOD
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, str) else json.dumps(r)


def _seed(paths: HubPaths) -> None:
    items = {
        x["id"]: x
        for x in [
            s("1", "two-sum", "WA", NOW - 100),
            s("2", "two-sum", "AC", NOW - 50),
            s("3", "lru", "TLE", NOW - 40),
            s("4", "lru", "AC", NOW - 30),
        ]
    }
    cstore.save(paths, "leetcode", "submissions", {"items": items})
    code = {
        "1": {"code": "for i in range(n-1):\n  x", "lang": "python3"},
        "2": {"code": "for i in range(n):\n  x", "lang": "python3"},
        "3": {"code": "list.remove(k)", "lang": "python3"},
        "4": {"code": "OrderedDict.move_to_end(k)", "lang": "python3"},
    }
    cstore.save(
        paths,
        "leetcode",
        "code",
        {"items": code, "statements": {"two-sum": "Find two numbers."}},
    )
    cstore.save(
        paths,
        "leetcode",
        "details",
        {"items": {"1": {"testcase": "[3,3]\n6", "expected": "[0,1]", "output": "[]"}}},
    )


def test_notes_from_a_diff_become_study_cards(paths: HubPaths) -> None:
    _seed(paths)
    study_dir(paths).mkdir(parents=True)  # study is set up
    chat = FakeChat([GOOD, GOOD])
    made = explain.run(paths, chat, "m:1", 5, today=TODAY)
    assert [n["title"] for n in made] == ["lru", "two-sum"]  # newest solve first
    p = chat.prompts[1]
    assert "-for i in range(n-1):" in p and "+for i in range(n):" in p
    assert "Failing test:\n[3,3]" in p and "Find two numbers." in p
    notes = cstore.load_notes(paths)
    assert notes["leetcode:two-sum"]["n"] == 2 and notes["leetcode:lru"]["n"] == 1
    assert notes["leetcode:lru"]["model"] == "m:1"
    # the deck is in the study folder and every card is in spaced review
    deck = json.loads(explain.deck_path(paths).read_text())
    assert len(deck["questions"]) == 2
    data = srs.load(paths)
    keys = {f"{explain.DECK_KEY}#1", f"{explain.DECK_KEY}#2"}
    assert keys <= set(data["items"])
    packs = study_dir(paths) / "packs"
    q = srs.question(packs, f"{explain.DECK_KEY}#2")
    assert q and q["q"]["q"] == GOOD["question"] and q["from_day"] == "2027-01-15"
    assert "two-sum" in q["q"]["answer_md"] and q["q"]["tldr"] == GOOD["lesson"]
    due = srs.due_reviewable(packs, data, TODAY + dt.timedelta(days=1), 5)
    assert {d["key"] for d in due} == keys
    # nothing left to explain; the report shows the notes
    assert explain.ready(paths) == []
    text = report.render(report.analyse(paths, NOW), cstore.CodingConfig(), {}, NOW)
    assert "## Why it failed" in text and GOOD["lesson"] in text


def test_bad_replies_are_retried_then_skipped(paths: HubPaths) -> None:
    _seed(paths)
    chat = FakeChat(["not json", "still not", {"why_failed": "x"}, "no", "no"])
    assert explain.run(paths, chat, "m", 1, today=TODAY) == []
    tries = cstore.load_state(paths)["note_tries"]
    assert tries == {"leetcode:lru": 1}
    explain.run(paths, FakeChat([{"why_failed": ""}]), "m", 1, today=TODAY)
    assert [p.key for p in explain.ready(paths)] == ["leetcode:two-sum"]  # lru gave up
    # study not set up: notes kept, no deck written
    assert len(explain.run(paths, FakeChat([GOOD]), "m", 1, today=TODAY)) == 1
    assert not explain.deck_path(paths).exists()


def test_outside_model_hours_stops_the_batch(paths: HubPaths) -> None:
    from workgraph.agents.localmodels.backend import OutsideModelHours

    _seed(paths)
    chat = FakeChat([OutsideModelHours("outside model hours (09:00-17:30 mon-fri)")])
    assert explain.run(paths, chat, "m", 5, today=TODAY) == []
    assert len(chat.prompts) == 1  # the second problem was not tried
    assert not cstore.load_state(paths).get("note_tries")


def test_long_fields_are_capped() -> None:
    long = {**GOOD, "lesson": "word " * 200}
    got = explain._clean(long)
    assert got and len(got["lesson"]) <= explain.FIELDS["lesson"]


# ------------------------------------------------------------------------ CLI
def _ns(**kw: Any) -> argparse.Namespace:
    return argparse.Namespace(coding_command="explain", scheduled=False, n=None, **kw)


def test_cli_explain_outside_hours_waits(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from workgraph.agents.localmodels import hours

    _seed(paths)
    monkeypatch.setattr(hours, "closed_reason", lambda p: "outside model hours")
    monkeypatch.setenv(hours.BACKGROUND_ENV, "0")  # restored after the test
    args = _ns()
    args.scheduled = True
    assert cli_coding.cmd_coding(args, paths) == 0
    assert "notes wait" in capsys.readouterr().out
    assert cstore.load_notes(paths) == {}


def test_cli_explain_writes_notes_and_counts_the_day(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from workgraph.agents.career import cli as career_cli

    _seed(paths)
    monkeypatch.setenv("WORKGRAPH_BACKGROUND", "0")  # restored after the test
    monkeypatch.setattr(
        career_cli, "try_models", lambda p, c: (FakeChat([]), "w:1", [])
    )
    cfg = cstore.CodingConfig(notes_per_day=1)
    cstore.save_config(paths, cfg)
    args = _ns()
    args.scheduled = True
    monkeypatch.setattr(
        "workgraph.agents.localmodels.hours.closed_reason", lambda p: ""
    )
    assert cli_coding.cmd_coding(args, paths, object()) == 0
    assert len(cstore.load_notes(paths)) == 1
    # the day's quota is used: a second scheduled run writes nothing
    assert cli_coding.cmd_coding(args, paths, object()) == 0
    assert len(cstore.load_notes(paths)) == 1
    assert "no notes due today" in capsys.readouterr().out
    # the developer can ask for more by hand
    assert cli_coding.cmd_coding(_ns(), paths, object()) == 0
    assert len(cstore.load_notes(paths)) == 2
    assert cli_coding.cmd_coding(argparse.Namespace(coding_command="notes"), paths) == 0
    assert "Remember:" in capsys.readouterr().out


def test_cli_config_atcoder_and_notes(paths: HubPaths, capsys: Any) -> None:
    args = argparse.Namespace(
        coding_command="config",
        profile=None,
        leetcode=None,
        codeforces=None,
        atcoder="me",
        notes_per_day=0,
        weekly_days=None,
        monthly_days=None,
        active_days=None,
        at=None,
    )
    assert cli_coding.cmd_coding(args, paths) == 0
    cfg = cstore.load_config(paths)
    assert cfg.atcoder_user == "me" and cfg.notes_per_day == 0
    assert cfg.enabled_sites() == ["leetcode", "atcoder"]


def test_parser_knows_explain_and_notes() -> None:
    from workgraph.agents.career.cli import add_career_parser

    p = argparse.ArgumentParser()
    add_career_parser(p.add_subparsers(dest="cmd"))
    a = p.parse_args(["career", "coding", "explain", "--scheduled", "-n", "2"])
    assert a.coding_command == "explain" and a.scheduled and a.n == 2
    assert p.parse_args(["career", "coding", "notes"]).coding_command == "notes"
