# SPDX-License-Identifier: Apache-2.0
"""Phase 2: each failure gets a named cause through the remedies table."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import health_hub
from health_hub import LEADS_TAIL, NOW
from workgraph.agents.context import HubPaths
from workgraph.agents.health import causes
from workgraph.agents.health import run as health_run
from workgraph.agents.health.evidence import Block, parse_generate_log, parse_job_log
from workgraph.agents.schedule import remedies


def _causes(paths: HubPaths) -> list[causes.Cause]:
    return health_run.run(paths, now=NOW, fix=False, notify=False).causes


def test_career_leads_2026_12_10_1220_is_a_reinstall_mid_run(tmp_path: Path) -> None:
    """History of that day kept no tail; the job log block supplies it."""
    found = [c for c in _causes(health_hub.make(tmp_path)) if c.job == "career-leads"]
    assert len(found) == 1
    c = found[0]
    assert (c.name, f"{c.at:%Y-%m-%d %H:%M}") == ("updated-mid-run", "2026-12-10 12:20")
    assert "No module named 'mcp.server.experimental.task_scope'" in c.evidence


def test_lock_wait_behind_office_queue_is_named(tmp_path: Path) -> None:
    names = {(c.job, c.name) for c in _causes(health_hub.make(tmp_path))}
    assert ("study", "lock-wait-office-queue") in names


def test_429_loop_false_offline_and_dead_domain(tmp_path: Path) -> None:
    found = _causes(health_hub.make(tmp_path))
    by = {c.name: c for c in found}
    assert by["http-429-loop"].evidence == "4 x HTTP 429 from lwn.net"
    offline = sorted((c.job, str(c.day)) for c in found if c.name == "false-offline")
    # 12-08: "bookmarks: offline" next to a git push; 12-10: one site "network down"
    assert offline == [("study", "2026-12-08"), ("study-sites", "2026-12-10")]
    assert by["dead-domain"].evidence == "javatpoint.com did not resolve on 3 day(s)"


def test_health_md_lists_the_three_real_failures_on_its_own(tmp_path: Path) -> None:
    res = health_run.run(health_hub.make(tmp_path), now=NOW, fix=False, notify=False)
    text = res.path.read_text(encoding="utf-8")
    assert "2026-12-08 study-pack: no pack" in text
    assert "updated-mid-run" in text and "2026-12-10 12:20" in text
    assert "study waited 2 h 41 min behind office-queue" in text


def test_remedy_rows_are_specific(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    one_429 = "sites: x: HTTPError: HTTP Error 429: slow down"
    assert remedies.match(paths, one_429) is None  # one 429 is not a loop
    assert remedies.match(paths, one_429 * 3).name == "http-429-loop"  # type: ignore[union-attr]
    assert remedies.match(paths, "bookmarks: offline") is None
    assert remedies.match(paths, LEADS_TAIL).name == "updated-mid-run"  # type: ignore[union-attr]
    # older rows still win over the new ones
    assert (
        remedies.match(paths, "could not resolve host; cannot resolve a.com").name
        == "network"
    )  # type: ignore[union-attr]
    assert [r.name for r in remedies.match_all(paths, "[timed out after 720s]")] == [
        "timed-out"
    ]
    assert remedies.named(paths, "dead-domain") is not None


def test_log_parsers_keep_end_stamp_exit_and_writer_blocks() -> None:
    blocks = parse_job_log("career-leads", health_hub.LOGS["career-leads"])
    assert [(f"{b.at:%H:%M:%S}", b.exit) for b in blocks] == [
        ("12:20:31", 1),
        ("21:55:00", 0),
    ]
    gen = parse_generate_log(health_hub.GENERATE)
    assert len(gen) == 1 and gen[0].at == dt.datetime(2026, 12, 10, 15, 6, 56)


def test_dead_hosts_counts_days_not_lines() -> None:
    day = dt.datetime(2026, 12, 10, 9)
    body = "sites: a.com: cannot resolve\nsites: a.com: cannot resolve\n"
    out = causes.dead_hosts(
        [Block("study", day, body=body), Block("study", day, body=body)]
    )
    assert out == {"a.com": {day.date()}}


def test_offline_hours_before_the_run_worked_again_is_a_real_outage() -> None:
    # 2026-12-15: offline at 19:04 while the Mac slept, pushed at 20:13
    slept = (
        "[19:04:07] bookmarks: offline; the rest wait for the next run\n"
        "[20:13:41] note /x/daily-study/a.md (committed, pushed)\n"
    )
    assert causes._contradicted(slept) is None
    near = slept.replace("[20:13:41]", "[19:06:00]")
    assert causes._contradicted(near) == slept.splitlines()[0]
    untimed = "bookmarks: offline\nsite a: read 3, skipped 0\n"
    assert causes._contradicted(untimed) == "bookmarks: offline"


def test_macos_dns_failure_is_a_network_cause(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    uv_tail = (
        "error: Request failed after 3 retries in 11.3s\n"
        "  cause: dns error\n  cause: error resolving DNS\n"
        "  cause: failed to lookup address information: nodename nor servname "
        "provided, or not known\n"
    )
    assert remedies.match(paths, uv_tail).name == "network"  # type: ignore[union-attr]


def test_the_error_line_is_never_a_markdown_fence_or_blank_punctuation() -> None:
    """A step whose report ends in a fenced block gave the issue the text
    "```" (campaign-ai-dlc.deployed-ref-sync, 2026-12-16)."""
    tail = (
        "$ codekb_sync.py --apply  -> exit 2\n"
        "    CodeKB: NOT_REACHABLE /spaces 401 (sign in again)\n"
        "```\n\n---\n"
    )
    assert causes._evidence(tail) == "CodeKB: NOT_REACHABLE /spaces 401 (sign in again)"
    assert causes._evidence("```\n") == "(no output kept)"
    assert causes._evidence("all good\n") == "all good"  # unchanged


def _false_offline(tmp_path: Path, text: str) -> bool:
    found = remedies.match_all(HubPaths(tmp_path), text)
    return any(r.name == "false-offline" for r in found)


def test_connection_lost_mid_run_is_not_a_false_offline(tmp_path: Path) -> None:
    # study-sites 2026-12-26 05:33: pages read, then the run's own internet
    # probe failed ("the internet is down"), then "still offline"
    real_drop = (
        "site citusdata.com: read 33, skipped 0, failed 0\n"
        "site index: the internet is down; waiting for it\n"
        "site index: still offline; the next run goes on from here\n"
    )
    assert not _false_offline(tmp_path, real_drop)


def test_offline_said_without_a_failed_probe_is_still_false_offline(
    tmp_path: Path,
) -> None:
    one_site = "site a.org: read 3, skipped 0\nsite b.org: network down\n"
    assert _false_offline(tmp_path, one_site)
    read_after = (
        "site index: still offline; the next run goes on from here\n"
        "site c.org: read 4, skipped 0\n"
    )
    assert _false_offline(tmp_path, read_after)
