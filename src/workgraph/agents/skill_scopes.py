# SPDX-License-Identifier: Apache-2.0
"""Skills loaded only in some projects.

``~/.agents/skill-scopes.json`` names skills (fnmatch patterns) and the
projects (path globs, ``~`` = home) where they load::

    {"scopes": [{"skills": ["cmp-acme-*"],
                 "projects": ["~/work/acme/*"]}]}

Every skill's name and description is listed in each agent session, so a
family of skills used in one group of repos costs tokens in every other
folder. With scopes, sync:

- keeps ``~/.agents/skills`` (the central folder) whole: tools, parking and
  doctor read it as today;
- builds ``~/.agents/skills-global``: one link per central skill that no scope
  names, and points each client that can read project skills
  (``project_skills`` in clients.toml) at it instead of the central folder;
- links each scoped skill into the matching git repos, in every client's
  ``project_skills`` folder (``.claude/skills/<name>``, ``.agents/skills/<name>``),
  and adds each link to the repo's ``.git/info/exclude`` (local only).

A client without ``project_skills`` keeps every skill (today's behaviour).
Without the scopes file nothing changes; links sync wrote earlier are taken
back. Sync never replaces a file or folder it did not write, and never writes
through a symlinked folder. What it wrote is kept in
``~/.agents/skill-scopes-state.json``.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.scope_paths import exclude, inside, repo_dirs


@dataclass(frozen=True, slots=True)
class Scope:
    skills: tuple[str, ...]  # fnmatch patterns over central skill names
    projects: tuple[str, ...]  # path globs; a leading ~ is the hub's home


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "skill-scopes.json"


def state_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "skill-scopes-state.json"


def global_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "skills-global"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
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


def _central_names(paths: HubPaths) -> list[str]:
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
    names = _central_names(paths)
    return {
        n
        for n in names
        for s in scopes
        if any(fnmatch.fnmatchcase(n, p) for p in s.skills)
    }


def link_target(paths: HubPaths, project_skills: str | None) -> Path:
    """Where a client's global skills folder should point."""
    if project_skills and active(paths):
        return global_dir(paths)
    return paths.skills_dir


def is_hub_skills_dir(paths: HubPaths, path: Path) -> bool:
    """The central folder or the scoped global view (doctor, uninstall)."""
    try:
        real = path.resolve()
    except OSError:
        return False
    return real in (paths.skills_dir.resolve(), global_dir(paths).resolve())


def _ours(link: Path, central: Path) -> bool:
    """A symlink that points at a folder in the central skills folder."""
    if not link.is_symlink():
        return False
    target = Path(os.readlink(link))
    target = target if target.is_absolute() else link.parent / target
    return target.parent.resolve() == central.resolve()


def sync_global(ctx: SyncContext) -> None:
    """Build ``skills-global``: every central skill no scope names."""
    paths = ctx.paths
    gdir = global_dir(paths)
    central = paths.skills_dir
    if not active(paths):
        return
    if not ctx.dry_run:
        gdir.mkdir(parents=True, exist_ok=True)
    # A real folder here was written through a client link: adopt it centrally.
    for item in sorted(gdir.iterdir()) if gdir.is_dir() else []:
        if item.is_symlink() or item.name.startswith("."):
            continue
        dest = central / item.name
        if dest.exists() or dest.is_symlink():
            ctx.warn(f"skills-global/{item.name} exists centrally too; left in place")
            continue
        ctx.change(f"skills: adopted {item.name} from skills-global")
        if not ctx.dry_run:
            shutil.move(str(item), dest)
    hidden = scoped_names(paths)
    want = [n for n in _central_names(paths) if n not in hidden]
    added = removed = 0
    for name in want:
        link = gdir / name
        if link.is_symlink() and _ours(link, central):
            continue
        if link.exists():
            continue  # not ours (left in place above)
        added += 1
        if not ctx.dry_run:
            link.symlink_to(central / name)
    for item in sorted(gdir.iterdir()) if gdir.is_dir() else []:
        if item.name not in want and _ours(item, central):
            removed += 1
            if not ctx.dry_run:
                item.unlink()
    if added or removed:
        ctx.change(f"skills-global: +{added} -{removed}")
    ctx.log(
        f"{'skills':10} global view: {len(want)} skill(s), {len(hidden)} scoped"
        + (f" (+{added} -{removed})" if added or removed else "")
    )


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
    central = paths.skills_dir
    scopes = load(paths)
    old = [Path(p) for p in _read(state_path(paths)).get("links") or []]
    if not scopes and not old:
        return
    folders = _project_folders(ctx) if scopes else []
    names = _central_names(paths)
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
    made = 0
    tracked_in: dict[tuple[Path, str], set[str]] = {}
    excluded: dict[tuple[Path, str], set[str]] = {}
    for link, name in sorted(wanted.items()):
        if link.is_symlink() and _ours(link, central):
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
            link.symlink_to(central / name)
    for (repo, folder), names_here in sorted(excluded.items()):
        if _folder_untracked(tracked_in, ctx, repo, folder):
            exclude(ctx, repo, folder + "/")  # one line for the whole folder
            continue
        for name in sorted(names_here):
            exclude(ctx, repo, f"{folder}/{name}")
    gone = 0
    keep = set(written)
    for link in old:
        if str(link) in keep or not _ours(link, central):
            continue
        gone += 1
        if not ctx.dry_run:
            link.unlink()
            for parent in (link.parent, link.parent.parent):
                try:
                    parent.rmdir()  # only if now empty
                except OSError:
                    break
    if made or gone:
        ctx.change(f"skills: project links +{made} -{gone}")
    if scopes or gone:
        ctx.log(f"{'skills':10} project links: {len(written)} (+{made} -{gone})")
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
