# SPDX-License-Identifier: Apache-2.0
"""Every type of pending work, from files and git only (no model, no network).

Per repo (scoped to its branch when one is set):

- work items from the shared work log: blocked, in progress / open, stale,
  their open next steps and their gaps;
- git: uncommitted changes (only when the branch is checked out), commits not
  pushed, commits not pulled (as of the last fetch), no upstream, TODO/FIXME
  markers the branch added since it left the default branch, stashes.

Hub-wide: steps waiting for the developer, lessons waiting for review, staged
proposals, and the hub review's item count.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.brief.config import BriefConfig, RepoSpec
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

# Types in the order the brief shows them: what blocks first, housekeeping last.
TYPES: dict[str, str] = {
    "blocked": "Blocked work items",
    "stale": "Stale work items (no update for 3+ days)",
    "in-progress": "Work items in progress or open",
    "next-step": "Next steps",
    "gap": "Gaps and open questions",
    "uncommitted": "Uncommitted changes",
    "unpushed": "Commits not pushed",
    "behind": "Commits not pulled (as of the last fetch)",
    "no-upstream": "Branch has no upstream",
    "marker": "TODO/FIXME added on this branch",
    "stash": "Stashes",
    "repo-error": "Could not read",
    "health": "Open health issues (daily check)",
    "human-step": "Steps waiting for the developer",
    "lesson": "Lessons waiting for review",
    "proposal": "Staged proposals to apply or reject",
    "hub-review": "Hub review",
    "learn": "Tooling commits waiting for a product decision",
    "study": "Study practice this week",
    "career": "Job leads and application follow-ups",
}
STALE_DAYS = 3
LIST_CAP = 12  # lines per type and repo; the count is always exact
_MARKER_RE = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")


@dataclass
class Item:
    type: str
    text: str
    command: str = ""


@dataclass
class RepoFacts:
    name: str
    path: str
    branch: str
    checked_out: str
    project: str
    notes: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)


@dataclass
class Facts:
    generated: str
    repos: list[RepoFacts] = field(default_factory=list)
    hub: list[Item] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in [i for r in self.repos for i in r.items] + self.hub:
            out[item.type] = out.get(item.type, 0) + 1
        return out

    def to_json(self) -> dict[str, Any]:
        return asdict(self) | {"counts": self.counts()}


# ---- git -----------------------------------------------------------------------
def _git(repo: Path, *args: str, timeout: float = 20) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, done.stdout.rstrip("\n")


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _default_base(repo: Path) -> str | None:
    """``origin/main``-style default branch, else a local main/master."""
    code, out = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if code == 0 and out:
        return out
    for name in ("origin/main", "origin/master", "main", "master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", name)[0] == 0:
            return name
    return None


def _markers(repo: Path, base: str, branch: str) -> list[str] | None:
    """Marker lines ``branch`` added since it left ``base``; None if unknown."""
    code, mb = _git(repo, "merge-base", base, branch)
    if code != 0 or not mb:
        return None
    code, diff = _git(repo, "diff", "-U0", "--no-color", mb, branch, timeout=60)
    if code != 0:
        return None
    out, current = [], ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and current and _MARKER_RE.search(line):
            out.append(f"{current}: {line[1:].strip()[:140]}")
    return out


def git_items(
    repo: Path, branch: str, checked_out: str
) -> tuple[list[Item], list[str]]:
    items: list[Item] = []
    notes: list[str] = []
    if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] != 0:
        return [Item("repo-error", f"branch {branch} does not exist locally")], notes
    if checked_out == branch:
        changed = _lines(_git(repo, "status", "--porcelain")[1])
        items += [Item("uncommitted", f"`{c[3:]}` ({c[:2].strip()})") for c in changed]
    else:
        notes.append(
            f"`{checked_out}` is checked out, so uncommitted changes are not "
            f"counted for `{branch}`"
        )
    code, upstream = _git(
        repo,
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        f"{branch}@{{upstream}}",
    )
    if code != 0 or not upstream:
        upstream = ""
        items.append(
            Item(
                "no-upstream",
                f"`{branch}` is not pushed anywhere",
                f"git -C '{repo}' push -u origin {branch}",
            )
        )
    else:
        log = _git(repo, "log", "--format=%h %s", f"{upstream}..{branch}")[1]
        items += [
            Item("unpushed", line, f"git -C '{repo}' push") for line in _lines(log)
        ]
        behind = _git(repo, "log", "--format=%h %s", f"{branch}..{upstream}")[1]
        items += [
            Item("behind", line, f"git -C '{repo}' pull --rebase")
            for line in _lines(behind)
        ]
    base = _default_base(repo)
    ref = base if base and base.split("/", 1)[-1] != branch else upstream
    if ref:
        found = _markers(repo, ref, branch)
        if found is None:
            notes.append(
                f"`{branch}` shares no history with `{ref}`, so TODO/FIXME markers "
                "were not checked"
            )
        else:
            items += [Item("marker", m) for m in found]
    stashes = _git(repo, "stash", "list", "--format=%gd %gs")[1]
    for line in _lines(stashes):
        if f"on {branch}:" in line.lower():
            items.append(Item("stash", line, f"git -C '{repo}' stash show -p"))
    return items, notes


# ---- work log ------------------------------------------------------------------
def _age_days(stamp: str, now: dt.datetime) -> float | None:
    try:
        then = dt.datetime.fromisoformat(stamp[:19])
    except ValueError:
        return None
    return (now - then).total_seconds() / 86400


def work_items(
    paths: HubPaths, project: str, branch: str | None, now: dt.datetime
) -> tuple[list[Item], list[str]]:
    from workgraph.agents import worklog

    items: list[Item] = []
    notes: list[str] = []
    other = 0
    for row in worklog.open_item_summaries(paths, project):
        if branch and (row.get("branch") or "") != branch:
            other += 1
            continue
        iid, title = row.get("id", ""), row.get("title", "")
        status = str(row.get("status") or "open")
        age = _age_days(str(row.get("updated") or ""), now)
        claim = f"`workgraph agents work claim {iid}`"
        if status == "blocked":
            why = row.get("blocked_reason") or "no reason given"
            items.append(Item("blocked", f"`{iid}` {title} ({why})", claim))
        elif age is not None and age >= STALE_DAYS:
            items.append(Item("stale", f"`{iid}` {title} ({age:.0f} days)", claim))
        else:
            owner = row.get("owner") or "nobody"
            items.append(
                Item("in-progress", f"`{iid}` [{status}, {owner}] {title}", claim)
            )
        items += [Item("next-step", f"`{iid}` {n}") for n in row.get("next") or []]
        items += [Item("gap", f"`{iid}` {g}") for g in row.get("gaps") or []]
    if other:
        notes.append(f"{other} open work item(s) on other branches left out")
    return items, notes


# ---- hub -------------------------------------------------------------------------
def hub_items(paths: HubPaths) -> list[Item]:
    from workgraph.agents import todo
    from workgraph.agents.lessons import list_lessons
    from workgraph.agents.pending import APPLY_COMMAND, list_proposals
    from workgraph.agents.review import review_path

    items = [
        Item(
            "human-step",
            f"`{iid}` {row.get('title', '')}",
            f"workgraph agents todo done {iid}",
        )
        for iid, row in todo.list_items(paths)
    ]
    items += [
        Item(
            "lesson",
            f"`{lid}` [{row.get('component', '')}] {row.get('mistake', '')}",
            "workgraph agents lessons review",
        )
        for lid, row in list_lessons(paths, "pending")
    ]
    items += [
        Item(
            "proposal",
            f"`{r.get('id')}` {r.get('kind')} {r.get('name')}: {r.get('why', '')}",
            f"{APPLY_COMMAND} {r.get('id')}",
        )
        for r in list_proposals(paths)
    ]
    items += _health_items(paths)
    items += _learn_items(paths)
    items += _study_items(paths)
    items += _career_items(paths)
    review = review_path(paths)
    if review.is_file():
        m = re.search(r"(\d+) item\(s\)", review.read_text(encoding="utf-8"))
        if m and int(m.group(1)):
            items.append(
                Item(
                    "hub-review",
                    f"{m.group(1)} item(s) in {paths.display(review)}",
                    "workgraph agents review",
                )
            )
    return items


def _health_items(paths: HubPaths) -> list[Item]:
    """Open and reopened issues from the daily health check (ADR-0097), newest
    first; empty when the check has not run. It already covers failed jobs,
    agent files over budget and features that stopped producing results."""
    from workgraph.agents.health import issues

    try:
        ledger = issues.load(paths)
    except (OSError, ValueError):
        return []
    active = [e for e in ledger.values() if e.state in ("open", "reopened")]
    active.sort(key=lambda e: e.last, reverse=True)
    # fixes that did not hold come first, even when quiet today (ADR-0103)
    bad = issues.not_holding(ledger, clock.local())
    rest = [e for e in active if e not in bad]
    return [
        Item(
            "health",
            f"`{e.id}` [{e.feature}] {issues.NOT_HOLDING}: came back "
            f"{issues.reopens(e)} times: {e.text}",
            f"workgraph agents health brief {e.id}",
        )
        for e in bad
    ] + [
        Item(
            "health",
            f"`{e.id}` [{e.feature}] {e.text}"
            + (" (came back)" if e.state == "reopened" else ""),
            f"workgraph agents health brief {e.id}",
        )
        for e in rest
    ]


def _study_items(paths: HubPaths) -> list[Item]:
    """This week's study practice; empty when study is not in use."""

    learn = feature_hooks.load("study.learn")

    items: list[Item] = []
    try:
        line = learn.brief_line(paths, clock.today())
    except (OSError, ValueError):
        line = ""
    if line:
        items.append(Item("study", line, "workgraph agents study today"))
    return items + _site_goal_items(paths) + _site_total_items(paths)


