# SPDX-License-Identifier: Apache-2.0
"""Skills loaded only in some projects.

``~/.agents/skill-scopes.json`` names skills (fnmatch patterns) and the
projects (path globs, ``~`` = home) where they load::

    {"scopes": [{"skills": ["cmp-acme-*"],
                 "projects": ["~/work/acme/*"]}]}

Every skill's name and description is listed in each agent session, so a
family of skills used in one group of repos costs tokens in every other
folder. Cursor, Codex, Gemini, Copilot and OpenCode read ``~/.agents/skills``
themselves, so with scopes sync:

- moves the store once to ``~/.agents/skill-store`` (``HubPaths.skills_dir``
  follows it, so every hub command reads the whole store);
- keeps ``~/.agents/skills`` as the global view: one link per store entry no
  scope names. A folder written into the view is moved into the store;
- points each client with ``project_skills`` (clients.toml) at the view, and a
  client without one at the store (it keeps every skill);
- links each scoped skill into the matching git repos, in every client's
  ``project_skills`` folder (``.claude/skills/<name>``, ``.agents/skills/<name>``),
  excluded in the repo's ``.git/info/exclude`` (local only).

Without the scopes file nothing moves. Sync never replaces a file or folder it
did not write, and never writes through a symlinked folder. Project links are
kept in ``~/.agents/skill-scopes-state.json``.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.scope_paths import exclude, inside, repo_dirs
from workgraph.state import read_json


@dataclass(frozen=True, slots=True)
class Scope:
    skills: tuple[str, ...]  # fnmatch patterns over stored skill names
    projects: tuple[str, ...]  # path globs; a leading ~ is the hub's home


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "skill-scopes.json"


def state_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "skill-scopes-state.json"


def legacy_global_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "skills-global"


def view_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "skills"


def migrated(paths: HubPaths) -> bool:
    """The store moved to ``skill-store``; ``~/.agents/skills`` is the view."""
    return paths.skill_store.is_dir()


def global_dir(paths: HubPaths) -> Path:
    """The global view: ``~/.agents/skills`` after the move, else ``skills-global``."""
    return view_path(paths) if migrated(paths) else legacy_global_dir(paths)


def _read(path: Path) -> dict[str, Any]:
    try:
        data = read_json(path, default={})
    except OSError:
        return {}
    return data if isinstance(data, dict) else {}


def load(paths: HubPaths) -> list[Scope]:
    out = []
    for raw in _read(config_path(paths)).get("scopes") or []:
        if not isinstance(raw, dict):
            continue
        skills = tuple(str(s) for s in raw.get("skills") or [] if s)
        projects = tuple(str(p) for p in raw.get("projects") or [] if p)
        if skills and projects:
            out.append(Scope(skills, projects))
    return out


def active(paths: HubPaths) -> bool:
    return bool(load(paths))


def _stored_names(paths: HubPaths) -> list[str]:
    root = paths.skills_dir
    if not root.is_dir():
        return []
    return sorted(
        p.name
        for p in root.iterdir()
        if not p.name.startswith(".") and (p / "SKILL.md").is_file()
    )


def scoped_names(paths: HubPaths, scopes: list[Scope] | None = None) -> set[str]:
    scopes = load(paths) if scopes is None else scopes
    names = _stored_names(paths)
    return {
        n
        for n in names
        for s in scopes
        if any(fnmatch.fnmatchcase(n, p) for p in s.skills)
    }


def link_target(paths: HubPaths, project_skills: str | None) -> Path:
    """Where a client's global skills folder should point.

    A client that can read project skills sees the global view; one that
    cannot keeps every skill (the store)."""
    if project_skills and migrated(paths):
        return view_path(paths)
    if project_skills and active(paths):
        return legacy_global_dir(paths)
    return paths.skills_dir


def is_hub_skills_dir(paths: HubPaths, path: Path) -> bool:
    """The store or a global view (doctor, uninstall)."""
    try:
        real = path.resolve()
    except OSError:
        return False
    roots = (paths.skills_dir, view_path(paths), legacy_global_dir(paths))
    return real in {r.resolve() for r in roots}


def _roots(paths: HubPaths) -> set[Path]:
    """Folders a link of ours may point into (the store and its old places)."""
    return {
        r.resolve()
        for r in (paths.skills_dir, view_path(paths), legacy_global_dir(paths))
    }


def _ours(link: Path, roots: set[Path]) -> bool:
    """A symlink pointing at an entry of the store (or of its old places)."""
    if not link.is_symlink():
        return False
    target = Path(os.readlink(link))
    target = target if target.is_absolute() else link.parent / target
    try:
        return target.parent.resolve() in roots
    except OSError:
        return False


def _points_at(link: Path, target: Path) -> bool:
    return link.is_symlink() and Path(os.readlink(link)) == target


SKIP = {".DS_Store"}


def migrate(ctx: SyncContext) -> None:
    """Move the store off ``~/.agents/skills`` (once, when scopes exist).

    Cursor, Codex, Gemini, Copilot and OpenCode read ``~/.agents/skills``
    themselves, so a skill can only be kept out of their global list when that
    folder is a view. One rename on the same disk: every relative link inside
    the store keeps working."""
    paths = ctx.paths
    old = view_path(paths)
    if migrated(paths) or not active(paths) or old.is_symlink() or not old.is_dir():
        return
    ctx.change("skills: store moved to ~/.agents/skill-store")
    ctx.log(f"{'skills':10} store ~/.agents/skills -> ~/.agents/skill-store")
    if ctx.dry_run:
        return
    os.rename(old, paths.skill_store)
    old.mkdir()


def _archive_conflict(ctx: SyncContext, name: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = ctx.paths.agents_dir / "skills-archive" / f"view-conflict-{stamp}" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def sync_global(ctx: SyncContext) -> None:
    """Build the global view: every store entry no scope names."""
    paths = ctx.paths
    if not (active(paths) or migrated(paths)):
        return
    view = global_dir(paths)
    store = paths.skills_dir
    roots = _roots(paths)
    if not ctx.dry_run:
        view.mkdir(parents=True, exist_ok=True)
    # A real folder in the view was written past the store (an installer, an
    # old script): move it into the store. Same name in the store = the newer
    # write wins; the older copy goes to skills-archive.
    for item in sorted(view.iterdir()) if view.is_dir() else []:
        if item.is_symlink() or item.name in SKIP:
            continue
        dest = store / item.name
        if dest.exists() or dest.is_symlink():
            ctx.warn(
                f"skills: {item.name} was written into the view; it replaces the "
                "stored copy (old copy in ~/.agents/skills-archive)"
            )
            if not ctx.dry_run:
                shutil.move(str(dest), _archive_conflict(ctx, item.name))
        ctx.change(f"skills: stored {item.name} written into the view")
        if not ctx.dry_run:
            shutil.move(str(item), dest)
    hidden = scoped_names(paths)
    entries = sorted(p.name for p in store.iterdir()) if store.is_dir() else []
    want = [n for n in entries if n not in hidden and n not in SKIP]
    if not migrated(paths):  # the old view held skills only
        want = [n for n in want if not n.startswith(".") and n in _stored_names(paths)]
    added = removed = 0
    for name in want:
        link = view / name
        if _points_at(link, store / name):
            continue
        if link.exists() and not _ours(link, roots):
            continue  # not ours
        added += 1
        if not ctx.dry_run:
            if link.is_symlink():
                link.unlink()
            link.symlink_to(store / name)
    for item in sorted(view.iterdir()) if view.is_dir() else []:
        if item.name not in want and _ours(item, roots):
            removed += 1
            if not ctx.dry_run:
                item.unlink()
    if added or removed:
        ctx.change(
            f"skills: global view {len(want)} entries "
            f"(added {added}, removed {removed})"
        )
    ctx.log(
        f"{'skills':10} global view: {len(want)} entries, {len(hidden)} scoped"
        + (f" (added {added}, removed {removed})" if added or removed else "")
    )
    if migrated(paths):
        _drop_legacy_view(ctx, roots)


def _drop_legacy_view(ctx: SyncContext, roots: set[Path]) -> None:
    """``skills-global`` is not used once the store moved: take back our links."""
    old = legacy_global_dir(ctx.paths)
    if not old.is_dir() or old.is_symlink():
        return
    for item in sorted(old.iterdir()):
        if _ours(item, roots) and not ctx.dry_run:
            item.unlink()
    if not ctx.dry_run and not any(old.iterdir()):
        old.rmdir()
        ctx.change("skills: removed ~/.agents/skills-global (replaced by the view)")


def _project_folders(ctx: SyncContext) -> list[str]:
    from workgraph.agents.client_table import load_clients

    out = []
    for c in load_clients(ctx.paths).values():
        folder = c.project_skills
        if folder and c.skills and ctx.manages(c.name) and folder not in out:
            out.append(folder)
    return out


def sync_projects(ctx: SyncContext) -> None:
    """Link scoped skills into their repos; take back links no longer wanted."""
    paths = ctx.paths
    store = paths.skills_dir
    roots = _roots(paths)
    scopes = load(paths)
    old = [Path(p) for p in _read(state_path(paths)).get("links") or []]
    if not scopes and not old:
        return
    folders = _project_folders(ctx) if scopes else []
    names = _stored_names(paths)
    wanted: dict[Path, str] = {}
    for scope in scopes:
        hits = [
            n for n in names if any(fnmatch.fnmatchcase(n, p) for p in scope.skills)
        ]
        for repo in repo_dirs(scope.projects, paths.home):
            for folder in folders:
                if not inside(repo, folder):
                    ctx.warn(
                        f"skip {repo.name}/{folder}: a symlink leads outside the repo"
                    )
                    continue
                for n in hits:
                    wanted[repo / folder / n] = n
    written: list[str] = []
    made = moved = 0
    tracked_in: dict[tuple[Path, str], set[str]] = {}
    excluded: dict[tuple[Path, str], set[str]] = {}
    for link, name in sorted(wanted.items()):
        if link.is_symlink() and _ours(link, roots):
            if not _points_at(link, store / name):  # made before the store moved
                moved += 1
                if not ctx.dry_run:
                    link.unlink()
                    link.symlink_to(store / name)
            written.append(str(link))
            excluded.setdefault(_key(link), set()).add(name)
            continue
        if link.exists() or link.is_symlink():
            continue  # the repo's own skill or someone else's link: never replaced
        key = _key(link)
        if key not in tracked_in:
            tracked_in[key] = _tracked_names(ctx, *key)
        if name in tracked_in[key]:
            continue
        made += 1
        written.append(str(link))
        excluded.setdefault(key, set()).add(name)
        if not ctx.dry_run:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(store / name)
    for (repo, folder), names_here in sorted(excluded.items()):
        if _folder_untracked(tracked_in, ctx, repo, folder):
            exclude(ctx, repo, folder + "/")  # one line for the whole folder
            continue
        for name in sorted(names_here):
            exclude(ctx, repo, f"{folder}/{name}")
    gone = 0
    keep = set(written)
    for link in old:
        if str(link) in keep or not _ours(link, roots):
            continue
        gone += 1
        if not ctx.dry_run:
            link.unlink()
            for parent in (link.parent, link.parent.parent):
                try:
                    parent.rmdir()  # only if now empty
                except OSError:
                    break
    if made or gone or moved:
        ctx.change(
            f"skills: project links added {made}, removed {gone}, re-pointed {moved}"
        )
    if scopes or gone:
        ctx.log(
            f"{'skills':10} project links: {len(written)} "
            f"(added {made}, removed {gone}, re-pointed {moved})"
        )
    if not ctx.dry_run:
        data = {"links": sorted(written)}
        if written or state_path(paths).exists():
            ctx.write_text(state_path(paths), json.dumps(data, indent=2) + "\n")


def _key(link: Path) -> tuple[Path, str]:
    """(repo, skills folder relative to the repo) of a project link."""
    repo = _repo_of(link)
    return repo, str(link.parent.relative_to(repo))


def _tracked_names(ctx: SyncContext, repo: Path, folder: str) -> set[str]:
    """Skill folders git tracks under ``repo/folder`` (one git call per folder)."""
    done = ctx.run(["git", "-C", str(repo), "ls-files", "-z", "--", folder])
    if done.returncode:
        return set()
    prefix = folder.rstrip("/") + "/"
    return {
        p[len(prefix) :].split("/", 1)[0]
        for p in done.stdout.split("\0")
        if p.startswith(prefix)
    }


def _folder_untracked(
    seen: dict[tuple[Path, str], set[str]], ctx: SyncContext, repo: Path, folder: str
) -> bool:
    """True when git tracks nothing in the folder, so one exclude line covers it."""
    key = (repo, folder)
    if key not in seen:
        seen[key] = _tracked_names(ctx, repo, folder)
    return not seen[key]


def _repo_of(path: Path) -> Path:
    for parent in path.parents:
        if (parent / ".git").exists():
            return parent
    raise ValueError(f"{path} is not inside a git repo")


def written_links(paths: HubPaths) -> set[str]:
    return {str(p) for p in _read(state_path(paths)).get("links") or []}
