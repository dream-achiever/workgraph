# SPDX-License-Identifier: Apache-2.0
"""``review-not-helpful.txt``: websites in ``sites-to-index.txt`` that do not
help with software or AI engineering, interview prep (SDE, FDE), computer
science or engineering and tech blogs (ADR-0077 §39).

Rewritten with the list, so it is always current. The person reads it, keeps
what they want (delete the line, or leave ``# KEEP`` in front), then removes
the rest with ``study site signin --skip-from FILE``. Sites kept that way go
to ``review-kept.json`` and are never proposed again.

Deterministic rules only (``siteindex_review_rules``): known hosts, host-name
patterns, off-topic words in bookmarked page titles (only when no title has a
software or AI word) and titles not in English; then the cached verdicts of a
local model (``siteindex_review_model``) for the sites the rules leave open.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_review_guard as guard
from workgraph.agents.study import siteindex_review_rules as rules
from workgraph.agents.study import siteindex_store as store
from workgraph.state import write_text_atomic

NAME = "review-not-helpful.txt"
KEPT = "review-kept.json"
REMOVED = "review-removed.json"
NON_ENGLISH = ("foreign", "Not in English (most page titles in another script)")
SKIP_FROM = f"~/.agents/study/siteindex/{NAME}"
MODEL = ("model", "Judged not helpful by a local model")
_KEEP_LINE = re.compile(r"^\s*#\s*KEEP\s+(\S+\.\S+)", re.I)


def path_of(paths: HubPaths) -> Path:
    return store.root(paths) / NAME


def kept_path(paths: HubPaths) -> Path:
    return store.root(paths) / KEPT


def kept(paths: HubPaths) -> set[str]:
    try:
        data = json.loads(kept_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {str(h) for h in data} if isinstance(data, list) else set()


def remember_kept(paths: HubPaths, hosts: Iterable[str]) -> int:
    """Add hosts the person kept; returns how many are new."""
    have = kept(paths)
    new = {h.lower().removeprefix("www.") for h in hosts} - have
    if new:
        p = kept_path(paths)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, json.dumps(sorted(have | new), indent=1))
    return len(new)


def kept_in(path: Path) -> list[str]:
    """Hosts on ``# KEEP host`` lines of a review file."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _KEEP_LINE.match(line)
        if m:
            out.append(m.group(1).lower().removeprefix("www."))
    return list(dict.fromkeys(out))


def _match(host: str, known: frozenset[str], pat: str | None) -> bool:
    return host in known or bool(pat and re.search(pat, host, re.I))


def _foreign(titles: list[str]) -> bool:
    """Most titles in a non-Latin script (needs at least two titles)."""
    real = [t for t in titles if t.strip()]
    if len(real) < 2:
        return bool(real) and bool(rules.NON_LATIN.search(real[0]))
    return sum(1 for t in real if rules.NON_LATIN.search(t)) * 2 > len(real)


def classify(
    site: dict[str, Any], titles: list[str], model: dict[str, str] | None = None
) -> str:
    """Category key for a site, ``borderline``, or "" when it helps. ``model``
    (host -> why) holds the local model's "remove" verdicts, used last."""
    host = str(site["host"])
    if site.get("blog_for"):  # a company's engineering blog: always useful
        return ""
    if site.get("interview"):  # read for interview experiences only
        return ""
    text = " ".join(titles)
    for key, _h, known, host_pat, title_pat in rules.CATEGORIES:
        if _match(host, known, host_pat):
            return key
        if (
            title_pat
            and titles
            and re.search(title_pat, text, re.I)
            and not any(rules.TECH.search(t) for t in titles)
        ):
            return key
    key, _h, known, host_pat = rules.BORDERLINE
    if _match(host, known, host_pat):
        return key
    if titles and _foreign(titles):
        return NON_ENGLISH[0]
    # No software word in the titles is NOT evidence: most good sites have
    # titles like "Project Euler" or "High Scalability". Flag on evidence only.
    if model and host in model:
        return guard.verdict(site, titles, MODEL[0])
    return ""


# listed as "# KEEP": never removed automatically, only by the person
REVIEW_ONLY = frozenset({"borderline", guard.CHECK[0]})