def _site_total_items(paths: HubPaths) -> list[Item]:
    """The website index totals of the last ``site status`` or site doctor
    snapshot: the same line ``health status study-sites`` shows."""
    try:
        inv = feature_hooks.load("study.siteindex_invariants")
        line = inv.totals_line(paths)
    except (OSError, ValueError, feature_hooks.MissingHook):
        return []
    if not line:
        return []
    return [Item("study", line, "workgraph agents study site status")]


def _site_goal_items(paths: HubPaths) -> list[Item]:
    """The website index runs without goals (or with the goal crawl off)."""
    from workgraph.agents.hub import study_config

    gm = feature_hooks.load("study.siteindex_goal")

    try:
        cfg = study_config.load(paths)
        text, cmd = gm.goal_gap(paths, cfg.site_goal_crawl, list(cfg.roles or []))
    except (OSError, ValueError, AttributeError):
        return []
    return [Item("study", text, cmd)] if text else []


def _career_items(paths: HubPaths) -> list[Item]:
    """Today's new job leads and due pipeline follow-ups; empty when unused."""

    runner = feature_hooks.load("career.leads.runner")
    from workgraph.agents.hub import career_pipeline as pipeline

    today = clock.today()
    out: list[Item] = []
    try:
        data = runner.load_day(paths, today)
        new = len(data.get("new_ids") or []) if data else 0
        if new:
            out.append(
                Item(
                    "career",
                    f"{new} new job lead(s) today",
                    "workgraph agents career leads list",
                )
            )
        for j in pipeline.due(paths, today):
            out.append(
                Item(
                    "career",
                    f"follow up {j.get('title')} at {j.get('company')}: "
                    f"{j.get('next_action') or 'next step'}",
                    "workgraph agents career jobs list",
                )
            )
    except (OSError, ValueError):
        return []
    return out


