# SPDX-License-Identifier: Apache-2.0
"""Keep study, career and job features aligned with your goal file.

``workgraph agents goal file PATH`` names one Markdown (or text) file that
says what you are aiming for. Every ``study`` and ``career`` command (the
scheduled jobs too) first checks that file: when its content changed since
the last sync, the features that read their own settings are updated from it:

- study: the roles of ``Main:``/``Backup:`` lines become the priority roles
  and lead the rotation; ``Jobs also:``/``Stretch:`` roles join the rotation.
  Mocks follow too, as the mock role is the first study role.
- job leads: each goal role's boost words are added to ``include``.
- website index: the goal tree (``site_goal``, default ``goal``) is rebuilt
  from the goal text, so pages are scored for the new goal.

Nothing is removed that you added by hand (other roles, words, goals). With no
goal file set, nothing changes. A line starting with ``Why``, ``How to apply``
or ``Version log`` (bold or a heading) ends the goal text, so notes and old
versions below it do not count.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

TIERS = ("main", "backup", "also", "stretch")
PRIORITY_TIERS = ("main", "backup")
_LABEL = re.compile(
    r"^[\s>*_-]*\**\s*(main|primary|backup|secondary|jobs? also|also|stretch)\b"
    r"[^:\n]*:\**\s*(.*)$",
    re.I | re.M,
)
_TIER_OF = {
    "primary": "main",
    "secondary": "backup",
    "jobs also": "also",
    "job also": "also",
}
_END = re.compile(
    r"^\s*(\*\*|#+\s*)(why|how to apply|version log|history)\b", re.I | re.M
)
# goal role words -> (study role in curriculum.toml, job-lead boost words)
ROLE_MAP: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (r"forward[- ]deployed|\bfde\b", "forward-deployed", ("forward deployed", "deployed engineer")),  # noqa: E501
    (r"\binference\b|model serving", "inference-engineer", ("inference", "model serving")),  # noqa: E501
    (r"\bagentic\b", "agentic-engineering", ("agentic",)),
    (r"ai platform|ai engineer|applied ai", "ai-engineer", ("ai platform", "applied ai")),  # noqa: E501
    (r"backend|distributed|software engineer|\bsde\b|\bswe\b", "backend-senior", ()),
    (r"principal|staff engineer", "principal-engineer", ()),
)  # fmt: skip


@dataclass
class Parsed:
    digest: str
    version: str = ""
    text: str = ""  # the goal text (frontmatter and notes left out)
    tiers: dict[str, list[str]] = field(default_factory=dict)  # tier -> roles
    boosts: list[str] = field(default_factory=list)

    @property
    def priority(self) -> list[str]:
        return _uniq(r for t in PRIORITY_TIERS for r in self.tiers.get(t, []))

    @property
    def rotation(self) -> list[str]:
        return _uniq(r for t in TIERS for r in self.tiers.get(t, []))


def _uniq(items: Any) -> list[str]:
    out: list[str] = []
    for x in items:
        if x not in out:
            out.append(x)
    return out


def roles_in(text: str) -> tuple[list[str], list[str]]:
    """(study roles, boost words) a role description names, in text order."""
    hits = []
    for rx, role, words in ROLE_MAP:
        m = re.search(rx, text, re.I)
        if m:
            hits.append((m.start(), role, words))
    hits.sort()
    return [h[1] for h in hits], [w for h in hits for w in h[2]]


def parse(raw: str) -> Parsed:
    digest = hashlib.sha256(raw.encode()).hexdigest()[:16]
    body = re.sub(r"\A---\n.*?\n---\n", "", raw, flags=re.S)
    end = _END.search(body)
    body = body[: end.start()] if end else body
    ver = re.search(r"\(v(\d+)\b|\bv(\d+)\b", body)
    p = Parsed(digest, f"v{ver.group(1) or ver.group(2)}" if ver else "")
    p.text = " ".join(re.sub(r"\*\*|`|\[\[|\]\]", "", body).split())
    boosts: list[str] = []
    for m in _LABEL.finditer(body):
        label = " ".join(m.group(1).lower().split())
        tier = _TIER_OF.get(label, label)
        what = re.split(r"\(|\*\*", m.group(2))[0]
        roles, words = roles_in(what)
        p.tiers.setdefault(tier, [])
        p.tiers[tier] = _uniq([*p.tiers[tier], *roles])
        if tier != "stretch":
            boosts += words
    if not p.tiers:  # no labelled lines: every role named, as main
        roles, boosts = roles_in(p.text)
        p.tiers = {"main": roles} if roles else {}
    p.boosts = _uniq(boosts)
    return p


# ---------------------------------------------------------------- state


def state_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "goal.json"


def load_state(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(paths: HubPaths, data: dict[str, Any]) -> None:
    p = state_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def goal_file(state: dict[str, Any]) -> Path | None:
    f = str(state.get("file") or "")
    return Path(f).expanduser() if f else None


# ---------------------------------------------------------------- apply


def _study(paths: HubPaths, p: Parsed, dry: bool) -> str:
    from workgraph.agents.hub import curriculum
    from workgraph.agents.hub import study_config as cfgmod

    known = set(curriculum.load_roles(paths))
    rotation = [r for r in p.rotation if r in known]
    if not rotation:
        return ""
    cfg = cfgmod.load(paths)
    roles = _uniq([*rotation, *cfg.roles])
    prio = _uniq([*(r for r in p.priority if r in known), *cfg.priority_roles])
    if roles == cfg.roles and prio == cfg.priority_roles:
        return ""
    cfg.roles, cfg.priority_roles = roles, prio
    if not dry:
        cfgmod.save(paths, cfg)
    return f"study priority {', '.join(prio)}; rotation starts {', '.join(roles[:3])}"


def _leads(paths: HubPaths, p: Parsed, dry: bool) -> str:
    lcfg = feature_hooks.load("career.leads.config")

    cfg = lcfg.load(paths)
    have = {w.lower() for w in cfg.include}
    new = [w for w in p.boosts if w.lower() not in have]
    if not new:
        return ""
    cfg.include = [*cfg.include, *new]
    if not dry:
        lcfg.save(paths, cfg)
    return f"job leads boost {', '.join(new)}"


def _site_tracks(
    paths: HubPaths, p: Parsed, name: str, state: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    """(tracks the goal text gives now, the stored plan row, stale): stale
    when the presets in the code now give other tracks than the last sync
    applied (``state["site_tracks"]``; without it, the stored row's), e.g. a
    release raised a preset's weight (career 0.4 -> 0.6, 2026-12-26). Hand
    edits to the plan's tracks stay until the code or the goal file changes."""
    gm = feature_hooks.load("study.siteindex_goal")
    tree = feature_hooks.load("study.siteindex_goaltree")

    tracks = tree.tracks_from_text(p.text)
    rows = gm._read(gm.goals_path(paths)).get("goals") or []
    old: dict[str, Any] = next((r for r in rows if r.get("name") == name), {})
    applied = state.get("site_tracks", old.get("tracks"))
    stale = bool(tracks) and bool(old.get("tracks")) and applied != tracks
    return tracks, old, stale


def _site(
    paths: HubPaths,
    p: Parsed,
    name: str,
    dry: bool,
    state: dict[str, Any] | None = None,
) -> str:
    tree = feature_hooks.load("study.siteindex_goaltree")
    state = {} if state is None else state

    tracks, old, stale = _site_tracks(paths, p, name, state)
    if not tracks:
        return ""
    if old.get("text") == p.text and old.get("tracks") and not stale:
        return ""
    if not dry:
        tree.save(paths, name, p.text, tracks, str(old.get("level") or ""))
        state["site_tracks"] = tracks
    return f"site goal {name}: {len(tracks)} tracks"


def sync(paths: HubPaths, dry: bool = False, force: bool = False) -> list[str] | None:
    """Apply the goal file if it changed; the changes made, or None if none
    was needed (no file set, unchanged, or unreadable)."""
    state = load_state(paths)
    path = goal_file(state)
    if path is None or not path.is_file():
        return None
    p = parse(path.read_text(encoding="utf-8", errors="replace"))
    site_goal = str(state.get("site_goal") or "goal")
    unchanged = p.digest == state.get("synced") and not force
    if unchanged and not _site_tracks(paths, p, site_goal, state)[2]:
        return None
    done = [
        x
        for x in (
            _study(paths, p, dry),
            _leads(paths, p, dry),
            _site(paths, p, site_goal, dry, state),
        )
        if x
    ]
    if not dry:
        state.update(
            synced=p.digest,
            version=p.version,
            synced_at=clock.local().isoformat(timespec="seconds"),
            applied=done,
        )
        save_state(paths, state)
    return done


def ensure(paths: HubPaths) -> None:
    """Called before every study/career command; never fails the command."""
    try:
        done = sync(paths)
    except Exception as exc:
        report.exception("goalsync", "ensure", exc)
        print(f"goal sync skipped: {exc}", file=sys.stderr)
        return
    if done:
        print("goal changed, aligned: " + "; ".join(done), file=sys.stderr)


# ---------------------------------------------------------------- CLI


def add_goal_parser(asub: Any) -> None:
    g = asub.add_parser("goal", help="Your goal file: study, career and jobs follow it")
    gs = g.add_subparsers(dest="goal_command")
    f = gs.add_parser("file", help="Set the goal file (and sync now)")
    f.add_argument("path")
    f.add_argument(
        "--site-goal", default="", help="site index goal tree to keep in step"
    )
    s = gs.add_parser("sync", help="Apply the goal file now")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true", help="even if it did not change")
    gs.add_parser("status", help="The goal file, its roles and the last sync")


def cmd_goal(args: argparse.Namespace, paths: HubPaths) -> int:
    command = getattr(args, "goal_command", None) or "status"
    state = load_state(paths)
    if command == "file":
        path = Path(args.path).expanduser().resolve()
        if not path.is_file():
            print(f"no such file: {path}", file=sys.stderr)
            return 2
        state["file"] = str(path)
        if args.site_goal:
            state["site_goal"] = args.site_goal
        state.pop("synced", None)
        save_state(paths, state)
        print(f"goal file: {path}")
        command, args.dry_run, args.force = "sync", False, True
    if command == "sync":
        done = sync(paths, dry=args.dry_run, force=args.force)
        if done is None:
            print(
                "nothing to do (no goal file set, or unchanged; --force applies again)"
            )
        else:
            prefix = "would change: " if args.dry_run else "aligned: "
            print(prefix + ("; ".join(done) or "already in step"))
        return 0
    gpath = goal_file(state)
    if gpath is None:
        print("no goal file set: workgraph agents goal file PATH")
        return 0
    p = (
        parse(gpath.read_text(encoding="utf-8", errors="replace"))
        if gpath.is_file()
        else None
    )
    print(f"goal file: {gpath}" + ("" if p else " (missing)"))
    if p:
        print(
            f"version: {p.version or '-'}; "
            f"changed since sync: {p.digest != state.get('synced')}"
        )
        for t in TIERS:
            if p.tiers.get(t):
                print(f"   {t:8} {', '.join(p.tiers[t])}")
    print(
        f"last sync: {state.get('synced_at') or 'never'}; "
        f"site goal: {state.get('site_goal') or 'goal'}"
    )
    return 0
