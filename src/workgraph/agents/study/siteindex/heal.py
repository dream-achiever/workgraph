# SPDX-License-Identifier: Apache-2.0
"""Hourly self-repair of the website index (ADR-0077 §39).

The `study-sites-alive` job runs every hour while the Mac is online, round
the clock; its first step is ``study site heal --scheduled``. It reads the
last ``LOOK_HOURS`` of the site jobs (`study-sites`, `study-sites-status`,
`study-sites-alive`) from the scheduler history and the index job's log,
names each failure, and repairs what a rule can repair:

- ``killed``: a run stopped at its time limit (exit 124). The step it was in
  is taken from the stack the runner prints. After ``KILLS_TO_SHRINK`` kills
  of the index job, the crawl's share of a run shrinks by a minute (never
  under ``MIN_CRAWL``), so the upkeep, doctor and sign-in after it fit;
  after ``OK_TO_GROW`` clean runs with no kill it grows back a minute at a
  time to ``siteindex_run.JOB_MINUTES`` (``crawl_minutes``).
- ``broken``: a page family the site's own server always fails (HTTP 5xx
  stored as ``network``) is given up and kept out of the queue for 30 days
  (``siteindex_broken``). Only sites whose crawl reported failed pages in the
  window are opened, so the hour costs a few small queries, not a read of
  every index.
- ``reinstall``: workgraph was reinstalled while a run ran (exit 127, an
  ImportError of a workgraph module). The runner already waits for the
  install and runs again; the healer only reports whether a run has passed
  since.
- ``offline``: deferred for want of the internet. Runs start again on the next
  network change; nothing to repair.
- ``crash``: any other failure. No rule repairs code: it is reported with its
  last line (the daily health check files it as an issue).
- stored pages: last, the hourly repair (``siteindex_repair``) applies its
  offline rules to the pages themselves (guessed paths that were only a
  shell, thin goal pages a newer page reader can read) within its time share.

Every decision goes to ``siteindex/heal.json`` (state, last actions) and
``siteindex/heal.md`` (the report). The healer never fails its job, uses no
model and changes no setting outside the index.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.core import flatname
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

LOOK_HOURS = 24
KILLS_TO_SHRINK = 2  # index runs killed in LOOK_HOURS before the crawl shrinks
MIN_CRAWL = 3.0  # minutes: the crawl never gets less than this
STEP = 1.0  # minutes taken off or given back at a time
OK_TO_GROW = 6  # clean index runs since the last change before it grows back
JOBS = ("study-sites", "study-sites-status", "study-sites-alive")
INDEX_JOB = "study-sites"
_FRAME = re.compile(r'File "[^"]*/workgraph/([^"]+)", line (\d+) in (\w+)')
_SITE_FAILED = re.compile(r"^site (\S+): read \d+, skipped \d+, failed (\d+)", re.M)
_REINSTALL = re.compile(
    r"cannot start .*/bin/python|No module named 'workgraph|"
    r"cannot import name '\w+' from 'workgraph"
)


def folder(paths: HubPaths) -> Path:
    return store.root(paths)


def _state_path(paths: HubPaths) -> Path:
    return folder(paths) / "heal.json"


def load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(_state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(paths: HubPaths, state: dict[str, Any]) -> None:
    p = _state_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(state, indent=1, sort_keys=True) + "\n")


def crawl_minutes(paths: HubPaths, default: float) -> float:
    """The crawl's share of an index run: ``default`` unless the healer
    shortened it after killed runs; never under ``MIN_CRAWL``."""
    return crawl_minutes_from(load(paths), default)


def where(tail: str) -> str:
    """``module:function`` the step was in when killed (innermost workgraph
    frame of the stack the runner printed); '' when there is none."""
    frames = _FRAME.findall(tail or "")
    if not frames:
        return ""
    mod, _, fn = frames[0]  # faulthandler prints the innermost call first
    return f"{flatname.stem(mod)}:{fn}"  # the flat name across ADR-0110


def kind(run: Any) -> str:
    """killed | reinstall | offline | crash | ok for one scheduler run."""
    if run.status == "deferred":
        return "offline" if any("network" in d for d in run.deferred) else "held"
    if run.status in ("ok", "skipped", "review"):
        return "ok"
    if run.exit == 124:
        return "killed"
    if run.exit == 127 or _REINSTALL.search(run.tail or ""):
        return "reinstall"
    return "crash"


def _last_line(tail: str) -> str:
    rows = [r.strip() for r in (tail or "").splitlines() if r.strip()]
    return rows[-1][:200] if rows else ""


def _failed_hosts(paths: HubPaths, since: dt.datetime) -> Counter[str]:
    """Pages failed per site in the index job's runs since ``since``."""
    from workgraph.agents.health import evidence

    p = evidence.job_log_dir(paths) / f"{INDEX_JOB}.log"
    try:
        size = p.stat().st_size
        with p.open("rb") as fh:  # the log grows to megabytes: read its end
            fh.seek(max(0, size - 4_000_000))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return Counter()
    out: Counter[str] = Counter()
    for block in evidence.parse_job_log(INDEX_JOB, text):
        if block.at < since:  # when the step ended
            continue
        for host, n in _SITE_FAILED.findall(block.body):
            out[host] += int(n)
    return out