def _learn_items(paths: HubPaths) -> list[Item]:
    """Undecided rows after a local scan (no network); empty when learn is unused."""
    from workgraph.agents.hub import learn_config as learn_cfg
    from workgraph.agents.hub import learn_ledger as ledger

    scan = feature_hooks.load("learn.scan")

    config = learn_cfg.load(paths)
    if not config.sources:
        return []
    scan.scan(paths, config)
    return [
        Item(
            "learn",
            f"`{r['sha'][:9]}` {r['source']}: {r.get('subject', '')}",
            "workgraph agents learn decide",
        )
        for r in ledger.rows(ledger.load(paths), status="new")
    ]


def _safe(label: str, fn: Any, *args: Any) -> tuple[list[Item], list[str]]:
    try:
        result = fn(*args)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        return [Item("repo-error", f"{label}: {exc}")], []
    return result if isinstance(result, tuple) else (result, [])


def repo_facts(paths: HubPaths, spec: RepoSpec, now: dt.datetime) -> RepoFacts:
    from workgraph.agents import worklog

    head = _git(spec.path, "rev-parse", "--abbrev-ref", "HEAD")[1] or "?"
    branch = spec.branch or head
    project = spec.project or worklog.project_name(spec.path)
    facts = RepoFacts(spec.path.name, str(spec.path), branch, head, project)
    if not spec.path.is_dir():
        facts.items.append(Item("repo-error", f"{spec.path} does not exist"))
        return facts
    for label, fn, args in (
        ("work log", work_items, (paths, project, spec.branch, now)),
        ("git", git_items, (spec.path, branch, head)),
    ):
        items, notes = _safe(label, fn, *args)
        facts.items += items
        facts.notes += notes
    order = list(TYPES)
    facts.items.sort(key=lambda i: order.index(i.type) if i.type in order else 99)
    return facts


