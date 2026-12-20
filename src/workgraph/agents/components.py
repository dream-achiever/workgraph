# SPDX-License-Identifier: Apache-2.0
"""Component skills at run time: which skill owns a file, and is it still true.

A *component skill* is any hub skill whose frontmatter declares the files it
covers::

    metadata:
      repo: /path/to/repo
      paths: ["src/orders/**", "tests/orders/*"]

Work arrives per component (one endpoint, consumer, screen), so the knowledge an
agent gains on a ticket belongs in the skill that owns the files it touched.
This module is the single owner of the file -> skill mapping. It serves:

- the ``work status done`` harvest gate (:func:`harvest_gaps`),
- the session-start context block (:func:`context_lines`),
- revalidation when the code moved since ``Last verified`` (:func:`stale`),
- one owner per file (:func:`overlaps`),
- lesson routing (:func:`suggest`), and coverage numbers (:func:`stats`).

Nothing here calls a model; every answer comes from files and ``git``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import json
import re
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

WORKLOG_ITEMS = "workgraph.agents.worklog:_all_items"  # resolved at call time
WORKLOG_PARSE = "workgraph.agents.worklog:_parse"

FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
VERIFIED = re.compile(r"^Last verified:\s*(\d{4}-\d{2}-\d{2})\s+at\s+(\S+)@(\S+)", re.M)
PROOF = re.compile(r"`([A-Za-z0-9_./-]+\.[A-Za-z0-9]+):(\d+)(?:-\d+)?`")
PATHLIKE = re.compile(
    r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.*-]+)+|[A-Za-z0-9_-]+\.[a-z]{1,5}\b"
)
DECISIONS = ("extend", "create", "skip")
MIN_REASON = 10


@dataclass(frozen=True)
class Component:
    """One skill with ``metadata.paths``."""

    name: str
    repo: Path
    paths: tuple[str, ...]
    skill: Path
    description: str = ""
    area: str = ""

    def words(self) -> list[str]:
        """Name words after the area (cmp-admin-ui-funnel-listing: funnel, listing)."""
        prefix = f"cmp-{self.area}-" if self.area else ""
        if prefix and self.name.startswith(prefix):
            return self.name[len(prefix) :].split("-")
        return self.name.split("-")[2:]

    def owns(self, rel: str) -> bool:
        return any(fnmatch.fnmatchcase(rel, g) for g in self.paths)


@dataclass
class Resolution:
    """Files grouped by owning component; files nobody owns; files two own."""

    owned: dict[str, list[str]] = field(default_factory=dict)
    unmapped: list[str] = field(default_factory=list)
    conflicts: dict[str, list[str]] = field(default_factory=dict)


# ---------------------------------------------------------------- loading


def _frontmatter(text: str) -> dict[str, Any]:
    match = FRONTMATTER.match(text)
    if not match:
        return {}
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def load(paths: HubPaths) -> list[Component]:
    """Every skill in the hub that declares ``metadata.repo`` and ``metadata.paths``."""
    root = paths.skills_dir
    if not root.is_dir():
        return []
    out: list[Component] = []
    for skill in sorted(root.glob("*/SKILL.md")):
        try:
            meta = _frontmatter(skill.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        md = meta.get("metadata") or {}
        globs = md.get("paths") if isinstance(md, dict) else None
        repo = md.get("repo") if isinstance(md, dict) else None
        if isinstance(globs, str):
            globs = [g.strip() for g in globs.split(",") if g.strip()]
        if not repo or not isinstance(globs, list) or not globs:
            continue
        out.append(
            Component(
                name=str(meta.get("name") or skill.parent.name),
                repo=Path(str(repo)).expanduser(),
                paths=tuple(str(g) for g in globs),
                skill=skill,
                description=str(meta.get("description") or ""),
                area=str(md.get("area") or ""),
            )
        )
    return out


# ---------------------------------------------------------------- resolving


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _candidates(
    file: str, comps: list[Component], repo_path: str
) -> list[tuple[Component, str]]:
    """(component, path relative to its repo) pairs worth testing for ``file``."""
    raw = Path(file).expanduser()
    if not raw.is_absolute() and repo_path:
        raw = Path(repo_path).expanduser() / raw
    pairs: list[tuple[Component, str]] = []
    for comp in comps:
        if raw.is_absolute():
            base, target = comp.repo.resolve(), raw.resolve()
            if _inside(target, base):
                pairs.append((comp, target.relative_to(base).as_posix()))
        else:
            pairs.append((comp, raw.as_posix()))
    return pairs


def resolve(
    paths: HubPaths,
    files: Iterable[str],
    repo_path: str = "",
    comps: list[Component] | None = None,
) -> Resolution:
    """Map files to the component skills that own them.

    Relative files are read against ``repo_path`` when given. Files inside the
    hub itself (skills, memory, plans) are never "unmapped code".
    """
    comps = load(paths) if comps is None else comps
    res = Resolution()
    hub = paths.agents_dir.resolve()
    for file in dict.fromkeys(str(f) for f in files if str(f).strip()):
        owners = sorted(
            {c.name for c, rel in _candidates(file, comps, repo_path) if c.owns(rel)}
        )
        for name in owners:
            res.owned.setdefault(name, []).append(file)
        if len(owners) > 1:
            res.conflicts[file] = owners
        if not owners:
            path = Path(file).expanduser()
            if path.is_absolute() and _inside(path.resolve(), hub):
                continue
            res.unmapped.append(file)
    return res


# ---------------------------------------------------------------- harvest gate


def harvest_gaps(
    paths: HubPaths, item: Mapping[str, Any], comps: list[Component] | None = None
) -> list[str]:
    """What still needs a harvest decision before ``item`` may be closed.

    Off (empty) when the hub has no component skills, or the item recorded no
    files. Otherwise every owning component needs a decision, unmapped files
    need a ``create`` or a reasoned ``skip``, and ``extend``/``create`` must be
    backed by a skill that changed after the item started.
    """
    comps = load(paths) if comps is None else comps
    files = [str(f) for f in item.get("files", [])]
    if not comps or not files:
        return []
    decisions = [h for h in item.get("harvest", []) if isinstance(h, Mapping)]
    if any(
        h.get("decision") == "skip" and h.get("component") == "*" for h in decisions
    ):
        return []
    res = resolve(paths, files, str(item.get("repo_path") or ""), comps)
    decided = {str(h.get("component")) for h in decisions}
    gaps = [
        f"{name} (owns {', '.join(res.owned[name][:3])})"
        for name in sorted(res.owned)
        if name not in decided
    ]
    if res.unmapped and not any(
        h.get("decision") == "create" or h.get("component") == "unmapped"
        for h in decisions
    ):
        gaps.append(
            f"unmapped files with no component skill ({', '.join(res.unmapped[:3])}"
            f"{' ...' if len(res.unmapped) > 3 else ''}): --create NAME or "
            '--skip-unmapped "<reason>"'
        )
    return gaps


def check_decision(
    paths: HubPaths,
    component: str,
    decision: str,
    reason: str,
    since: dt.datetime | None,
) -> str:
    """Validate one harvest decision; return an error text or ``""``."""
    if decision not in DECISIONS:
        return f"decision must be one of {', '.join(DECISIONS)}"
    if decision == "skip":
        if len(reason.strip()) < MIN_REASON:
            return f"skip needs a reason of at least {MIN_REASON} characters"
        return ""
    skill = paths.skills_dir / component / "SKILL.md"
    if not skill.is_file():
        return f"{component}: no skill at {paths.display(skill)}"
    if since is not None:
        changed = dt.datetime.fromtimestamp(skill.stat().st_mtime, tz=dt.UTC)
        if changed < since:
            return (
                f"{component}: SKILL.md was not changed since the item started; "
                f"{decision} means you wrote what you learned into it"
            )
    return ""


# ---------------------------------------------------------------- serving


def _git(repo: Path, *args: str) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout if out.returncode == 0 else ""


def _changed_files(repo: Path) -> list[str]:
    lines = _git(repo, "status", "--porcelain").splitlines()
    return [line[3:].split(" -> ")[-1] for line in lines if len(line) > 3]


def context_lines(
    paths: HubPaths, cwd: Path, comps: list[Component] | None = None, limit: int = 6
) -> list[str]:
    """Component skills worth loading for work in ``cwd``.

    Skills owning uncommitted files come first (they are what you are changing),
    then the other skills of the same repo.
    """
    comps = load(paths) if comps is None else comps
    cwd = cwd.expanduser().resolve()
    here = [c for c in comps if _inside(cwd, c.repo.resolve())]
    if not here:
        return []
    repo = here[0].repo
    res = resolve(paths, _changed_files(repo), str(repo), here)
    touched = sorted(res.owned)
    rest = sorted(c.name for c in here if c.name not in res.owned)
    lines = [
        f"- `{n}` (owns files you changed: {', '.join(res.owned[n][:2])})"
        for n in touched
    ] + [f"- `{n}`" for n in rest]
    more = len(lines) - limit
    lines = lines[:limit] + ([f"- ... and {more} more"] if more > 0 else [])
    if res.unmapped:
        lines.append(
            f"- {len(res.unmapped)} changed file(s) have no component skill yet "
            "(create one at the end: skill component-skill-author)"
        )
    return lines


# ---------------------------------------------------------------- revalidation


@dataclass
class Staleness:
    name: str
    ref: str
    reasons: list[str]


def _exists(cited: str, tracked: set[str]) -> bool:
    """A cited path exists when a tracked file is it or ends with it.

    Skills shorten long paths (``copy/steps/X.java``) or elide the middle
    (``a/.../X.java``); an elided citation is matched on its last part.
    """
    tail = cited.split("...")[-1].lstrip("/")
    if cited in tracked:
        return True
    return any(f == tail or f.endswith("/" + tail) for f in tracked)


def stale(paths: HubPaths, comps: list[Component] | None = None) -> list[Staleness]:
    """Skills whose owned or cited files changed since their ``Last verified`` ref.

    Local and read-only: compares the ref named in the skill with the repo's
    current ``HEAD``. A missing cited file is always stale.
    """
    comps = load(paths) if comps is None else comps
    out: list[Staleness] = []
    for comp in comps:
        text = comp.skill.read_text(encoding="utf-8", errors="replace")
        match = VERIFIED.search(text)
        reasons: list[str] = []
        ref = match.group(3) if match else ""
        if not comp.repo.is_dir():
            out.append(Staleness(comp.name, ref, [f"repo {comp.repo} not on disk"]))
            continue
        cited = sorted({m.group(1) for m in PROOF.finditer(text)})
        tracked = set(
            _git(
                comp.repo, "ls-files", "--cached", "--others", "--exclude-standard"
            ).splitlines()
        )
        for file in cited:
            if "/" in file and tracked and not _exists(file, tracked):
                reasons.append(f"cited file {file} no longer exists")
        if not ref or ref == "TODO-VERIFY":
            reasons.append("no Last verified ref")
        elif not _git(
            comp.repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"
        ):
            reasons.append(f"ref {ref} not found locally (git fetch, then re-check)")
        else:
            moved = _git(comp.repo, "diff", "--name-only", ref, "HEAD").splitlines()
            hit = [f for f in moved if comp.owns(f) or f in cited]
            if hit:
                head = _git(comp.repo, "rev-parse", "--short", "HEAD").strip()
                more = f" (+{len(hit) - 3})" if len(hit) > 3 else ""
                reasons.append(
                    f"{len(hit)} owned/cited file(s) changed {ref}..{head}: "
                    f"{', '.join(hit[:3])}{more}"
                )
        if reasons:
            out.append(Staleness(comp.name, ref, reasons))
    return out


def overlaps(
    paths: HubPaths, comps: list[Component] | None = None
) -> dict[str, list[str]]:
    """Tracked files that two or more component skills claim (one owner per file)."""
    comps = load(paths) if comps is None else comps
    by_repo: dict[Path, list[Component]] = {}
    for comp in comps:
        by_repo.setdefault(comp.repo.resolve(), []).append(comp)
    clash: dict[str, list[str]] = {}
    for repo, group in by_repo.items():
        if len(group) < 2:
            continue
        for rel in _git(
            repo, "ls-files", "--cached", "--others", "--exclude-standard"
        ).splitlines():
            owners = [c.name for c in group if c.owns(rel)]
            if len(owners) > 1:
                clash[f"{repo.name}/{rel}"] = owners
    return clash


# ---------------------------------------------------------------- lessons


def suggest(
    paths: HubPaths, text: str, comps: list[Component] | None = None
) -> list[str]:
    """Component skills a text is about: its path tokens, or the skill's name words."""
    comps = load(paths) if comps is None else comps
    if not comps:
        return []
    hits: set[str] = set()
    tokens = PATHLIKE.findall(text)
    for comp in comps:
        if any(
            comp.owns(t)
            or any(
                t.endswith(Path(g).name) and "*" not in Path(g).name for g in comp.paths
            )
            for t in tokens
        ):
            hits.add(comp.name)
            continue
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        parts = comp.words()
        if len(parts) >= 2 and all(p in words for p in parts):
            hits.add(comp.name)
    return sorted(hits)