def headings() -> list[tuple[str, str]]:
    return (
        [(k, h) for k, h, *_ in rules.CATEGORIES]
        + [NON_ENGLISH, MODEL, guard.CHECK]
        + [rules.BORDERLINE[:2]]
    )


def titles_by_host(rows: Iterable[tuple[str, dict[str, Any]]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for _url, row in rows:
        host = str(row.get("host") or "").lower().removeprefix("www.")
        if host:
            out.setdefault(host, []).append(str(row.get("title") or ""))
    return out


def _titles(site: dict[str, Any], by_host: dict[str, list[str]]) -> list[str]:
    t = list(by_host.get(site["host"], []))
    if site.get("moved_from"):
        t += by_host.get(site["moved_from"], [])
    return t


def review(
    sites: list[dict[str, Any]],
    by_host: dict[str, list[str]],
    skip: set[str],
    keep: set[str] | frozenset[str] = frozenset(),
    model: dict[str, str] | None = None,
) -> dict[str, list[tuple[int, dict[str, Any], list[str]]]]:
    """``{category: [(rank, site, titles)]}`` for the sites still listed;
    ``rank`` is the site's rank in sites-to-index.txt."""
    out: dict[str, list[tuple[int, dict[str, Any], list[str]]]] = {}
    rank = 0
    for s in sites:
        if s["host"] in skip:
            continue
        rank += 1
        if s["host"] in keep:
            continue
        titles = _titles(s, by_host)
        key = classify(s, titles, model)
        if key:
            out.setdefault(key, []).append((rank, s, titles))
    return out


def undecided(
    sites: list[dict[str, Any]],
    by_host: dict[str, list[str]],
    skip: set[str],
    keep: set[str],
) -> list[tuple[str, list[str]]]:
    """(host, titles) of listed sites the rules leave to the model."""
    return [
        (s["host"], _titles(s, by_host))
        for s in sites
        if s["host"] not in skip
        and s["host"] not in keep
        and not s.get("blog_for")
        and not classify(s, _titles(s, by_host))
    ]


def judge(paths: HubPaths, *, limit: int = 0, rt: Any = None) -> tuple[int, str]:
    """Let the local model judge the listed sites the rules cannot decide."""
    from workgraph.agents.study import bookmarks
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_review_model as rmodel
    from workgraph.agents.study import siteindex_signin as signin

    sites = crawl.candidates(paths)
    skip = {h for h, c in signin.choices(paths).items() if c == "skip"}
    todo = undecided(sites, titles_by_host(bookmarks.items(paths)), skip, kept(paths))
    return rmodel.judge(paths, todo, limit=limit, rt=rt)


def removed(paths: HubPaths) -> dict[str, dict[str, str]]:
    """``{host: {"date", "why"}}`` of sites removed automatically."""
    try:
        data = json.loads(removed_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def removed_path(paths: HubPaths) -> Path:
    return store.root(paths) / REMOVED


def auto_remove(
    paths: HubPaths,
    found: dict[str, list[tuple[int, dict[str, Any], list[str]]]],
    now: dt.datetime | None = None,
) -> list[str]:
    """Skip every flagged site (never borderline or proposed) and log it;
    returns hosts."""
    from workgraph.agents.study import siteindex_signin as signin

    hosts = {
        s["host"]: k
        for k, v in found.items()
        if k not in REVIEW_ONLY
        for _r, s, _t in v
    }
    if not hosts:
        return []
    signin.choose_many(paths, list(hosts), "skip")
    log = removed(paths)
    day = (now or clock.local()).strftime("%Y-%m-%d")
    for h, k in hosts.items():
        log[h] = {"date": day, "why": k}
    p = removed_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(log, indent=1, sort_keys=True))
    return list(hosts)


def _row(
    pre: str, host: str, site: dict[str, Any], titles: list[str], tail: str
) -> str:
    title = next((t for t in titles if t.strip()), "")[:60]
    return (
        f"{pre}{host:<40} {tail}  bookmarks {int(site.get('bookmarks', 0)):>3}  {title}"
    ).rstrip()


def render(
    found: dict[str, list[tuple[int, dict[str, Any], list[str]]]],
    total: int,
    kept_count: int,
    now: dt.datetime | None = None,
    gone: list[tuple[str, dict[str, str], dict[str, Any], list[str]]] | None = None,
) -> str:
    """The review file. With ``gone`` (auto-remove on): what was removed, as
    comments, plus the borderline sites kept; without: what to remove."""
    stamp = (now or clock.local()).strftime("%Y-%m-%d %H:%M")
    flagged = sum(len(v) for k, v in found.items() if k not in REVIEW_ONLY)
    auto = gone is not None
    lines = [
        "# Websites that do not help with software or AI engineering, interview",
        "# prep (SDE, FDE), computer science, or engineering, tech and AI blogs.",
        f"# Updated {stamp} by workgraph (rewritten with sites-to-index.txt);"
        f" {total} sites listed, {kept_count} you kept are never proposed.",
    ]
    if auto:
        lines += [
            f"# Removed automatically (site_review_remove): {len(gone or [])}.",
            "# Bring one back (kept from then on):",
            "#   workgraph agents study site signin --undo HOST",
            "# Stop removing automatically: set site_review_remove to false.",
            "",
        ]
    else:
        lines += [
            f"# {flagged} flagged to remove.",
            "# KEEP a site: delete its line, or put '# KEEP ' in front (remembered).",
            "# REMOVE the rest permanently:",
            f"#   workgraph agents study site signin --skip-from {SKIP_FROM}",
            "# Undo one later: workgraph agents study site signin --undo HOST",
            "",
        ]
    for key, heading in headings():
        if auto and key not in REVIEW_ONLY:
            rows = [g for g in gone or [] if g[1].get("why") == key]
            if rows:
                lines.append(f"## Removed: {heading} ({len(rows)})")
                for host, entry, site, titles in rows:
                    lines.append(
                        _row("# ", host, site, titles, f"on {entry.get('date', '?')}")
                    )
                lines.append("")
            continue
        found_rows = found.get(key, [])
        if not found_rows:
            continue
        pre = "# KEEP " if key in REVIEW_ONLY else ""
        lines.append(f"## {heading} ({len(found_rows)})")
        for rank, s, titles in found_rows:
            lines.append(_row(pre, s["host"], s, titles, f"rank {rank:>4}"))
        lines.append("")
    return "\n".join(lines)


def write(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    choices: dict[str, str],
    now: dt.datetime | None = None,
    auto: bool = False,
) -> tuple[Path, list[str]]:
    """Review the listed sites and rewrite the review file. With ``auto``
    flagged sites are skipped first (``choices`` is updated in place).
    Returns (path, hosts removed now)."""
    from workgraph.agents.study import bookmarks
    from workgraph.agents.study import siteindex_review_model as rmodel

    keep = kept(paths)
    by_host = titles_by_host(bookmarks.items(paths))
    skip = {h for h, c in choices.items() if c == "skip"}
    model = rmodel.removes(paths)
    found = review(sites, by_host, skip, keep, model)
    now_removed: list[str] = []
    gone = None
    if auto:
        day = (now or clock.local()).strftime("%Y-%m-%d")
        today = sum(
            1
            for e in removed(paths).values()
            if e.get("date") == day and e.get("why") == MODEL[0]
        )
        found = guard.cap(found, MODEL[0], today)
        now_removed = auto_remove(paths, found, now)
        for h in now_removed:
            choices[h] = "skip"
        skip |= set(now_removed)
        # model rows the cap held back today are listed as proposed
        found = guard.cap(
            review(sites, by_host, skip, keep, model), MODEL[0], guard.DAILY_CAP
        )
        log = removed(paths)
        by = {s["host"]: s for s in sites}
        gone = [
            (h, e, by[h], _titles(by[h], by_host))
            for h, e in sorted(log.items())
            if h in by and choices.get(h) == "skip"
        ]
    total = sum(1 for s in sites if s["host"] not in skip)
    p = path_of(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(render(found, total, len(keep), now, gone), encoding="utf-8")
    tmp.replace(p)
    return p, now_removed
