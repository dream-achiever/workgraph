# SPDX-License-Identifier: Apache-2.0
"""A fix that did not hold, and an issue that comes back on and off
(2026-12-25 hub, 43683d: study-sites ``[timed out after 720s]``).

* seen again after a fix: the note says ``[did not hold]``, never
  ``[verified]`` (the ledger kept "6955c288 [verified]" while the timeout
  came back three times that day);
* an issue that came back ``FLAP_REOPENS`` times in ``FLAP_HOURS`` hours
  closes only after ok runs that reach ``FLAP_HOURS`` past its last sighting
  (it closed on 1 ok run, so study-sites went FAIL -> env in 4 minutes);
* a one-off issue still closes as before.
"""

from __future__ import annotations

import datetime as dt

from workgraph.agents.health import issues, status
from workgraph.agents.health.issues import Entry, Found

SITES = "study-sites"
TEXT = "[timed out after 720s]"


def _t(day: int, hh: int, mm: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hh, mm)


def _found(last: dt.datetime) -> Found:
    return Found(SITES, "timed-out", TEXT, 3, _t(25, 10, 14), last, run=True)


def _hub_entry() -> Entry:
    """43683d as the ledger held it on 2026-12-25 16:35 (history trimmed)."""
    return Entry(
        _found(_t(25, 16, 8)).id,
        SITES,
        "timed-out",
        TEXT,
        state="open",
        first="2026-12-08T22:25:12",
        last="2026-12-25T16:08:37",
        seen=16,
        fixed_at="2026-12-23T08:30:27",
        note="6955c288 [verified]",
        history=[
            "2026-12-23T08:30:27 fixed",
            "2026-12-23T09:30:09 fix verified",
            "2026-12-24T17:35:07 reopened",
            "2026-12-24T18:40:09 6 ok runs since",
            "2026-12-24T18:40:09 quiet",
            "2026-12-24T19:05:20 open",
            "2026-12-24T19:45:07 4 ok runs since",
            "2026-12-24T19:45:07 quiet",
            "2026-12-25T10:35:09 open",
            "2026-12-25T11:15:07 4 ok runs since",
            "2026-12-25T11:15:07 quiet",
            "2026-12-25T13:10:43 open",
            "2026-12-25T13:42:59 7 ok runs since",
            "2026-12-25T13:42:59 quiet",
            "2026-12-25T16:35:45 open",
        ],
        type="defect",
        run=True,
    )


# ------------------------------------------------- (1) the fix did not hold
def test_verified_fix_seen_again_says_it_did_not_hold() -> None:
    e = Entry(
        _found(_t(25, 10, 14)).id,
        SITES,
        "timed-out",
        TEXT,
        state="fixed",
        first="2026-12-08T22:25:12",
        last="2026-12-22T14:00:00",
        fixed_at="2026-12-23T08:30:27",
        note="6955c288 [verified]",
        history=["2026-12-23T08:30:27 fixed", "2026-12-23T09:30:09 fix verified"],
    )
    ledger = {e.id: e}
    issues.update(ledger, [_found(_t(25, 10, 14))], _t(25, 10, 35))
    assert e.state == "reopened"
    assert e.note == "6955c288 [did not hold]"
    assert issues.VERIFIED.strip() not in e.note
    # the next health run does not mark it twice
    issues.update(ledger, [_found(_t(25, 10, 14))], _t(25, 10, 40))
    assert e.note == "6955c288 [did not hold]"


def test_old_ledger_entry_is_mended() -> None:
    e = _hub_entry()
    issues.update({e.id: e}, [], _t(25, 16, 36))
    assert e.note == "6955c288 [did not hold]"


def test_a_new_fix_starts_clean() -> None:
    e = Entry(
        "abc123",
        SITES,
        "timed-out",
        TEXT,
        state="open",
        last="2026-12-25T16:08:37",
        fixed_at="2026-12-23T08:30:27",
        note="6955c288 [did not hold]",
    )
    e.fixed_at, e.note = "2026-12-25T17:00:00", "deadbeef"
    issues.update({e.id: e}, [], _t(25, 17, 5))
    assert e.note == "deadbeef"


def test_fix_not_seen_again_keeps_its_note() -> None:
    e = Entry(
        "abc123",
        SITES,
        "timed-out",
        TEXT,
        state="fixed",
        last="2026-12-22T14:00:00",
        fixed_at="2026-12-23T08:30:27",
        note="6955c288 [verified]",
    )
    issues.update({e.id: e}, [], _t(25, 17, 5))
    assert e.note == "6955c288 [verified]" and e.state == "fixed"


def test_feature_detail_shows_it_came_back() -> None:
    e = _hub_entry()
    ledger = {e.id: e}
    f = _found(_t(25, 16, 8))
    issues.update(ledger, [f], _t(25, 16, 36))
    row = status.Row(SITES, found=[f])
    st = status.Status(_t(25, 16, 36), 14, [row], ledger)
    text = status.render_feature(st, SITES)
    assert "[verified]" not in text
    assert (
        "fixed: 2026-12-23T08:30 6955c288 [did not hold] "
        "(seen again since, last 2026-12-25 16:08)" in text
    )
    assert "came back after a fix on 2026-12-23T08:30" in status.brief(st, e.id)