# ---------------------------------------------------------------- stats


def stats(
    paths: HubPaths, days: int = 30, now: dt.datetime | None = None
) -> dict[str, Any]:
    """Coverage numbers: skills, harvested work items, stale skills, routed lessons."""
    from workgraph.agents import lessons as les
    from workgraph.wiring import load_ref

    # named, not imported: the work log calls components for its harvest
    # gate, so an import here closed a hub cycle (ADR-0105)
    all_items = load_ref(WORKLOG_ITEMS)
    parse = load_ref(WORKLOG_PARSE)
    now = now or dt.datetime.now(dt.UTC)
    comps = load(paths)
    since = now - dt.timedelta(days=days)
    closed = [
        i
        for i in all_items(paths, None, include_done=True)
        if i.get("status") == "done"
        and i.get("files")
        and (parse(str(i.get("updated") or "")) or now) >= since
    ]
    harvested = [i for i in closed if i.get("harvest")]
    pending = les.list_lessons(paths, "pending")
    names = {c.name for c in comps}
    return {
        "components": len(comps),
        "repos": len({c.repo for c in comps}),
        "closed_with_files": len(closed),
        "closed_harvested": len(harvested),
        "stale": len(stale(paths, comps)),
        "overlapping_files": len(overlaps(paths, comps)),
        "lessons_pending": len(pending),
        "lessons_on_rules": sum(1 for _, e in pending if e.get("component") == "rules"),
        "lessons_on_components": sum(
            1 for _, e in pending if str(e.get("component", ""))[6:] in names
        ),
        "days": days,
    }