def collect(
    paths: HubPaths, config: BriefConfig, now: dt.datetime | None = None
) -> Facts:
    now = now or clock.local()
    facts = Facts(now.strftime("%Y-%m-%d %H:%M"))
    facts.repos = [repo_facts(paths, spec, now) for spec in config.repos]
    facts.hub, _ = _safe("hub queues", hub_items, paths)
    return facts


# What the model sees in full; the other types reach it as counts only.
SUMMARY_TYPES = (
    "blocked",
    "stale",
    "in-progress",
    "next-step",
    "unpushed",
    "behind",
    "uncommitted",
    "human-step",
    "proposal",
)


def render_compact(facts: Facts, cap: int = 6) -> str:
    """A short view for a small model: key types capped, the rest as counts."""
    out: list[str] = []
    groups = [(f"{r.name} (branch {r.branch})", r.items) for r in facts.repos]
    for name, items in [*groups, ("hub (all projects)", facts.hub)]:
        out.append(f"## {name}")
        for kind in SUMMARY_TYPES:
            group = [i for i in items if i.type == kind]
            if group:
                out.append(f"{kind} ({len(group)}):")
                out += [f"- {i.text}" for i in group[:cap]]
        rest = {
            k: sum(1 for i in items if i.type == k)
            for k in TYPES
            if k not in SUMMARY_TYPES
        }
        counts = ", ".join(f"{k} {n}" for k, n in rest.items() if n)
        if counts:
            out.append(f"other counts: {counts}")
        out.append("")
    return "\n".join(out)


def render_facts(facts: Facts) -> str:
    """The facts as Markdown, grouped by repo, then by type."""
    out: list[str] = []
    for repo in facts.repos:
        out += [
            f"## {repo.name} (branch `{repo.branch}`)",
            "",
            f"Path `{repo.path}`; work-log project `{repo.project}`.",
            "",
        ]
        out += [f"- _Note: {n}._" for n in repo.notes]
        if repo.notes:
            out.append("")
        out += _render_items(repo.items) or ["Nothing pending.", ""]
    out += ["## Hub (all projects)", ""]
    out += _render_items(facts.hub) or ["Nothing pending.", ""]
    return "\n".join(out).rstrip() + "\n"


def _render_items(items: list[Item]) -> list[str]:
    out: list[str] = []
    for kind, title in TYPES.items():
        group = [i for i in items if i.type == kind]
        if not group:
            continue
        out += [f"### {title} ({len(group)})", ""]
        for item in group[:LIST_CAP]:
            cmd = f" -> {item.command}" if item.command else ""
            out.append(f"- {item.text}{cmd}")
        if len(group) > LIST_CAP:
            out.append(f"- ... and {len(group) - LIST_CAP} more")
        out.append("")
    return out
