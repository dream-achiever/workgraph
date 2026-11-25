# SPDX-License-Identifier: Apache-2.0
"""Coding practice analysis (ADR-0088): sites, mistakes, topics, cadence, CLI."""

from __future__ import annotations

import argparse
import io
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_coding
from workgraph.agents.career.coding import cadence, mastery, mistakes, report, sync
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.career.coding.codeforces import Codeforces
from workgraph.agents.career.coding.leetcode import LeetCode
from workgraph.agents.career.coding.net import Client, SiteError

DAY = 86400
NOW = 1_800_000_000


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def sub(sid: str, slug: str, status: str, ts: int, **kw: Any) -> dict[str, Any]:
    return {
        "id": sid,
        "slug": slug,
        "title": slug,
        "status": status,
        "ts": ts,
        "site": "leetcode",
        **kw,
    }


# ---------------------------------------------------------------- fake LeetCode
class FakeLeetCode:
    """Answers the GraphQL queries the adapter sends, from in-memory data."""

    def __init__(
        self,
        subs: list[dict[str, Any]],
        catalog: list[dict[str, Any]],
        signed_in: bool = True,
    ) -> None:
        self.subs = subs  # newest first, in site format
        self.catalog = catalog
        self.signed_in = signed_in
        self.calls: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.code: dict[str, str] = {}

    def __call__(self, url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        self.headers.append(headers)
        q = json.loads(body or b"{}")
        query, v = q["query"], q["variables"]
        self.calls.append(query[:40])
        if "userStatus" in query:
            return {
                "data": {
                    "userStatus": {
                        "username": "me",
                        "isSignedIn": self.signed_in,
                        "isPremium": False,
                    }
                }
            }
        if "submissionList" in query:
            page = self.subs[v["offset"] : v["offset"] + v["limit"]]
            more = v["offset"] + v["limit"] < len(self.subs)
            return {"data": {"submissionList": {"hasNext": more, "submissions": page}}}
        if "submissionDetails" in query and "code" in query:
            return {
                "data": {
                    "submissionDetails": {
                        "code": self.code.get(str(v["id"]), f"code {v['id']}"),
                        "lang": {"name": "python3"},
                        "question": {"titleSlug": "x", "content": "<p>Sum &lt; k</p>"},
                    }
                }
            }
        if "submissionDetails" in query:
            return {
                "data": {
                    "submissionDetails": {
                        "lastTestcase": "[]",
                        "expectedOutput": "0",
                        "codeOutput": "1",
                    }
                }
            }
        if "questionList" in query:
            page = self.catalog[v["skip"] : v["skip"] + v["limit"]]
            return {
                "data": {"questionList": {"totalNum": len(self.catalog), "data": page}}
            }
        if "userContestRanking" in query:
            return {
                "data": {
                    "userContestRanking": {
                        "attendedContestsCount": 2,
                        "rating": 1400.4,
                        "topPercentage": 50,
                    }
                }
            }
        if "recentAcSubmissionList" in query:
            top = [s for s in self.subs if s["statusDisplay"] == "Accepted"][:1]
            return {"data": {"recentAcSubmissionList": top}}
        raise AssertionError(query)


def lc_sub(sid: int, slug: str, status: str, ts: int) -> dict[str, Any]:
    return {
        "id": str(sid),
        "title": slug,
        "titleSlug": slug,
        "statusDisplay": status,
        "lang": "java",
        "timestamp": str(ts),
        "runtime": "1 ms",
        "memory": "1 MB",
    }


def lc_q(
    fid: int,
    slug: str,
    diff: str,
    tags: list[str],
    status: str | None = None,
    paid: bool = False,
) -> dict[str, Any]:
    return {
        "questionFrontendId": str(fid),
        "title": slug,
        "titleSlug": slug,
        "difficulty": diff,
        "acRate": 50.0,
        "isPaidOnly": paid,
        "status": status,
        "topicTags": [{"slug": t} for t in tags],
    }


def jar(host: str, profile: str) -> dict[str, str]:
    return {"LEETCODE_SESSION": "s", "csrftoken": "c"}


def no_sleep(_: float) -> None:
    return None


# ---------------------------------------------------------------- net
def test_client_retries_429_then_succeeds_and_refuses_http() -> None:
    hits = {"n": 0}

    def flaky(url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        hits["n"] += 1
        if hits["n"] == 1:
            raise urllib.error.HTTPError(url, 429, "slow", {}, io.BytesIO())  # type: ignore[arg-type]
        return {"ok": True}

    c = Client(flaky, pace_s=0, sleep=no_sleep)
    assert c.call("https://x.test/a") == {"ok": True}
    assert hits["n"] == 2
    with pytest.raises(SiteError, match="non-https"):
        c.call("http://x.test/a")


def test_client_403_tells_you_to_sign_in() -> None:
    def denied(url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        raise urllib.error.HTTPError(url, 403, "no", {}, io.BytesIO())  # type: ignore[arg-type]

    with pytest.raises(SiteError, match="sign in again"):
        Client(denied, pace_s=0, sleep=no_sleep).call("https://x.test/a")


# ---------------------------------------------------------------- leetcode
def test_leetcode_submissions_stop_at_first_known_and_send_cookie() -> None:
    fake = FakeLeetCode(
        [lc_sub(30 - i, f"p{i}", "Accepted", NOW - i) for i in range(30)], []
    )
    lc = LeetCode(Client(fake, pace_s=0, sleep=no_sleep), {"csrftoken": "t", "A": "b"})
    new = lc.submissions({"25"})
    assert [s["id"] for s in new] == ["30", "29", "28", "27", "26"]
    assert new[0]["status"] == "AC" and new[0]["ts"] == NOW
    assert fake.headers[0]["x-csrftoken"] == "t"
    assert "A=b" in fake.headers[0]["Cookie"]
    # all pages are read when nothing is known
    assert len(lc.submissions(set())) == 30


def test_leetcode_not_signed_in_raises_with_instructions() -> None:
    fake = FakeLeetCode([], [], signed_in=False)
    with pytest.raises(SiteError, match=r"Sign in to leetcode\.com"):
        LeetCode(Client(fake, pace_s=0, sleep=no_sleep), {"x": "y"}).whoami()


def test_leetcode_public_probe_sends_no_cookie() -> None:
    fake = FakeLeetCode([lc_sub(1, "a", "Accepted", NOW)], [])
    lc = LeetCode(Client(fake, pace_s=0, sleep=no_sleep), {"LEETCODE_SESSION": "s"})
    assert lc.latest_public("me") == NOW
    assert "Cookie" not in fake.headers[-1]


def test_leetcode_query_error_is_reported() -> None:
    def broken(url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        return {"errors": [{"message": "Cannot query field"}]}

    with pytest.raises(SiteError, match="changed its API"):
        LeetCode(Client(broken, pace_s=0, sleep=no_sleep)).whoami()


# ---------------------------------------------------------------- codeforces
def test_codeforces_maps_verdicts_tags_and_difficulty() -> None:
    rows = [
        {
            "id": 2,
            "creationTimeSeconds": NOW,
            "verdict": "OK",
            "problem": {
                "contestId": 1,
                "index": "A",
                "name": "X",
                "rating": 800,
                "tags": ["dp", "binary search"],
            },
        },
        {
            "id": 1,
            "creationTimeSeconds": NOW - 9,
            "verdict": "WRONG_ANSWER",
            "passedTestCount": 4,
            "problem": {
                "contestId": 1,
                "index": "A",
                "name": "X",
                "rating": 800,
                "tags": ["dp"],
            },
        },
        {
            "id": 3,
            "creationTimeSeconds": NOW,
            "verdict": "TESTING",
            "problem": {"contestId": 2, "index": "B1", "rating": 2100, "tags": []},
        },
    ]

    def api(url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        assert url.startswith("https://codeforces.com/api/user.status?handle=h")
        return {"status": "OK", "result": rows}

    subs, cat = Codeforces(Client(api, pace_s=0, sleep=no_sleep), "h").submissions(
        set()
    )
    assert {s["id"]: s["status"] for s in subs} == {"2": "AC", "1": "WA"}
    assert subs[1]["failed_test"] == 5
    assert cat["1A"]["tags"] == ["binary-search", "dynamic-programming"]
    assert cat["1A"]["difficulty"] == "Easy" and cat["2B1"]["difficulty"] == "Hard"
    assert mastery.url("codeforces:2B1") == (
        "https://codeforces.com/problemset/problem/2/B1"
    )


# ---------------------------------------------------------------- mistakes
@pytest.mark.parametrize(
    ("status", "detail", "want"),
    [
        ("TLE", {}, "too-slow"),
        ("MLE", {}, "memory"),
        ("CE", {}, "compile"),
        ("RE", {"runtime_error": "java.lang.ArrayIndexOutOfBoundsException"}, "index"),
        ("RE", {"runtime_error": "NullPointerException"}, "null"),
        ("RE", {"runtime_error": "StackOverflowError"}, "recursion"),
        ("RE", {"runtime_error": "boom"}, "runtime"),
        ("WA", {"testcase": "[]"}, "edge-tiny"),
        ("WA", {"testcase": "[5]\n1"}, "edge-tiny"),
        ("WA", {"testcase": "[2147483647,1,3,4,5]\n3"}, "edge-extreme"),
        ("WA", {"testcase": "[-3,-1,-2,-5,4,6]", "testcase_len": 20}, "edge-negative"),
        ("WA", {"testcase": "[1,2,3,4,5,6,7]", "testcase_len": 5000}, "large-wrong"),
        ("WA", {"testcase": "[1,2,3,4,5,6,7]\n9"}, "logic"),
        ("WA", {"testcase": '"a"'}, "edge-tiny"),
        ("WA", {"testcase": "[1]\n[]"}, "edge-tiny"),
        ("WA", {"testcase": "0"}, "edge-tiny"),
        ("WA", {"testcase": '"bbbaaaba"\n"aaabbbba"'}, "logic"),
        ("WA", {"testcase": "[6,5,5]"}, "logic"),
        ("WA", {"testcase": "[1,2,3]\n1"}, "logic"),
        ("WA", {}, "unknown"),
        ("WA", None, "unknown"),
    ],
)
def test_failure_labels(status: str, detail: Any, want: str) -> None:
    assert mistakes.label(status, detail) == want
    assert want in mistakes.LABELS


def test_problem_history_and_summary() -> None:
    subs = [
        sub("1", "a", "WA", NOW - 600),
        sub("2", "a", "WA", NOW - 500),
        sub("3", "a", "TLE", NOW - 400),
        sub("4", "a", "AC", NOW),
        sub("5", "b", "AC", NOW),
        sub("6", "c", "WA", NOW),
    ]
    probs = mistakes.problems(subs)
    a = probs["leetcode:a"]
    assert a.solved and a.fails_before_ac == 3 and not a.first_try
    assert a.fix_minutes() == 10
    assert probs["leetcode:b"].first_try
    details = {"leetcode:6": {"testcase": "[]"}}
    s = mistakes.summary(probs, details)
    assert s["labels"] == {"too-slow": 1, "edge-tiny": 1}
    assert s["first_try_rate"] == 0.5
    assert s["trial_and_error"] == 1 and s["gave_up"] == 1
    assert s["verdicts"]["WA"] == 3


def test_codeforces_failed_test_number_gives_a_label() -> None:
    subs = [
        sub("1", "1A", "WA", NOW, site="codeforces", failed_test=1),
        sub("2", "2A", "WA", NOW, site="codeforces", failed_test=7),
    ]
    s = mistakes.summary(mistakes.problems(subs), {})
    assert s["labels"] == {"logic": 1, "hidden-case": 1}


# ---------------------------------------------------------------- topics, next
def _catalog() -> dict[str, Any]:
    cat = {
        "leetcode:dp1": {
            "id": "70",
            "difficulty": "Easy",
            "tags": ["dynamic-programming"],
        },
        "leetcode:dp2": {
            "id": "198",
            "difficulty": "Medium",
            "tags": ["dynamic-programming"],
        },
        "leetcode:arr": {"id": "1", "difficulty": "Easy", "tags": ["array"]},
    }
    for i in range(12):
        cat[f"leetcode:g{i}"] = {
            "id": str(100 + i),
            "difficulty": "Medium",
            "tags": ["graph"],
            "ac_rate": 40 + i,
        }
    cat["leetcode:paid"] = {
        "id": "5",
        "difficulty": "Medium",
        "tags": ["graph"],
        "paid": True,
        "ac_rate": 99,
    }
    cat["leetcode:tried"] = {
        "id": "7",
        "difficulty": "Hard",
        "tags": ["graph"],
        "status": "notac",
    }
    return cat


def test_topics_rank_untouched_core_topics_weak_and_practised_ones_lower() -> None:
    subs = [sub("1", "arr", "AC", NOW - DAY)]
    subs += [sub(str(10 + i), f"g{i}", "AC", NOW - DAY) for i in range(9)]
    probs = mistakes.problems(subs)
    table = {t.tag: t for t in mastery.topics(probs, _catalog(), NOW)}
    assert table["graph"].solved["Medium"] == 9
    assert table["graph"].score < table["dynamic-programming"].score
    assert table["dynamic-programming"].score == 70  # never practised, weight 1


def test_recommend_finish_redo_and_new() -> None:
    subs = [
        sub("1", "dp1", "WA", NOW - 100 * DAY),
        sub("2", "dp1", "WA", NOW - 100 * DAY + 60),
        sub("3", "dp1", "AC", NOW - 100 * DAY + 120),
        sub("4", "g0", "WA", NOW - DAY),
    ]
    probs = mistakes.problems(subs)
    cat = _catalog()
    table = mastery.topics(probs, cat, NOW)
    nxt = mastery.recommend(probs, cat, table, NOW)
    assert {p.key for p in nxt["finish"]} == {"leetcode:g0", "leetcode:tried"}
    assert [p.key for p in nxt["redo"]] == ["leetcode:dp1"]
    new = {p.key for p in nxt["new"]}
    assert "leetcode:paid" not in new and "leetcode:g0" not in new
    assert "leetcode:dp2" in new  # the dp topic is weak and dp2 is untouched


def test_readiness_rows_cover_every_round() -> None:
    rows = mastery.readiness({}, {}, mastery.topics({}, {}, NOW), {"rating": 1800})
    assert [r["level"] for r in rows][:1] == ["ready"]
    assert len(rows) == 4 and rows[-1]["level"] == "not in submissions"


# ---------------------------------------------------------------- cadence
@pytest.mark.parametrize(
    ("state", "probe", "due", "mode"),
    [
        ({}, 0, True, "monthly"),  # first sync
        (
            {"last_sync_ts": NOW - 10 * DAY, "latest_ts": NOW - 90 * DAY},
            0,
            False,
            "monthly",
        ),
        (
            {"last_sync_ts": NOW - 30 * DAY, "latest_ts": NOW - 90 * DAY},
            0,
            True,
            "monthly",
        ),
        (
            {"last_sync_ts": NOW - 10 * DAY, "latest_ts": NOW - 90 * DAY},
            NOW - DAY,
            True,
            "weekly",
        ),  # practising again
        (
            {"last_sync_ts": NOW - 3 * DAY, "latest_ts": NOW - 4 * DAY},
            0,
            False,
            "weekly",
        ),
        (
            {"last_sync_ts": NOW - 7 * DAY, "latest_ts": NOW - 8 * DAY},
            0,
            True,
            "weekly",
        ),
    ],
)
def test_cadence(state: dict[str, Any], probe: int, due: bool, mode: str) -> None:
    d = cadence.decide(state, cstore.CodingConfig(), NOW, probe)
    assert (d.due, d.mode) == (due, mode)


def test_cadence_weekly_falls_back_to_monthly_after_a_quiet_fortnight() -> None:
    cfg = cstore.CodingConfig()
    assert cadence.mode_for(NOW - 14 * DAY, NOW, cfg) == "weekly"
    assert cadence.mode_for(NOW - 15 * DAY, NOW, cfg) == "monthly"
    assert cadence.mode_for(0, NOW, cfg) == "monthly"


# ---------------------------------------------------------------- sync, report
def _fake_site() -> FakeLeetCode:
    subs = [
        lc_sub(5, "arr", "Accepted", NOW - 2 * DAY),
        lc_sub(4, "dp1", "Accepted", NOW - 3 * DAY),
        lc_sub(3, "dp1", "Wrong Answer", NOW - 3 * DAY - 60),
        lc_sub(2, "g0", "Time Limit Exceeded", NOW - 4 * DAY),
    ]
    cat = [
        lc_q(1, "arr", "Easy", ["array"], "ac"),
        lc_q(70, "dp1", "Easy", ["dynamic-programming"], "ac"),
        lc_q(100, "g0", "Medium", ["graph"], "notac"),
        lc_q(198, "dp2", "Medium", ["dynamic-programming"]),
    ]
    return FakeLeetCode(subs, cat)


def test_sync_end_to_end_then_incremental(paths: HubPaths) -> None:
    fake = _fake_site()
    cfg = cstore.CodingConfig()
    res = sync.run(paths, cfg, transport=fake, cookie_fn=jar, pace_s=0, now=NOW)
    assert res.synced and res.new == {"leetcode": 4} and res.mode == "weekly"
    details = cstore.load(paths, "leetcode", "details")["items"]
    assert set(details) == {"3", "2"}  # every failure explained
    text = res.report.read_text() if res.report else ""
    assert "## Readiness by round" in text and "Time limit" in text
    assert "https://leetcode.com/problems/dp2/" in text
    assert oct(cstore.coding_dir(paths).stat().st_mode)[-3:] == "700"
    # scheduled two days later: weekly mode, not due, no request sent
    fake.calls.clear()
    res = sync.run(
        paths,
        cfg,
        scheduled=True,
        transport=fake,
        cookie_fn=jar,
        pace_s=0,
        now=NOW + 2 * DAY,
    )
    assert not res.synced and fake.calls == []
    # a new submission and a forced run: only the new one is fetched
    fake.subs.insert(0, lc_sub(6, "dp2", "Accepted", NOW + DAY))
    res = sync.run(
        paths,
        cfg,
        force=True,
        transport=fake,
        cookie_fn=jar,
        pace_s=0,
        now=NOW + 2 * DAY,
    )
    assert res.new == {"leetcode": 1}
    assert len(cstore.load(paths, "leetcode", "submissions")["items"]) == 5


def test_scheduled_monthly_probe_switches_to_weekly(paths: HubPaths) -> None:
    fake = _fake_site()
    cfg = cstore.CodingConfig()
    sync.run(paths, cfg, transport=fake, cookie_fn=jar, pace_s=0, now=NOW)
    later = NOW + 40 * DAY
    st = cstore.load_state(paths)
    st["last_sync_ts"] = later - 5 * DAY  # synced recently, in monthly mode
    cstore.save_state(paths, st)
    res = sync.run(
        paths, cfg, scheduled=True, transport=fake, cookie_fn=jar, pace_s=0, now=later
    )
    assert not res.synced and res.mode == "monthly"
    fake.subs.insert(0, lc_sub(9, "dp2", "Accepted", later - 3600))
    res = sync.run(
        paths, cfg, scheduled=True, transport=fake, cookie_fn=jar, pace_s=0, now=later
    )
    assert res.synced and "practising again" in res.reason and res.mode == "weekly"


def test_sync_without_sign_in_needs_you(paths: HubPaths) -> None:
    with pytest.raises(sync.NeedsYou, match="Keychain"):
        sync.run(
            paths,
            cstore.CodingConfig(),
            transport=_fake_site(),
            cookie_fn=lambda h, p: {},
            pace_s=0,
            now=NOW,
        )
    assert "sign-in" in cstore.load_state(paths)["last_error"]


def test_report_handles_empty_data(paths: HubPaths) -> None:
    text = report.render(report.analyse(paths, NOW), cstore.CodingConfig(), {}, NOW)
    assert "Solved **0**" in text and "## Sync" in text


# ---------------------------------------------------------------- config, CLI
def test_config_rejects_nonsense_and_round_trips(paths: HubPaths) -> None:
    cfg = cstore.CodingConfig(codeforces_handle="h", weekly_days=0)
    cstore.save_config(paths, cfg)
    back = cstore.load_config(paths)
    assert back.weekly_days == 7 and back.enabled_sites() == ["leetcode", "codeforces"]


def test_schedule_install_adds_a_valid_daily_job(paths: HubPaths, capsys: Any) -> None:
    from workgraph.agents.schedule.model import load_jobs

    args = argparse.Namespace(coding_command="schedule", action="install")
    assert cli_coding.cmd_coding(args, paths) == 0
    job = load_jobs(paths)[cli_coding.JOB]
    assert job.steps[0].argv[-2:] == ["sync", "--scheduled"]
    assert job.steps[1].argv[-2:] == ["explain", "--scheduled"]
    assert job.once_per_day_after_success and job.models
    assert "every 30 days" in capsys.readouterr().out


def test_cli_status_and_report_before_any_sync(paths: HubPaths, capsys: Any) -> None:
    ns = argparse.Namespace
    assert cli_coding.cmd_coding(ns(coding_command="status"), paths) == 0
    assert json.loads(capsys.readouterr().out)["last_sync"] == "never"
    assert cli_coding.cmd_coding(ns(coding_command="report"), paths) == 1


def test_career_parser_knows_coding() -> None:
    from workgraph.agents.career.cli import add_career_parser

    p = argparse.ArgumentParser()
    add_career_parser(p.add_subparsers(dest="cmd"))
    args = p.parse_args(["career", "coding", "sync", "--scheduled"])
    assert args.coding_command == "sync" and args.scheduled