# ---------------------------------------------------------------- CLI


def add_parser(asub: Any) -> None:
    comp = asub.add_parser(
        "components", help="Component skills: file owners, context, staleness"
    )
    csub = comp.add_subparsers(dest="components_command", required=True)
    lst = csub.add_parser("list", help="Skills that declare metadata.paths")
    lst.add_argument("--json", action="store_true")
    res = csub.add_parser("resolve", help="Which component skill owns each file")
    res.add_argument("files", nargs="+")
    res.add_argument("--repo", default="", help="Read relative files against this repo")
    res.add_argument("--json", action="store_true")
    ctx = csub.add_parser("context", help="Skills to load for work in a folder")
    ctx.add_argument("--cwd", default=".")
    st = csub.add_parser("stale", help="Skills whose code moved since Last verified")
    st.add_argument("--json", action="store_true")
    st.add_argument(
        "--write",
        action="store_true",
        help="Also write ~/.agents/pending/components-stale.md",
    )
    ck = csub.add_parser("check", help="Files claimed by more than one skill")
    ck.add_argument("--json", action="store_true")
    sg = csub.add_parser("suggest", help="Component skills a text is about")
    sg.add_argument("text")
    sa = csub.add_parser(
        "stats", help="Coverage: harvested work, stale skills, lessons"
    )
    sa.add_argument("--days", type=int, default=30)
    sa.add_argument("--json", action="store_true")


