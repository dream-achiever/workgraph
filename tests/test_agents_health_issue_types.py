# SPDX-License-Identifier: Apache-2.0
"""Health status FAIL means a workgraph defect that is still there.

* an issue closes itself when a later pass of its own check is in the feature
  log (the release quality gate), with the reason and the evidence's time;
  it opens again when the failure comes back;
* every issue has a type, data per issue kind (never a model's guess):
  ``defect`` -> FAIL, ``environment`` -> ``env``, ``decision`` -> ``decide``
  (and a todo through the sweep);
* old ledgers with no type or closing fields still load.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from pathlib import Path

import health_hub
from health_hub import NOW
from workgraph import featurelog
from workgraph.agents.health import feature_events, issues, status, sweep
from workgraph.agents.health import run as health_run
from workgraph.agents.health.issues import Found

GATE = "quality-gate: gate-red: quality gate FAILED: ruff; release 1.0 -> 1.1 held"


def _gate_issue(last: dt.datetime) -> Found:
    return Found("release", "feature-error", GATE, 1, last, last, key="7338b80c")


def _check(at: dt.datetime, ok: bool = True) -> dict[str, object]:
    return {
        "v": 1,
        "at": at.isoformat(timespec="milliseconds"),
        "ev": "check",
        "path": "release/quality-gate",
        "parent": None,
        "run": "",
        "job": "release",
        "kind": "gate-green" if ok else "gate-red",
        "msg": "quality gate passed",
        "outcome": "ok" if ok else "fail",
    }


def _problem(at: dt.datetime) -> dict[str, object]:
    return {
        **_check(at, ok=False),
        "ev": "problem",
        "msg": GATE.split(": ", 2)[2],
        "fp": "7338b80c",
    }


def _write_log(events: list[dict[str, object]]) -> None:
    folder = featurelog.log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for e in events:
        with (folder / f"{str(e['at'])[:10]}.jsonl").open("a") as fh:
            fh.write(json.dumps(e) + "\n")


# ------------------------------------------------------------ auto-resolve
def test_a_later_pass_of_the_same_check_closes_the_issue_with_its_evidence() -> None:
    led: dict[str, issues.Entry] = {}
    f = _gate_issue(NOW)
    issues.update(led, [f], NOW)
    passed = NOW + dt.timedelta(minutes=30)
    issues.update(
        led,
        [f],
        NOW + dt.timedelta(hours=1),
        passes={"release": [("quality-gate", passed)]},
    )
    e = led[f.id]
    assert e.state == "quiet"
    assert e.closed_by == "quality-gate passed"
    assert e.closed_at == passed.isoformat(timespec="seconds")
    assert any("quality-gate passed" in h for h in e.history)


def test_a_pass_before_the_failure_or_of_another_step_closes_nothing() -> None:
    led: dict[str, issues.Entry] = {}
    f = _gate_issue(NOW)
    issues.update(led, [f], NOW)
    before = NOW - dt.timedelta(minutes=1)
    later = NOW + dt.timedelta(minutes=1)
    passes = {"release": [("quality-gate", before), ("other-step", later)]}
    issues.update(led, [f], NOW + dt.timedelta(hours=1), passes=passes)
    assert led[f.id].state == "open"
    # the same step of another feature is not this issue's check
    issues.update(
        led,
        [f],
        NOW + dt.timedelta(hours=1),
        passes={"study": [("quality-gate", later)]},
    )
    assert led[f.id].state == "open"


def test_a_closed_issue_reopens_when_the_failure_comes_back() -> None:
    led: dict[str, issues.Entry] = {}
    f = _gate_issue(NOW)
    issues.update(led, [f], NOW)
    passes = {"release": [("quality-gate", NOW + dt.timedelta(minutes=5))]}
    issues.update(led, [f], NOW + dt.timedelta(minutes=10), passes=passes)
    assert led[f.id].state == "quiet"
    again = _gate_issue(NOW + dt.timedelta(hours=2))
    changed = issues.update(led, [again], NOW + dt.timedelta(hours=3), passes=passes)
    e = led[f.id]
    assert e.state == "open" and e in changed  # told again
    assert e.closed_by == e.closed_at == ""
    assert issues.reopens(e) == 1  # counts toward "fix did not hold"


def test_fixed_and_reopened_keep_their_meaning() -> None:
    led: dict[str, issues.Entry] = {}
    f = _gate_issue(NOW)
    issues.update(led, [f], NOW)
    e = led[f.id]
    e.state, e.fixed_at, e.note = (
        "fixed",
        (NOW + dt.timedelta(minutes=1)).isoformat(timespec="seconds"),
        "abc123",
    )
    passes = {"release": [("quality-gate", NOW + dt.timedelta(minutes=5))]}
    issues.update(led, [f], NOW + dt.timedelta(minutes=10), passes=passes)
    assert e.state == "fixed" and e.note == "abc123" + issues.VERIFIED
    issues.update(
        led, [_gate_issue(NOW + dt.timedelta(hours=1))], NOW + dt.timedelta(hours=2)
    )
    assert e.state == "reopened"


def test_ok_runs_closing_records_its_reason_and_the_third_runs_time() -> None:
    led: dict[str, issues.Entry] = {}
    f = Found("study", "unknown", "boom", 1, NOW, NOW)
    issues.update(led, [f], NOW)
    oks = [NOW + dt.timedelta(minutes=m) for m in (10, 20, 30, 40)]
    issues.update(led, [], NOW + dt.timedelta(hours=1), ok_runs={"study": oks})
    e = led[f.id]
    assert e.state == "quiet" and e.closed_by == "4 ok runs since"
    assert e.closed_at == oks[2].isoformat(timespec="seconds")


def test_status_closes_the_release_issue_from_the_feature_log(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    red = NOW - dt.timedelta(hours=2)
    _write_log([_problem(red), _check(red, ok=False)])
    st = status.build(paths, now=NOW)
    row = next(r for r in st.rows if r.feature == "release")
    assert row.state == "FAIL" and row.runs == Counter(failed=1)
    _write_log([_check(red + dt.timedelta(minutes=30))])
    st = status.build(paths, now=NOW)
    row = next(r for r in st.rows if r.feature == "release")
    assert row.state == "ok" and row.runs == Counter(failed=1, ok=1)
    [f] = row.found
    assert st.state(f) == "quiet"
    detail = status.render_feature(st, "release")
    assert "closed: quality-gate passed (evidence " in detail
    j = next(r for r in status.as_json(st)["features"] if r["feature"] == "release")
    assert j["issues"][0]["closed_by"] == "quality-gate passed"
    assert issues.load(paths) == {}  # status stays read-only


def test_health_run_saves_the_closing_and_audits_it(tmp_path: Path) -> None:
    from workgraph.agents.health import audit

    paths = health_hub.make(tmp_path)
    red = NOW - dt.timedelta(hours=2)
    _write_log([_problem(red)])
    issues.save(paths, status.build(paths, now=NOW).ledger)  # the open issue
    [iid] = [e.id for e in issues.load(paths).values() if e.feature == "release"]
    _write_log([_check(red + dt.timedelta(minutes=30))])
    health_run.run(
        paths, now=NOW, resolves=lambda _: False, online=lambda: True, notify=False
    )
    e = issues.load(paths)[iid]
    assert e.state == "quiet" and e.closed_by == "quality-gate passed"
    assert any(
        r.get("action") == "closed-by-evidence" and r.get("issue") == iid
        for r in audit.rows(paths, 3650)
    )


# --------------------------------------------------------------- issue type
def test_type_is_data_per_issue_kind_and_unknown_kinds_are_defects() -> None:
    assert issues.type_of("pages-blocked") == "environment"
    assert issues.type_of("pages-short") == "environment"
    assert issues.type_of("talk-failed") == "environment"
    assert issues.type_of("boards-not-found") == "decision"
    assert issues.type_of("feature-error") == "defect"
    assert issues.type_of("swallowed") == "defect"
    assert issues.type_of("something-new") == "defect"  # nothing is hidden
    assert issues.type_of("pages-blocked", "defect") == "defect"  # a provider says
    assert issues.type_of("pages-blocked", "nonsense") == "environment"


def _row(*found: Found) -> status.Row:
    row = status.Row("x", runs=Counter(ok=1))
    row.found = list(found)
    return row


def test_row_state_fail_only_for_a_defect_env_and_decide_otherwise(
    tmp_path: Path,
) -> None:
    st = status.build(health_hub.make(tmp_path), now=NOW)
    blocked = Found(
        "x", "pages-blocked", "20 page(s) of a.org ended as `blocked`", 1, NOW, NOW
    )
    boards = Found(
        "x", "boards-not-found", "10 job board(s) answer HTTP 404", 1, NOW, NOW
    )
    bug = Found("x", "feature-error", "KeyError: 'x'", 1, NOW, NOW)
    network = Found("x", "network", "could not resolve host", 1, NOW, NOW)
    assert status._row_state(st, _row(network)) == "env"
    assert status._row_state(st, _row(blocked)) == "env"
    assert status._row_state(st, _row(blocked, boards)) == "decide"
    assert status._row_state(st, _row(blocked, boards, bug)) == "FAIL"  # not hidden


def test_a_decision_needs_the_developer_and_becomes_a_todo(tmp_path: Path) -> None:
    st = status.build(health_hub.make(tmp_path), now=NOW)
    boards = Found(
        "career-leads", "boards-not-found", "10 job board(s) answer HTTP 404", 3,
        NOW, NOW, advice="re-check, re-point or stop each board",
    )  # fmt: skip
    network = Found("study", "never-ok", "deferred 3 time(s), never ran", 2, NOW, NOW)
    assert status._handled(st, boards).startswith("needs you (decide): re-check")
    assert status._handled(st, network).startswith("outside workgraph: ")
    st.rows = [_row(boards), _row(network)]
    issues.update(st.ledger, [boards, network], NOW)  # open in the ledger
    sw = sweep.plan(st)
    assert [i.name for i in sw.you] == ["boards-not-found"]
    assert [i.name for i in sw.outside] == ["never-ok"] and not sw.change
    filed: list[str] = []
    sweep.file_todos(
        None,
        sw,
        add=lambda title, cmd, why: (filed.append(title) or "t1", True),  # type: ignore[arg-type]
    )
    assert filed == [f"health {boards.id}: career-leads boards-not-found"]
    assert "1 outside workgraph" in sw.counts()
    assert "## Outside workgraph" in sweep.render(sw, "", NOW)


def test_sweep_counts_text_is_unchanged_without_outside_issues() -> None:
    assert sweep.Sweep(7).counts() == "0 need a change, 0 need you, 0 repair themselves"


def test_a_name_a_local_model_picked_never_sets_the_type(tmp_path: Path) -> None:
    from workgraph.agents.health import triage

    paths = health_hub.make(tmp_path)
    at = NOW - dt.timedelta(hours=1)
    event = {
        "v": 1, "at": at.isoformat(timespec="milliseconds"), "ev": "problem",
        "path": "study-sites/crawl", "job": "study-sites", "kind": "oops",
        "msg": "it broke", "fp": "abcdef12",
    }  # fmt: skip
    _write_log([event])
    path = triage.triage_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"abcdef12": {"name": "network", "advice": "wifi"}}))
    [f] = [
        f for f in feature_events.found(paths, at.date()) if f.feature == "study-sites"
    ]
    assert f.name == "network"  # the model's name is shown
    assert f.type == "defect" and issues.type_of(f.name, f.type) == "defect"


def test_feature_log_check_runs() -> None:
    events = [_check(NOW), _check(NOW, ok=False), {**_check(NOW), "ev": "end"}]
    got = feature_events.check_runs(events)
    assert [(s, ok) for s, _, ok in got["release"]] == [
        ("quality-gate", True),
        ("quality-gate", False),
    ]
    assert (
        feature_events.failures([_check(NOW, ok=False)], NOW) == []
    )  # no double count


# ------------------------------------------------------- old ledger files
def test_an_old_ledger_with_no_type_or_closing_still_loads(tmp_path: Path) -> None:
    paths = health_hub.make(tmp_path)
    old = {
        "id": "ca1c09", "feature": "release", "name": "feature-error", "text": GATE,
        "state": "open", "first": "2026-12-22T22:54:55", "last": "2026-12-24T11:59:55",
        "seen": 3, "fix": "", "fixed_at": "", "note": "",
        "history": ["2026-12-22T23:00:03 open"],
    }  # fmt: skip
    issues.ledger_file(paths).parent.mkdir(parents=True, exist_ok=True)
    issues.ledger_file(paths).write_text(json.dumps({"issues": [old]}))
    e = issues.load(paths)["ca1c09"]
    assert (e.type, e.closed_by, e.closed_at) == ("", "", "")
    # closed by a later pass, matched by its text (old entries keep no step)
    issues.update(
        {"ca1c09": e}, [], NOW,
        passes={"release": [("quality-gate", dt.datetime(2026, 12, 24, 13, 0))]},
    )  # fmt: skip
    assert e.state == "quiet" and e.closed_by == "quality-gate passed"


def test_the_renderer_treats_a_site_block_as_an_expected_read_error() -> None:
    from workgraph.agents.study import siteindex_render
    from workgraph.agents.study.bookmarks_readers import ReadError

    blocked = ReadError("blocked", "the site showed a bot check")
    assert isinstance(blocked, siteindex_render.PAGE_ERRORS)


def test_an_issue_filed_under_an_old_cause_name_is_closed_by_the_new_name() -> None:
    """2026-12-25: resolution-learning's missing jsonschema was first filed as
    login-expired (a 401 earlier in the traceback); after the remedies table got
    missing-python-module the old issue stayed open beside the right one."""
    text = "ModuleNotFoundError: No module named 'jsonschema'"
    old = Found("resolution-learning", "login-expired", text, 17, NOW, NOW)
    led: dict[str, issues.Entry] = {}
    issues.update(led, [old], NOW)
    later = NOW + dt.timedelta(hours=1)
    new = Found("resolution-learning", "missing-python-module", text, 17, NOW, NOW)
    other = Found("study", "missing-python-module", text, 1, NOW, NOW)
    issues.update(led, [new, other], later)
    e = led[old.id]
    assert e.state == "quiet"
    assert e.closed_by == f"now filed as missing-python-module ({new.id})"
    assert led[new.id].state == "open"
    # another feature's issue with the same text is not touched
    unrelated = Found("brief", "login-expired", text, 1, NOW, NOW)
    issues.update(led, [unrelated], later)
    issues.update(led, [new], later + dt.timedelta(minutes=5))
    assert led[unrelated.id].state == "open"
    # seen again under the old name: open again
    again = Found("resolution-learning", "login-expired", text, 18, later, later)
    issues.update(led, [again], later + dt.timedelta(hours=1))
    assert led[old.id].state == "open"


# ------------------------------------------- transient job-board errors
FRESH = "career-leads-fresh/agents.career.leads.fresh/sources"
HTTP_500 = "HTTPError: HTTP Error 500: Internal Server Error"


def _fresh_run(n: int, failing: dict[str, str]) -> list[dict[str, object]]:
    """One just-posted run of the sources step; ``failing``: source -> error."""
    at = NOW - dt.timedelta(hours=10) + dt.timedelta(minutes=5 * n)
    base = {"v": 1, "path": FRESH, "run": f"r{n:03d}", "job": "career-leads-fresh"}
    out: list[dict[str, object]] = [
        {**base, "at": at.isoformat(timespec="milliseconds"), "ev": "start"}
    ]
    seen = (at + dt.timedelta(seconds=10)).isoformat(timespec="milliseconds")
    for src, msg in failing.items():
        fp = featurelog.fingerprint(FRESH, "source-error", msg)
        out.append(
            {**base, "at": seen, "ev": "problem", "kind": "source-error",
             "msg": msg, "fp": fp, "ctx": {"source": src}}
        )  # fmt: skip
    end = (at + dt.timedelta(seconds=40)).isoformat(timespec="milliseconds")
    out.append({**base, "at": end, "ev": "end", "outcome": "ok"})
    return out


def _fresh_found(tmp_path: Path, runs: list[dict[str, str]]) -> list[Found]:
    import shutil

    shutil.rmtree(featurelog.log_dir(), ignore_errors=True)  # one case at a time
    paths = health_hub.make(tmp_path)
    _write_log([e for n, failing in enumerate(runs) for e in _fresh_run(n, failing)])
    since = (NOW - dt.timedelta(days=1)).date()
    return [f for f in feature_events.found(paths, since)
            if f.feature == "career-leads-fresh"]  # fmt: skip


def test_one_5xx_from_one_board_is_environment_and_no_fail(tmp_path: Path) -> None:
    # 22a609: lever:toptal answered 500 once in a run that asked 31 boards
    runs: list[dict[str, str]] = [{}, {}, {"lever:toptal": HTTP_500}, {}]
    [f] = _fresh_found(tmp_path, runs)
    assert (f.name, f.type) == ("feature-error", "environment")
    assert "lever:toptal (1 run(s) in a row)" in f.where
    st = status.build(health_hub.make(tmp_path / "st"), now=NOW)
    assert status._row_state(st, _row(f)) == "env"
    led: dict[str, issues.Entry] = {}
    issues.update(led, [f], NOW)
    assert led[f.id].type == "environment"


def test_429_and_timeouts_are_transient_and_other_errors_keep_their_type() -> None:
    for msg in (HTTP_500, "HTTPError: HTTP Error 503: Service Unavailable",
                "HTTPError: HTTP Error 429: Too Many Requests",
                "TimeoutError: The read operation timed out",  # b1fb28
                "URLError: <urlopen error timed out>", "error: HTTP 502"):  # fmt: skip
        assert issues.transient(msg), msg
        assert issues.source_type(msg, 1) == "environment"
    for msg in ("HTTPError: HTTP Error 404: Not Found", "KeyError: 'jobs'",
                "ValueError: cannot resolve api.lever.co",
                "HTTP Error 4290"):  # fmt: skip
        assert not issues.transient(msg), msg
        assert issues.source_type(msg, 9) == ""  # by kind, as before


def test_a_board_failing_past_n_runs_in_a_row_is_a_defect(tmp_path: Path) -> None:
    n = issues.TRANSIENT_RUNS
    assert n == 3
    bad = {"lever:toptal": HTTP_500}
    # n-1 in a row, an ok run, then once more: still the outside world
    [f] = _fresh_found(tmp_path / "a", [*[bad] * (n - 1), {}, bad])
    assert f.type == "environment"
    # n in a row: the board (or how we ask it) is broken
    [f] = _fresh_found(tmp_path / "b", [{}, *[bad] * n, {}])
    assert f.type == "defect"
    assert f"lever:toptal ({n} run(s) in a row)" in f.where
    st = status.build(health_hub.make(tmp_path / "st"), now=NOW)
    assert status._row_state(st, _row(f)) == "FAIL"
    # one board each run, never the same one twice in a row: environment
    [f] = _fresh_found(
        tmp_path / "c", [{f"lever:b{i}": HTTP_500} for i in range(n + 2)]
    )
    assert f.type == "environment"


def test_a_non_transient_source_error_in_the_feature_log_stays_a_defect(
    tmp_path: Path,
) -> None:
    [f] = _fresh_found(tmp_path, [{"lever:toptal": "KeyError: 'jobs'"}])
    assert (f.name, f.type) == ("feature-error", "")
    assert issues.type_of(f.name, f.type) == "defect"


def test_daily_list_source_errors_use_the_same_rule(tmp_path: Path) -> None:
    from workgraph.agents.health import providers

    paths = health_hub.make(tmp_path, leads_days=())
    folder = paths.agents_dir / "career" / "leads"
    folder.mkdir(parents=True, exist_ok=True)
    lists = ["error: HTTP 500", "3 leads", "error: HTTP 500"]
    for day, said in zip((7, 8, 9), lists, strict=True):
        (folder / f"2026-12-0{day}.json").write_text(
            json.dumps({"status": {"hn": said}})
        )
    [one] = providers.lead_sources(paths, dt.date(2026, 12, 1))
    assert one.type == "environment" and one.count == 2
    for day in (10, 11):
        (folder / f"2026-12-{day}.json").write_text(
            json.dumps({"status": {"hn": "error: HTTP 500"}})
        )
    [one] = providers.lead_sources(paths, dt.date(2026, 12, 1))
    assert one.type == "defect"  # 3 lists in a row
    (folder / "2026-12-12.json").write_text(
        json.dumps({"status": {"hn": "error: KeyError: 'jobs'"}})
    )
    [one] = providers.lead_sources(paths, dt.date(2026, 12, 1))
    assert one.type == "" and issues.type_of(one.name, one.type) == "defect"


def test_a_transient_source_error_beats_a_name_a_local_model_picked(
    tmp_path: Path,
) -> None:
    from workgraph.agents.health import triage

    msg = "HTTPError: HTTP Error 502: Bad Gateway"
    paths = health_hub.make(tmp_path / "hub")
    path = triage.triage_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    fp = featurelog.fingerprint(FRESH, "source-error", msg)
    path.write_text(json.dumps({fp: {"name": "board-broken", "advice": "x"}}))
    _write_log(_fresh_run(0, {"lever:toptal": msg}))
    since = (NOW - dt.timedelta(days=1)).date()
    [f] = [
        f
        for f in feature_events.found(paths, since)
        if f.feature == "career-leads-fresh"
    ]
    assert (f.name, f.type) == ("board-broken", "environment")
