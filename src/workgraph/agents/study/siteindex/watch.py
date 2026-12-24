# SPDX-License-Identifier: Apache-2.0
"""Site index watch: log, audit, monitor, alert and fix, every hour.

Run by the hourly ``health watch`` tick (and ``study site watch``), so it
also runs offline: an offline or asleep stretch is part of what it logs.

1. **log** - every closed hour and day of the site index becomes a summary
   (``siteindex_watch_log``); weeks and months are built from days, years
   from months, so a year is judged after the raw logs are gone;
2. **audit** - each period is compared with the one before it: failure
   kinds that are new, sub-features (crawl, doctor, page audit, sign-in,
   alive check, heal, cards, upkeep) that fail or are stopped more, runs
   killed at the time limit, fewer pages read and why, more failed pages,
   an index run that read nothing, a day with no index run, a doctor or an
   alive check that did not run, an index that shrank;
3. **monitor** - reports in ``<study>/siteindex/watch/<kind>/<key>.md`` and
   the latest of each kind in ``~/.agents/pending/site-index-periods.md``;
4. **alert** - findings join the health watch's one banner per period;
5. **fix** - killed or failing runs start the site healer at once
   (``siteindex_heal``: a shorter crawl share, page families a server
   always fails), every other cause names the automatic repair that
   already handles it, and what only the developer can do (a code fault,
   a step that never runs) becomes one ``agents todo`` step per kind.

No model, no network, no code or config edits.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.health import periods as P
from workgraph.agents.study.siteindex import store
from workgraph.agents.study.siteindex import watch_log as L
from workgraph.state import read_json, write_text_atomic

CAPS = {"hour": 48, "day": 31, "week": 5, "month": 2, "year": 1}
NEW_KIND_DAYS = 7
HOUR_BURST = 3  # failed runs or sub-features in one hour that alert
KILLS_ALERT = 2  # index runs killed at the time limit in one hour
WORSE_MIN = 3
WORSE_RATIO = 1.5
READ_DROP = 0.5  # pages read under this share of the period before
READ_MIN = 100  # ... when the period before read at least this many
FAILED_UP = 2.0  # failed pages this many times the period before
FAILED_MIN = 50
STALL_RUNS = 6  # ok index runs in a day that read no page
SHRINK = 0.05  # indexed pages down by more than this share
NO_RUN_IDLE_H = 20  # a day with no index run alerts unless offline/asleep this long
HEAL_GAP_MIN = 30  # the healer is started at most this often by the watch
ALWAYS_TELL = ("week", "month", "year")

Post = Callable[[str, str], bool]
AddTodo = Callable[[str, str, str], tuple[str, bool]]

# finding -> who fixes it and how ("auto" = workgraph, 24x7)
FIX: dict[str, tuple[str, str]] = {
    "new": (
        "auto",
        "the scheduler retries; the hourly healer learns failing page families",
    ),
    "killed": (
        "auto",
        "the healer shortens the crawl's share after killed runs and grows it "
        "back after clean ones",
    ),
    "burst": ("auto", "the healer runs now; the scheduler retries the job"),
    "worse": (
        "auto",
        "the healer runs now; each part checks the time left and resumes next run",
    ),
    "read": (
        "auto",
        "see the causes: offline and asleep end by themselves, the rest is retried",
    ),
    "failed": (
        "auto",
        "failed pages are read again (render, feed, archive) after 1, 7 and 30 days",
    ),
    "stall": (
        "you",
        "index runs finish but read nothing: read the job log, then "
        "`study site status`",
    ),
    "norun": (
        "you",
        "no index run all day while online: "
        "`workgraph agents schedule status study-sites`",
    ),
    "doctor": (
        "auto",
        "the doctor's audit resumes next run; if it never ends: "
        "`study site doctor --show`",
    ),
    "alive": (
        "you",
        "the hourly alive check did not run: "
        "`workgraph agents schedule status study-sites-alive`",
    ),
    "shrink": (
        "you",
        "fewer pages indexed than the day before (a goal change hides "
        "off-goal pages): `study site status`",
    ),
    "code": (
        "you",
        "a code fault (not a time limit or the network): the error is in the report",
    ),
}
TRANSIENT = ("timeout", "stopped", "exit:124", "exit:137", "exit:143", "Interrupted")
TODO_KINDS = ("stall", "norun", "alive", "code")


# ---- evidence --------------------------------------------------------------------
@dataclass
class Evidence:
    events: list[dict[str, Any]]
    history: list[dict[str, Any]]
    oldest: str
    paths: HubPaths
    now: dt.datetime
    since: dt.date | None = None
    _daily: dict[str, Any] | None = field(default=None, repr=False)

    @classmethod
    def read(cls, paths: HubPaths, since: dt.date, now: dt.datetime) -> Evidence:
        from workgraph.agents.health import watch

        ev = watch.Evidence.read(paths, since)
        keep = [e for e in ev.events if e.get("job") in L.JOBS]
        hist = [r for r in ev.history if r.get("job") in L.JOBS]
        return cls(keep, hist, ev.oldest, paths, now, since)

    def daily(self, day: str) -> Any | None:
        """The day's pages and idle causes (``siteindex_daily.Day``), read
        once per tick from ``since`` (pages outlast the run logs)."""
        if self._daily is None:
            self._daily = {}
            if self.since or self.oldest:
                from workgraph.agents.study.siteindex import daily as siteindex_daily

                first = self.since or dt.date.fromisoformat(self.oldest[:10])
                n = min(400, (self.now.date() - first).days + 1)
                try:
                    rows = siteindex_daily.days(self.paths, n, now=self.now)
                except Exception:  # the log still lands without pages
                    _report.exception("study-sites", "daily")
                    rows = []
                self._daily = {r.day: r for r in rows}
        return self._daily.get(day)


def build(
    paths: HubPaths, kind: str, key: str, ev: Evidence, save: bool = True
) -> L.Summary:
    """One period: stored if closed and kept, else built (and saved)."""
    start, end = P.bounds(kind, key)
    closed = end <= ev.now
    if closed and (got := L.load(paths, kind, key)) is not None:
        return got
    if kind in ("hour", "day"):
        s = L.summarise(kind, key, ev.events, ev.history, ev.now)
        # the schedule history reaches this period: "no run" means no run
        s["logged"] = bool(ev.history) and str(ev.history[0].get("started")) < (
            end.isoformat()
        )
        if kind == "day" and (row := ev.daily(key)) is not None:
            L.add_day(s, row, L.totals_of(L.snapshot(paths, key)))
        quiet = not s["jobs"] and not s["subs"] and not s["pages"]["read"]
        if quiet and (not ev.oldest or ev.oldest > start.isoformat()):
            s["missing"] = [key]
    else:
        child, keys = P.children(kind, key, ev.now)
        parts, missing = [], []
        for k in keys:
            got = build(paths, child, k, ev, save)
            (missing.append(k) if got.get("missing") == [k] else parts.append(got))
        s = L.combine(kind, key, parts, missing)
        s["partial"] = s["partial"] or not closed
    if closed and save and not s.get("missing"):
        L.save(paths, s)
    return s


# ---- audit -----------------------------------------------------------------------
def _sub_bad(row: dict[str, Any]) -> int:
    return int(row.get("failed", 0)) + int(row.get("stopped", 0))


def killed(s: L.Summary) -> int:
    """Runs the scheduler stopped at their time limit."""
    return sum(
        int(v.get("failed", 0))
        for k, v in s["subs"].items()
        if k.endswith("(scheduler)")
    )


def _ran(s: L.Summary, tail: str) -> int:
    return sum(
        int(v["runs"]) - int(v["failed"]) - int(v["stopped"])
        for k, v in s["subs"].items()
        if k.endswith(tail)
    )


def is_code(text: str) -> bool:
    """A fault in the code, not a time limit, the network or a reinstall
    that swapped the files under a running job (``siteindex_heal``)."""
    from workgraph.agents.study.siteindex import heal as siteindex_heal

    if siteindex_heal._REINSTALL.search(text):
        return False
    return not any(t in text for t in TRANSIENT) and "network" not in text.lower()


def compare(
    cur: L.Summary, prev: L.Summary | None, seen: set[str], logged: bool
) -> list[dict[str, str]]:
    """Findings ``{kind, text, who, how}``, most urgent first."""
    out: list[dict[str, str]] = []

    def say(kind: str, text: str) -> None:
        who, how = FIX[kind]
        out.append({"kind": kind, "text": text, "who": who, "how": how})

    prev = prev or L.empty(cur["kind"], P.prev_key(cur["kind"], cur["key"]))
    had = bool(prev["jobs"] or prev["subs"])  # the period before has run logs
    known = logged or had
    for fp, row in cur["fps"].items():
        if known and fp not in prev["fps"] and fp not in seen:
            kind = "code" if is_code(row["text"]) else "new"
            if "time limit" in row["text"]:
                kind = "killed"
            say(kind, f"new failure x{row['count']}: {row['text']}")
    n = killed(cur)
    if cur["kind"] == "hour":
        if n >= KILLS_ALERT:
            say("killed", f"{n} run(s) killed at the time limit this hour")
        if (bad := L.bad_runs(cur)) >= HOUR_BURST:
            say("burst", f"{bad} failed runs or parts this hour")
        return out
    if had and n >= WORSE_MIN and n >= WORSE_RATIO * max(killed(prev), 1):
        say("killed", f"{killed(prev)} -> {n} run(s) killed at the time limit")
    for sub, row in sorted(cur["subs"].items()):
        if not had or sub.endswith("(scheduler)"):
            continue
        a, b = _sub_bad(prev["subs"].get(sub, {})), _sub_bad(row)
        if b >= WORSE_MIN and b >= WORSE_RATIO * max(a, 1):
            say("worse", f"{sub}: {a} -> {b} failed or stopped")
    if cur.get("days_with_pages"):
        _pages(cur, prev, say)
    return out


def _pages(cur: L.Summary, prev: L.Summary, say: Callable[[str, str], None]) -> None:
    read, before = cur["pages"]["read"], prev["pages"]["read"]
    whole = not cur.get("partial")
    if whole and before >= READ_MIN and read < READ_DROP * before:
        idle = ", ".join(
            f"{k} {v:g} h" for k, v in sorted(cur["idle"].items()) if v >= 0.5
        )
        say(
            "read",
            f"pages read {before} -> {read}" + (f" (idle: {idle})" if idle else ""),
        )
    f, fb = L.failed_pages(cur), L.failed_pages(prev)
    if prev.get("days_with_pages") and f >= FAILED_MIN and f >= FAILED_UP * max(fb, 1):
        kinds = ", ".join(
            f"{k} {v}"
            for k, v in sorted(cur["pages"]["failed"].items(), key=lambda kv: -kv[1])
        )
        say("failed", f"failed pages {fb} -> {f} ({kinds})")
    if cur["kind"] != "day":
        return
    ok_runs = L.index_runs(cur, "ok")
    if whole and ok_runs >= STALL_RUNS and read == 0:
        say("stall", f"{ok_runs} index runs ended ok and read no page")
    idle = cur["idle"].get("offline", 0) + cur["idle"].get("asleep", 0)
    if whole and cur.get("logged") and not L.index_runs(cur) and idle < NO_RUN_IDLE_H:
        say("norun", f"no index run all day (offline or asleep {idle:g} h)")
    if (
        whole
        and ok_runs
        and not _ran(cur, "site-doctor/daily")
        and _ran(prev, "site-doctor/daily")
    ):
        say("doctor", "the site doctor did not finish its daily part")
    alive = cur["jobs"].get("study-sites-alive", {}).get("ok", 0)
    if whole and ok_runs and not alive and prev["jobs"].get("study-sites-alive"):
        say("alive", "the hourly alive check and heal did not run")
    t, tb = cur.get("totals", {}).get("ok", 0), prev.get("totals", {}).get("ok", 0)
    if cur.get("totals") and tb and t < (1 - SHRINK) * tb:  # no snapshot: unknown
        say("shrink", f"indexed pages {tb} -> {t}")


def headline(s: L.Summary) -> str:
    runs = s["jobs"].get(L.INDEX_JOB, {})
    bits = [
        f"index runs {sum(runs.values())} (ok {runs.get('ok', 0)}, failed "
        f"{runs.get('failed', 0)}, offline {runs.get('deferred', 0)})",
        f"killed {killed(s)}",
        f"failed parts {L.bad_runs(s)}",
    ]
    if s.get("days_with_pages"):
        p = s["pages"]
        bits.append(
            f"pages read {p['read']}, failed {L.failed_pages(s)}, healed {p['healed']}"
        )
    if s.get("totals"):
        bits.append(f"indexed {s['totals'].get('ok', 0)}")
    return f"site index {s['kind']} {s['key']}: " + ", ".join(bits)


# ---- monitor: the report ----------------------------------------------------------
def render(s: L.Summary, prev: L.Summary | None, found: list[dict[str, str]]) -> str:
    part = " (so far)" if s.get("partial") else ""
    lines = [f"# Site index {s['kind']} {s['key']}{part}", "", headline(s), ""]
    if s.get("missing"):
        lines += [
            f"No logs kept for: {', '.join(s['missing'][:8])}"
            + (" ..." if len(s["missing"]) > 8 else ""),
            "",
        ]
    if s["kind"] in ALWAYS_TELL:
        lines += [f"Days with a failure: {len(s['fail_days'])} of {s['parts']}.", ""]
    lines += ["## Findings", ""]
    lines += [f"- [{f['who']}] {f['text']}: {f['how']}" for f in found] or [
        "(nothing new: all as before or better)"
    ]
    lines += [
        "",
        "## Jobs",
        "",
        "| job | " + " | ".join(("ok", "failed", "deferred")) + " |",
        "|---|---|---|---|",
    ]
    for job in L.JOBS:
        st = s["jobs"].get(job, {})
        lines.append(
            f"| {job} | {st.get('ok', 0)} | {st.get('failed', 0)} "
            f"| {st.get('deferred', 0)} |"
        )
    lines += [
        "",
        "## Parts (sub-features)",
        "",
        "| part | runs | failed | stopped | before | longest s |",
        "|---|---|---|---|---|---|",
    ]
    pf = (prev or {}).get("subs", {})
    for sub, r in sorted(s["subs"].items(), key=lambda kv: (-_sub_bad(kv[1]), kv[0])):
        before = _sub_bad(pf[sub]) if sub in pf else "-"
        lines.append(
            f"| {sub} | {r['runs']} | {r['failed']} | {r['stopped']} "
            f"| {before} | {r['max_secs']:g} |"
        )
    if s.get("days_with_pages"):
        p = s["pages"]
        lines += [
            "",
            "## Pages",
            "",
            f"- read {p['read']}, healed by a retry {p['healed']}, "
            f"failed {L.failed_pages(s)}"
            + (
                " ("
                + ", ".join(f"{k} {v}" for k, v in sorted(p["failed"].items()))
                + ")"
                if p["failed"]
                else ""
            ),
        ]
        if s["idle"]:
            lines.append(
                "- idle hours: "
                + ", ".join(f"{k} {v:g}" for k, v in sorted(s["idle"].items()))
            )
        if s["stops"]:
            top = sorted(s["stops"].items(), key=lambda kv: -kv[1])[:5]
            lines.append("- slices ended: " + "; ".join(f"{k} {v}" for k, v in top))
        lines.append(
            f"- unreachable sites {s['unreachable']}, "
            f"sign-in timeouts {s['signin_timeouts']}"
        )
        if s.get("totals"):
            t = s["totals"]
            lines.append(
                f"- index: {t.get('sites', 0)} sites, {t.get('ok', 0)} pages indexed, "
                f"{t.get('queued', 0)} waiting, {t.get('failed', 0)} failed"
            )
    lines += ["", "## Failure kinds", ""]
    lines += [
        f"- `{fp}` x{r['count']} (last {str(r['last'])[:16]}): {r['text']}"
        for fp, r in s["fps"].items()
    ] or ["(none)"]
    lines += [
        "",
        "More: `workgraph agents study site status --days 7`, "
        "`study site heal --show`, `study site doctor --show`.",
    ]
    return "\n".join(lines) + "\n"


# ---- one tick ---------------------------------------------------------------------
@dataclass
class Tick:
    built: dict[str, list[str]] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    todos: list[str] = field(default_factory=list)
    heads: dict[str, str] = field(default_factory=dict)


def index_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "site-index-periods.md"


def _state_path(paths: HubPaths) -> Path:
    return L.folder(paths) / "state.json"


def _state(paths: HubPaths) -> dict[str, Any]:
    try:
        data = read_json(_state_path(paths), default={})
    except OSError:
        data = {}
    data = data if isinstance(data, dict) else {}
    for k in ("last", "told", "heads"):
        data.setdefault(k, {})
    return data


def _save_state(paths: HubPaths, data: dict[str, Any]) -> None:
    p = _state_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def seen_before(paths: HubPaths, s: L.Summary, ev: Evidence, save: bool) -> set[str]:
    start = P.bounds(s["kind"], s["key"])[0]
    out: set[str] = set()
    for n in range(1, NEW_KIND_DAYS + 1):
        out |= set(
            build(
                paths, "day", P.key_of("day", start - dt.timedelta(days=n)), ev, save
            ).get("fps", {})
        )
    if s["kind"] == "hour":
        t = P.start_of("day", start)
        while t < start:
            out |= set(
                build(paths, "hour", P.key_of("hour", t), ev, save).get("fps", {})
            )
            t += dt.timedelta(hours=1)
    return out


def report(
    paths: HubPaths, kind: str, key: str, ev: Evidence, write: bool = True
) -> tuple[L.Summary, list[dict[str, str]], str]:
    s = build(paths, kind, key, ev, save=write)
    prev = build(paths, kind, P.prev_key(kind, key), ev, save=write)
    logged = bool(ev.oldest) and ev.oldest < P.bounds(kind, key)[0].isoformat()
    found = compare(s, prev, seen_before(paths, s, ev, write), logged)
    text = render(s, prev, found)
    if write and not s.get("partial"):
        path = L.file(paths, kind, key, "md")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, text)
    return s, found, text


def enabled(paths: HubPaths) -> bool:
    """Only on a hub that has a site index."""
    return store.root(paths).is_dir()


def tick(
    paths: HubPaths,
    now: dt.datetime | None = None,
    *,
    fix: bool = True,
    heal_run: Callable[[HubPaths, dt.datetime], Any] | None = None,
    add_todo: AddTodo | None = None,
) -> Tick:
    """Log, audit, report and fix the closed periods since the last tick.
    Alerts are returned (the caller sends one banner for everything)."""
    now = now or clock.local()
    out = Tick()
    if not enabled(paths):
        return out
    st = _state(paths)
    todo = {k: P.closed_since(k, st["last"].get(k), now, CAPS[k]) for k in P.KINDS}
    oldest = min(
        (P.bounds(k, P.prev_key(k, keys[0]))[0] for k, keys in todo.items() if keys),
        default=P.start_of("hour", now),
    )
    ev = Evidence.read(
        paths, (oldest - dt.timedelta(days=NEW_KIND_DAYS + 1)).date(), now
    )
    urgent: list[dict[str, str]] = []
    for kind in P.KINDS:
        keys = todo[kind]
        for key in keys:
            s, found, _ = report(paths, kind, key, ev)
            out.built.setdefault(kind, []).append(key)
            st["last"][kind] = key
            st["heads"][kind] = {"key": key, "line": headline(s)}
            out.heads[kind] = headline(s)
            if key == keys[-1]:  # catch-up periods are logged, not acted on
                urgent += found
            if key != keys[-1] or st["told"].get(kind) == key:
                continue
            if s.get("missing") and not s["jobs"] and not s["subs"]:
                continue
            if found or kind in ALWAYS_TELL:
                text = "; ".join(f["text"] for f in found[:3]) or headline(s)
                out.alerts.append(f"site index {kind} {key}: {text}"[:300])
                st["told"][kind] = key
    if fix and urgent:
        out.fixes = _heal(paths, now, urgent, st, heal_run)
        out.todos = _todos(paths, urgent, add_todo)
    L.prune_hours(paths, now)
    _write_index(paths, st)
    _save_state(paths, st)
    return out


def _heal(
    paths: HubPaths,
    now: dt.datetime,
    found: list[dict[str, str]],
    st: dict[str, Any],
    run: Callable[[HubPaths, dt.datetime], Any] | None,
) -> list[str]:
    """Start the site healer for killed or failing runs, at most every
    :data:`HEAL_GAP_MIN` minutes; never stops the tick."""
    if not any(f["kind"] in ("killed", "burst", "worse", "new", "code") for f in found):
        return []
    last = str(st.get("healed_at") or "")
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(
        minutes=HEAL_GAP_MIN
    ):
        return []
    if run is None:
        from workgraph.agents.study.siteindex import heal as siteindex_heal

        run = siteindex_heal.run
    try:
        got = run(paths, now)
    except Exception as exc:
        _report.exception("study-sites", "_heal", exc)
        return [f"site heal stopped: {type(exc).__name__}: {exc}"]
    st["healed_at"] = now.isoformat(timespec="seconds")
    actions = list((got or {}).get("actions") or []) if isinstance(got, dict) else []
    return ["site heal ran", *actions]


def _todos(
    paths: HubPaths, found: list[dict[str, str]], add: AddTodo | None
) -> list[str]:
    """One developer step per kind of finding only they can fix."""
    if add is None:
        from workgraph.agents.todo import add_item

        def _add(title: str, command: str, why: str) -> tuple[str, bool]:
            return add_item(paths, title, command=command, why=why)

        add = _add
    out: list[str] = []
    done: set[str] = set()
    for f in found:
        if f["kind"] not in TODO_KINDS or f["kind"] in done:
            continue
        done.add(f["kind"])
        if f["kind"] == "code":  # one step per fault, whatever values it held
            from workgraph.agents.health import issues

            fault = f["text"].removeprefix("new failure x").partition(": ")[2]
            title = f"Site index code fault: {issues.normalise(fault)[:90]}"
        else:
            title = f"Site index: {f['how'].split(':')[0]}"
        try:
            tid, created = add(
                title,
                "workgraph agents study site watch",
                f"{f['text']}. {f['how']}"[:400],
            )
        except (OSError, ValueError):
            continue
        if created:
            out.append(tid)
    return out


def _write_index(paths: HubPaths, st: dict[str, Any]) -> None:
    lines = [
        "# Site index by period",
        "",
        "Latest closed period of each kind "
        "(`workgraph agents study site watch --period KIND`):",
        "",
    ]
    for kind in P.KINDS:
        h = st["heads"].get(kind)
        if h:
            lines.append(f"- {h['line']} -> {L.file(paths, kind, h['key'], 'md')}")
    path = index_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, "\n".join(lines) + "\n")


def index_lines(paths: HubPaths) -> list[str]:
    """The latest heads, for the health watch's own index."""
    st = _state(paths)
    return [st["heads"][k]["line"] for k in P.KINDS if k in st["heads"]]