# ------------------------------------------------- (2) on and off
def test_recurring_issue_is_not_closed_by_one_ok_run() -> None:
    e = _hub_entry()
    ledger = {e.id: e}
    oks = {SITES: [_t(25, 16, 39)]}
    issues.update(ledger, [_found(_t(25, 16, 8))], _t(25, 16, 40), ok_runs=oks)
    assert e.state == "open"
    row = status.Row(SITES, found=[_found(_t(25, 16, 8))])
    st = status.Status(_t(25, 16, 40), 14, [row], ledger)
    assert status._row_state(st, row) == "FAIL"


def test_recurring_issue_still_open_after_hours_of_ok_runs() -> None:
    e = _hub_entry()
    oks = {SITES: [_t(25, h, 10) for h in range(17, 24)]}
    issues.update({e.id: e}, [_found(_t(25, 16, 8))], _t(25, 23, 30), ok_runs=oks)
    assert e.state == "open"


def test_recurring_issue_closes_after_a_day_of_ok_runs() -> None:
    e = _hub_entry()
    oks = {
        SITES: [_t(25, h, 10) for h in range(17, 24)]
        + [_t(26, h, 10) for h in range(0, 18)]
    }
    issues.update({e.id: e}, [_found(_t(25, 16, 8))], _t(26, 17, 30), ok_runs=oks)
    assert e.state == "quiet"
    assert e.closed_at == "2026-12-26T16:10:00"  # first ok run 24 h after 16:08
    assert e.closed_by.startswith(f"25 ok runs over {issues.FLAP_HOURS} h since")


def test_old_recurrences_do_not_count() -> None:
    """Came back before, but not in the FLAP_HOURS hours before its last
    sighting: closes as before."""
    e = _hub_entry()
    e.history = [
        "2026-12-20T09:00:00 open",
        "2026-12-20T10:00:00 1 ok run since",
        "2026-12-20T10:00:00 quiet",
        "2026-12-21T09:00:00 open",
        "2026-12-21T10:00:00 1 ok run since",
        "2026-12-21T10:00:00 quiet",
        "2026-12-25T16:35:45 open",
    ]
    e.fixed_at, e.note = "", ""
    oks = {SITES: [_t(26, 12, 0)]}
    issues.update({e.id: e}, [], _t(26, 12, 5), ok_runs=oks)
    assert e.state == "quiet" and e.closed_by == "1 ok run since"


# ------------------------------------------------- (3) one-off unchanged
def test_one_off_run_issue_closes_on_one_ok_run() -> None:
    ledger: dict[str, Entry] = {}
    f = _found(_t(25, 10, 14))
    issues.update(ledger, [f], _t(25, 10, 20))
    issues.update(ledger, [f], _t(25, 10, 40), ok_runs={SITES: [_t(25, 10, 30)]})
    assert ledger[f.id].state == "quiet"
    assert ledger[f.id].closed_by == "1 ok run since"


def test_came_back_once_still_closes_on_one_ok_run() -> None:
    ledger: dict[str, Entry] = {}
    oks = {SITES: [_t(25, 10, 30)]}
    issues.update(ledger, [_found(_t(25, 10, 14))], _t(25, 10, 40), ok_runs=oks)
    issues.update(ledger, [_found(_t(25, 13, 0))], _t(25, 13, 10), ok_runs=oks)
    e = ledger[_found(_t(25, 13, 0)).id]
    assert e.state == "open" and issues.recurrences(e) == 1
    oks = {SITES: [_t(25, 10, 30), _t(25, 13, 30)]}
    issues.update(ledger, [_found(_t(25, 13, 0))], _t(25, 13, 40), ok_runs=oks)
    assert e.state == "quiet" and e.closed_by == "1 ok run since"


def test_recurring_issue_closed_too_early_opens_again() -> None:
    """The hub ledger at 17:40: an older health run closed 43683d on "6 ok
    runs since" 16 minutes after its last sighting."""
    e = _hub_entry()
    e.history += ["2026-12-25T17:40:06 6 ok runs since", "2026-12-25T17:40:06 quiet"]
    e.state, e.closed_by, e.closed_at = (
        "quiet",
        "6 ok runs since",
        "2026-12-25T16:24:42",
    )
    before = issues.reopens(e)
    oks = {SITES: [_t(25, 16, 24), _t(25, 17, 30)]}
    issues.update({e.id: e}, [_found(_t(25, 16, 8))], _t(25, 17, 45), ok_runs=oks)
    assert e.state == "open" and not e.closed_by
    assert e.history[-1].endswith("closed too early")
    assert issues.reopens(e) == before  # not one more recurrence
    # a day of ok runs later it closes, and stays closed
    oks = {SITES: [_t(25, 17, 30)] + [_t(26, h, 10) for h in range(0, 18)]}
    issues.update({e.id: e}, [_found(_t(25, 16, 8))], _t(26, 17, 30), ok_runs=oks)
    assert e.state == "quiet" and e.closed_at == "2026-12-26T16:10:00"
    issues.update({e.id: e}, [_found(_t(25, 16, 8))], _t(26, 17, 40), ok_runs=oks)
    assert e.state == "quiet"


def test_one_off_closed_on_one_ok_run_stays_closed() -> None:
    e = Entry(
        "abc123",
        SITES,
        "timed-out",
        TEXT,
        state="quiet",
        run=True,
        last="2026-12-25T10:14:00",
        closed_by="1 ok run since",
        closed_at="2026-12-25T10:30:00",
        history=["2026-12-25T10:20:00 open", "2026-12-25T10:40:00 quiet"],
    )
    issues.update({e.id: e}, [], _t(25, 11, 0), ok_runs={SITES: [_t(25, 10, 30)]})
    assert e.state == "quiet"