def _budget(
    state: dict[str, Any], runs: list[Any], default: float, now: dt.datetime
) -> str:
    """Shrink or grow the crawl's share; the action line or ''."""
    cur = min(default, max(MIN_CRAWL, float(state.get("crawl_minutes", default))))
    never = dt.datetime.min  # noqa: DTZ901 - sentinel compared with naive stamps
    changed = _when(state.get("crawl_changed")) or never
    index = [r for r in runs if r.job == INDEX_JOB]
    kills = [r for r in index if kind(r) == "killed"]
    new_kills = [r for r in kills if r.start > changed]
    if len(kills) >= KILLS_TO_SHRINK and new_kills and cur > MIN_CRAWL:
        nxt = max(MIN_CRAWL, cur - STEP)
        state["crawl_minutes"], state["crawl_changed"] = nxt, now.isoformat()
        return (
            f"crawl share {cur:g} -> {nxt:g} min: {len(kills)} index runs "
            f"killed in {LOOK_HOURS} h"
        )
    # clean runs since the last change and the last kill: at the floor a kill
    # changes nothing, so one more kill blocked growth for a whole day while
    # 20 clean runs passed (2026-12-23)
    since = max([changed, *(r.start for r in new_kills)])
    clean = [r for r in index if r.start > since and kind(r) == "ok"]
    if cur < default and len(clean) >= OK_TO_GROW:
        nxt = min(default, cur + STEP)
        state["crawl_minutes"], state["crawl_changed"] = nxt, now.isoformat()
        if nxt >= default:
            state.pop("crawl_minutes", None)
        return f"crawl share {cur:g} -> {nxt:g} min: {len(clean)} clean runs"
    return ""


