# SPDX-License-Identifier: Apache-2.0
"""workgraph.clock (ADR-0103): one "now", aware, DST- and zone-safe."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import textwrap

import pytest

from workgraph import clock


def test_now_and_utcnow_are_aware_and_the_same_moment() -> None:
    n, u = clock.now(), clock.utcnow()
    assert n.tzinfo is not None and u.utcoffset() == dt.timedelta(0)
    assert abs((u - n).total_seconds()) < 5


def test_local_and_today_match_the_old_naive_calls() -> None:
    old = dt.datetime.now()
    new = clock.local()
    assert new.tzinfo is None and abs((new - old).total_seconds()) < 5
    assert clock.today() == dt.date.today()
    assert clock.local_at(1_700_000_000) == dt.datetime.fromtimestamp(1_700_000_000)
    assert clock.date_at(1_700_000_000) == dt.date.fromtimestamp(1_700_000_000)


def test_injected_time_drives_every_function() -> None:
    at = dt.datetime(2026, 12, 19, 15, 10, 8)
    assert clock.local(at) == at
    assert clock.today(at) == dt.date(2026, 12, 19)
    assert clock.now(at).replace(tzinfo=None) == at
    assert clock.local(at).isoformat(timespec="seconds") == "2026-12-19T15:10:08"


def test_parse_reads_old_naive_and_new_aware_stamps() -> None:
    old = clock.parse("2026-12-19T15:10:08")  # as written before ADR-0103
    assert old.tzinfo is not None and old.replace(tzinfo=None).hour == 15
    new = clock.parse("2026-12-19T09:40:08+00:00")
    assert new.utcoffset() == dt.timedelta(0)
    assert clock.parse("2026-12-19T09:40:08Z") == new
    with pytest.raises(ValueError):
        clock.parse("yesterday")


def test_strptime_local_is_naive_wall_time() -> None:
    got = clock.strptime_local("19/12/2026 15:10", "%d/%m/%Y %H:%M")
    assert got == dt.datetime(2026, 12, 19, 15, 10) and got.tzinfo is None


def _in_zone(tz: str, code: str) -> dict[str, str]:
    """Run ``code`` in a fresh Python with ``TZ=tz``; it prints a JSON object."""
    env = dict(os.environ, TZ=tz)
    out = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    data: dict[str, str] = json.loads(out.stdout)
    return data


def test_dst_end_in_berlin_counts_the_repeated_hour() -> None:
    """Last Sunday of October 2026: 03:00 CEST becomes 02:00 CET."""
    got = _in_zone(
        "Europe/Berlin",
        """
        import json, datetime as dt
        from workgraph import clock
        a = clock.parse("2026-10-25T01:30:00")   # CEST, +02:00
        b = clock.parse("2026-10-25T03:30:00")   # CET,  +01:00
        naive = dt.datetime(2026, 10, 25, 3, 30) - dt.datetime(2026, 10, 25, 1, 30)
        print(json.dumps({"aware": str(b - a), "naive": str(naive),
                          "a": a.isoformat(), "b": b.isoformat(),
                          "line": clock.now_line(dt.datetime(2026, 10, 25, 3, 30))}))
        """,
    )
    assert got["aware"] == "3:00:00"  # what really passed
    assert got["naive"] == "2:00:00"  # what naive wall times claim
    assert got["a"].endswith("+02:00") and got["b"].endswith("+01:00")
    assert "CET (UTC+01:00)" in got["line"]


def test_a_zone_change_keeps_the_moment_and_moves_the_wall_time() -> None:
    """A stamp written in Kolkata and read after moving to Berlin."""
    code = """
        import json
        from workgraph import clock
        at = clock.parse("2026-12-19T15:10:08+05:30")
        print(json.dumps({"utc": clock.utcnow(at).isoformat(),
                          "local": clock.local(at).isoformat(),
                          "naive": clock.parse("2026-12-19T15:10:08").isoformat()}))
        """
    kolkata = _in_zone("Asia/Kolkata", code)
    berlin = _in_zone("Europe/Berlin", code)
    assert kolkata["utc"] == berlin["utc"] == "2026-12-19T09:40:08+00:00"
    assert kolkata["local"] == "2026-12-19T15:10:08"
    assert berlin["local"] == "2026-12-19T10:40:08"
    assert kolkata["naive"].endswith("+05:30") and berlin["naive"].endswith("+01:00")


def test_localmodels_clock_still_works_for_adr_0078_callers() -> None:
    from workgraph.agents.localmodels import clock as lm

    at = dt.datetime(2026, 1, 2, 3, 4)
    assert lm.now_line(now=at) == clock.now_line(at)
    assert lm.stamp("x", now=at) == clock.stamp("x", at)
