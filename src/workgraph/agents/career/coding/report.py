# SPDX-License-Identifier: Apache-2.0
"""The report: ``~/.agents/career/coding/report.md`` (and ``analyse`` data)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career.coding import cadence, explain, mastery, mistakes
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_store as store
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic


def load_all(
    paths: HubPaths,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """``(submissions, catalog by "site:slug", details by "site:id", profiles)``."""
    subs: list[dict[str, Any]] = []
    catalog: dict[str, Any] = {}
    details: dict[str, Any] = {}
    profiles: dict[str, Any] = {}
    for site in cstore.SITES:
        for s in (cstore.load(paths, site, "submissions").get("items") or {}).values():
            subs.append({**s, "site": site})
        for slug, meta in (
            cstore.load(paths, site, "catalog").get("items") or {}
        ).items():
            catalog[f"{site}:{slug}"] = meta
        for sid, d in (cstore.load(paths, site, "details").get("items") or {}).items():
            details[f"{site}:{sid}"] = d
        prof = cstore.load(paths, site, "profile")
        if prof:
            profiles[site] = prof
    return subs, catalog, details, profiles


def analyse(paths: HubPaths, now: int) -> dict[str, Any]:
    subs, catalog, details, profiles = load_all(paths)
    probs = mistakes.problems(subs)
    table = mastery.topics(probs, catalog, now)
    contest: dict[str, Any] = max(
        profiles.values(), key=lambda p: int(p.get("rating") or 0), default={}
    )
    return {
        "subs": subs,
        "problems": probs,
        "catalog": catalog,
        "profiles": profiles,
        "mistakes": mistakes.summary(probs, details),
        "topics": table,
        "rounds": mastery.readiness(probs, catalog, table, contest),
        "next": mastery.recommend(probs, catalog, table, now, opened=_opened(paths)),
        "notes": cstore.load_notes(paths),
    }


def _opened(paths: HubPaths) -> dict[str, str]:
    """LeetCode problems opened in the browser (study history, when on)."""
    history = feature_hooks.load("study.history")

    try:
        return {f"leetcode:{k}": d for k, d in history.opened_problems(paths).items()}
    except (OSError, ValueError):
        return {}


_SITE = {"leetcode": "LeetCode", "codeforces": "Codeforces", "atcoder": "AtCoder"}


def _when(ts: int) -> str:
    return clock.local_at(ts).strftime("%Y-%m-%d") if ts else "never"


def render(
    a: dict[str, Any], cfg: cstore.CodingConfig, state: dict[str, Any], now: int
) -> str:
    probs: dict[str, mistakes.Problem] = a["problems"]
    cat = a["catalog"]
    m = a["mistakes"]
    solved = [p for p in probs.values() if p.solved]
    by_diff = {
        d: sum((cat.get(p.key) or {}).get("difficulty") == d for p in solved)
        for d in ("Easy", "Medium", "Hard")
    }
    out = [f"# Coding practice report ({_when(now)})", ""]
    out += ["## Snapshot", ""]
    out.append(
        f"- Solved **{len(solved)}** (Easy {by_diff['Easy']}, Medium "
        f"{by_diff['Medium']}, Hard {by_diff['Hard']}) from {len(a['subs'])} "
        "submissions"
    )
    out.append(
        f"- Passed on the first submission: **{round(100 * m['first_try_rate'])}%**; "
        f"needed 3+ failed tries: **{m['trial_and_error']}** problems; "
        f"tried and left unsolved: **{m['gave_up']}**"
    )
    if m["median_fix_min"] is not None:
        out.append(
            f"- After a failed submission you pass in **{m['median_fix_min']} min** "
            "(median)"
        )
    for site, prof in sorted(a["profiles"].items()):
        if prof.get("contests"):
            out.append(
                f"- {_SITE.get(site, site)} contests: {prof['contests']}, rating "
                f"{prof.get('rating')}"
            )
    out += [
        "",
        "## Readiness by round",
        "",
        "| Round | Level | Based on |",
        "|---|---|---|",
    ]
    out += [f"| {r['round']} | {r['level']} | {r['why']} |" for r in a["rounds"]]
    out += [
        "",
        "## Your mistake patterns",
        "",
        "Latest failure of each problem, labelled from the verdict and the failing "
        "test case.",
        "",
    ]
    total = sum(m["labels"].values()) or 1
    for name, n in m["labels"].most_common(6):
        title, fix = mistakes.LABELS[name]
        ex = ", ".join(
            f"[{k.split(':', 1)[1]}]({mastery.url(k)})" for k in m["examples"][name]
        )
        out.append(f"- **{title}**: {n} problems ({round(100 * n / total)}%). {fix}  ")
        out.append(f"  e.g. {ex}")
    if m["verdicts"]:
        out.append("")
        out.append(
            "Verdicts of all failed submissions: "
            + ", ".join(f"{k} {v}" for k, v in m["verdicts"].most_common())
        )
    if m["trial_and_error"] >= 10:
        out += [
            "",
            f"Habit: {m['trial_and_error']} problems needed 3+ failed submissions. "
            "In an online assessment every failed run costs time and some count "
            "against you: dry-run two edge cases before each submit.",
        ]
    out += [
        "",
        "## Weakest topics",
        "",
        "Weakness 0-100 (higher = practise first): too few Medium/Hard solved, "
        "failing before passing, left unsolved, not practised lately.",
        "",
        "| Topic | Weakness | Solved E/M/H | First try | Unsolved | Last practised |",
        "|---|---|---|---|---|---|",
    ]
    for t in a["topics"][:12]:
        s = t.solved
        out.append(
            f"| {t.name()} | {t.score} | {s['Easy']}/{s['Medium']}/{s['Hard']} | "
            f"{round(100 * t.first_try_rate)}% | {len(t.open)} | {_when(t.last_ts)} |"
        )
    strong = [t for t in sorted(a["topics"], key=lambda t: t.score) if t.solved_total][
        :5
    ]
    if strong:
        out += [
            "",
            "Strongest: " + ", ".join(f"{t.name()} ({t.score})" for t in strong),
        ]
    notes = a.get("notes") or {}
    if notes:
        out += [
            "",
            "## Why it failed (your code, read by a local model)",
            "",
            f"{len(notes)} notes from failed vs accepted code; the newest 5 "
            "(all: `career coding notes`, also study review cards).",
            "",
            *explain.markdown(notes, 5),
        ]
    out += ["", "## Do next", ""]
    names = {
        "finish": "Finish (tried, never solved)",
        "resolve": "Re-solve (spaced, timed, explain aloud): day 3, 7 and 21 "
        "after you first solved it, from scratch without looking",
        "redo": "Re-solve from scratch (solved the hard way, long ago)",
        "new": "New, in your weakest topics",
    }
    for kind, picks in a["next"].items():
        if not picks:
            continue
        out += [f"### {names[kind]}", ""]
        out += [
            f"- [{p.title}]({mastery.url(p.key)}) {p.difficulty}: {p.why}"
            for p in picks
        ]
        out.append("")
    if a.get("pages"):
        out += ["## Learn the pattern (your indexed pages)", ""]
        out += [f"- {topic}: [{pg['title']}]({pg['url']}) ({pg['host']})"
                for topic, pg in a["pages"]]  # fmt: skip
        out.append("")
    nxt = cadence.decide(state, cfg, now)
    out += [
        "## Sync",
        "",
        f"Mode **{state.get('mode', nxt.mode)}** (weekly while your newest submission "
        f"is under {cfg.active_days} days old, else monthly). Next sync: "
        f"{_when(nxt.next_ts)}, or sooner when new submissions appear.",
        "",
    ]
    if state.get("last_error"):
        out += [f"Last sync problem: {state['last_error']}", ""]
    return "\n".join(out)


def write(paths: HubPaths, cfg: cstore.CodingConfig, now: int) -> Path:
    path = cstore.report_path(paths)
    a = analyse(paths, now)
    a["pages"] = pattern_pages(paths, a["topics"], now)
    text = render(a, cfg, cstore.load_state(paths), now)
    store._private(path)
    write_text_atomic(path, text, mode=0o600)
    return path


PATTERN_TOPICS = 3  # weakest topics that get a page to learn the pattern from


def problem_page(
    paths: HubPaths, tags: list[str], skip: set[str] | None = None
) -> tuple[str, dict[str, Any]] | None:
    """(topic name, page): a goal page of your website index for the
    problem's most-asked core topic (``mastery.CORE``), trying its two
    most-asked; None when the index is off or has none."""
    index_source = feature_hooks.load("study.index_source")

    core = sorted(
        (t for t in tags if t in mastery.CORE), key=lambda t: -mastery.CORE[t]
    )
    for tag in core[:2]:
        name = mastery.Topic(tag, mastery.CORE[tag]).name()
        got = index_source.pages(paths, name, 1, skip=skip)
        if got:
            return name, got[0]
    return None


def pattern_pages(
    paths: HubPaths, table: list[mastery.Topic], now: int, n: int = PATTERN_TOPICS
) -> list[tuple[str, dict[str, Any]]]:
    """(topic name, page) for your ``n`` weakest topics: a goal page of your
    website index that teaches the topic (``study.index_source``); [] when
    the index is off or empty."""
    index_source = feature_hooks.load("study.index_source")

    if not table or not index_source.enabled(paths):
        return []
    weakest = sorted(table, key=lambda t: -mastery.weakness(t, now))[:n]
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for t in weakest:
        got = index_source.pages(paths, t.name(), 1, skip=seen)
        if got:
            seen.add(got[0]["url"])
            out.append((t.name(), got[0]))
    return out