def _when(raw: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def _families(paths: HubPaths, hosts: Counter[str], today: dt.date) -> list[str]:
    from workgraph.agents.study.siteindex import broken

    out = []
    have = set(store.hosts(paths))
    for host, n in hosts.most_common():
        if host not in have or n < broken.MIN_PAGES:
            continue
        try:
            with store.connect(paths, host, create=False) as con:
                got = broken.learn(con, today)
        except Exception as exc:  # one site's index never stops the healer
            _report.exception(
                "study-sites", "_families", exc, handled=_report.Handled.ISOLATE
            )
            out.append(f"{host}: not checked ({type(exc).__name__})")
            continue
        for shape, pages in got["shapes"].items():
            out.append(
                f"{host}: {broken.label(shape)} fails on the site's server "
                f"({pages} pages): given up {got['gaveup']}, out of the queue "
                f"{got['dequeued']}; not queued for {broken.KEEP_DAYS} days"
            )
    return out


def run(
    paths: HubPaths,
    now: dt.datetime | None = None,
    default_minutes: float | None = None,
    repair_seconds: float | None = None,
) -> dict[str, Any]:
    """One heal pass; returns what it saw and did (also saved and written
    to ``heal.md``). It ends with the hourly repair of stored pages
    (``siteindex_repair``; ``repair_seconds`` 0 leaves it out)."""
    from workgraph.agents.health import evidence
    from workgraph.agents.study.siteindex import run as siteindex_run

    now = now or clock.local()
    default = default_minutes or siteindex_run.JOB_MINUTES
    since = now - dt.timedelta(hours=LOOK_HOURS)
    runs = [r for r in evidence.load_runs(paths, since) if r.job in JOBS]
    state = load(paths)
    seen: list[dict[str, Any]] = []
    for r in runs:
        k = kind(r)
        if k == "ok":
            continue
        seen.append(
            {
                "job": r.job,
                "start": r.start.isoformat(timespec="seconds"),
                "kind": k,
                "where": where(r.tail) if k == "killed" else "",
                "line": "" if k in ("offline", "held") else _last_line(r.tail),
            }
        )
    actions: list[str] = []
    if line := _budget(state, runs, default, now):
        actions.append(line)
    actions += _families(paths, _failed_hosts(paths, since), now.date())
    index = [r for r in runs if r.job == INDEX_JOB]
    last_ok = max((r.start for r in index if kind(r) == "ok"), default=None)
    you = []
    for item in seen:
        if item["kind"] == "crash":
            you.append(f"{item['job']} {item['start']}: {item['line']}")
        if item["kind"] == "reinstall" and (
            last_ok is None or last_ok.isoformat() < item["start"]
        ):
            you.append(
                f"{item['job']} {item['start']}: workgraph was reinstalled "
                "mid-run and no index run has passed since"
            )
    state |= {
        "last": now.isoformat(timespec="seconds"),
        "seen": seen[-40:],
        "actions": actions,
        "needs_you": you,
        "crawl_minutes_now": crawl_minutes_from(state, default),
    }
    history = [
        *state.get("history", []),
        *({"at": now.isoformat(timespec="seconds"), "action": a} for a in actions),
    ]
    state["history"] = history[-200:]
    _save(paths, state)
    out = {
        "runs": len(runs),
        "failures": Counter(i["kind"] for i in seen),
        "killed_in": Counter(i["where"] for i in seen if i["kind"] == "killed"),
        "actions": actions,
        "needs_you": you,
        "last_ok": last_ok.isoformat(timespec="seconds") if last_ok else "",
        "crawl_minutes": crawl_minutes_from(state, default),
    }
    out["repair"] = _repair(paths, now, repair_seconds)
    report(paths, out, now)
    return out


def _repair(paths: HubPaths, now: dt.datetime, seconds: float | None) -> dict[str, Any]:
    """The hourly repair of stored pages (``siteindex_repair``); its failure
    never fails the heal. ``seconds`` 0 skips it."""
    from workgraph.agents.study.siteindex import repair

    if seconds is not None and seconds <= 0:
        return {}
    try:
        if seconds is None:
            return repair.run(paths, now, old_seconds=repair.OLD_SECONDS)
        return repair.run(paths, now, seconds)
    except Exception as exc:
        _report.exception("study-sites-alive", "repair", exc)
        return {}


def crawl_minutes_from(state: dict[str, Any], default: float) -> float:
    try:
        got = float(state.get("crawl_minutes", default))
    except (TypeError, ValueError):
        return default
    return min(default, max(MIN_CRAWL, got))


def lines(out: dict[str, Any]) -> list[str]:
    fails = out["failures"]
    head = f"site heal: {out['runs']} site-job runs in the last {LOOK_HOURS} h; " + (
        ", ".join(f"{k} {n}" for k, n in sorted(fails.items()))
        if fails
        else "no failures"
    )
    rows = [head]
    if out["killed_in"]:
        rows.append(
            "  killed in: "
            + ", ".join(
                f"{w or 'unknown step'} {n}" for w, n in out["killed_in"].items()
            )
        )
    rows.append(f"  crawl share of an index run: {out['crawl_minutes']:g} min")
    if out["last_ok"]:
        rows.append(f"  last good index run: {out['last_ok']}")
    for a in out["actions"]:
        rows.append(f"  fixed: {a}")
    for y in out["needs_you"]:
        rows.append(f"  needs a code change or you: {y}")
    if not out["actions"] and not out["needs_you"]:
        rows.append("  nothing to repair")
    if out.get("repair"):
        from workgraph.agents.study.siteindex import repair

        rows += repair.lines(out["repair"])
    return rows


def report(paths: HubPaths, out: dict[str, Any], now: dt.datetime) -> Path:
    p = folder(paths) / "heal.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = [f"# Site index heal {now.isoformat(timespec='minutes')}", ""]
    body += [r.strip() if r.startswith("  ") else r for r in lines(out)]
    write_text_atomic(p, "\n".join(body) + "\n")
    return p