def stale_report(paths: HubPaths, items: list[Staleness], now: dt.date) -> str:
    lines = [f"# Stale component skills ({now.isoformat()}, {len(items)})", ""]
    if not items:
        lines.append("Every component skill matches its repo's current HEAD.")
    for s in items:
        lines.append(
            f"- `{s.name}` (verified at {s.ref or '?'}): " + "; ".join(s.reasons)
        )
    lines += [
        "",
        "Re-check each fact against the code, fix it, update `Last verified` "
        "(skill component-skill-author).",
    ]
    return "\n".join(lines) + "\n"


def cmd(args: argparse.Namespace, paths: HubPaths) -> int:
    sub = args.components_command
    as_json = bool(getattr(args, "json", False))
    if sub == "list":
        comps = load(paths)
        if as_json:
            print(
                json.dumps(
                    [
                        {"name": c.name, "repo": str(c.repo), "paths": list(c.paths)}
                        for c in comps
                    ],
                    indent=2,
                )
            )
        for c in [] if as_json else comps:
            print(f"{c.name:45} {c.repo.name:28} {', '.join(c.paths)[:80]}")
        return 0
    if sub == "resolve":
        res = resolve(paths, args.files, args.repo)
        if as_json:
            print(json.dumps(res.__dict__, indent=2, sort_keys=True))
            return 0
        for name, files in sorted(res.owned.items()):
            print(f"{name}: {', '.join(files)}")
        for file in res.unmapped:
            print(f"(no component skill): {file}")
        for file, owners in res.conflicts.items():
            print(f"CONFLICT {file}: {', '.join(owners)}")
        return 1 if res.conflicts else 0
    if sub == "context":
        lines = context_lines(paths, Path(args.cwd))
        print("\n".join(lines) if lines else "no component skills for this folder")
        return 0
    if sub == "stale":
        items = stale(paths)
        if args.write:
            out = paths.agents_dir / "pending" / "components-stale.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(out, stale_report(paths, items, clock.today()))
        if as_json:
            print(json.dumps([s.__dict__ for s in items], indent=2))
        else:
            print(stale_report(paths, items, clock.today()), end="")
        return 0
    if sub == "check":
        clash = overlaps(paths)
        if as_json:
            print(json.dumps(clash, indent=2, sort_keys=True))
        for file, owners in [] if as_json else sorted(clash.items()):
            print(f"CONFLICT {file}: {', '.join(owners)}")
        if not as_json:
            print(
                f"{len(load(paths))} component skill(s), "
                f"{len(clash)} file(s) with two owners"
            )
        return 1 if clash else 0
    if sub == "suggest":
        names = suggest(paths, args.text)
        print("\n".join(f"skill:{n}" for n in names) if names else "no component match")
        return 0
    if sub == "stats":
        data = stats(paths, args.days)
        if as_json:
            print(json.dumps(data, indent=2, sort_keys=True))
        else:
            for key, value in data.items():
                print(f"{key}: {value}")
        return 0
    return 2
