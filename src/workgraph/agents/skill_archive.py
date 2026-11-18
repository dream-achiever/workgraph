# SPDX-License-Identifier: Apache-2.0
"""Archive finished e2e test skills (plan v3 D6.3, ADR-0068).

Every code change gets an ``e2e-<id>`` skill. Once the change is merged, the
skill only adds noise to every agent's skill list. A skill is **finished**
when either:

1. it names a repo and a branch, and that branch is merged into the repo's
   default branch (local refs only: no fetch), or
2. a work item whose status is ``done`` names the skill (its folder in
   ``files``, or ``e2e-<id>`` in its title or log).

A skill names its branch in front matter (``repo:`` and ``branch:``, also
under ``metadata:``) or in a body line such as ```repo` branch `name```.
A bare repo name is resolved under the hub's project roots
(``~/.agents/projects/config.json``).

``agents skills archive --merged`` lists them (dry run); ``--yes`` moves each
into ``~/.agents/skills-archive/``, never deleting anything.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.context import HubPaths

_FM_RE = re.compile(r"^---\n(.*?)\n---", re.S)
_KEY_RE = re.compile(r"^\s*(repo|branch)\s*:\s*['\"]?([^'\"\n#]+?)['\"]?\s*$", re.M)
_BODY_RE = re.compile(r"`(?P<repo>[\w./~-]+)`\s+branch\s+`(?P<branch>[^`\s]+)`")

GitRunner = Callable[[Path, list[str]], tuple[int, str]]


@dataclass(frozen=True, slots=True)
class Finished:
    name: str
    path: Path
    reason: str


def _git(repo: Path, args: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, timeout=20, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return done.returncode, done.stdout.strip()


def branch_refs(text: str) -> list[tuple[str, str]]:
    """``(repo, branch)`` pairs a SKILL.md names."""
    pairs: list[tuple[str, str]] = []
    fm = _FM_RE.match(text)
    if fm:
        keys = dict((k, v.strip()) for k, v in _KEY_RE.findall(fm.group(1)))
        if keys.get("repo") and keys.get("branch"):
            pairs.append((keys["repo"], keys["branch"]))
    pairs.extend((m["repo"], m["branch"]) for m in _BODY_RE.finditer(text))
    return list(dict.fromkeys(pairs))


def _roots(paths: HubPaths) -> list[Path]:
    try:
        data = json.loads(paths.projects_config.read_text(encoding="utf-8"))
    except (OSError, ValueError, AttributeError):
        return []
    return [Path(r).expanduser() for r in data.get("roots") or [] if r]


def resolve_repo(paths: HubPaths, name: str) -> Path | None:
    raw = Path(name).expanduser()
    if raw.is_absolute() and (raw / ".git").exists():
        return raw
    for root in _roots(paths):
        for candidate in (root / name, *root.glob(f"*/{name}")):
            if (candidate / ".git").exists():
                return candidate
    return None


def default_branch(repo: Path, git: GitRunner = _git) -> str | None:
    code, out = git(repo, ["symbolic-ref", "--quiet", "--short",
                           "refs/remotes/origin/HEAD"])  # fmt: skip
    if code == 0 and out:
        return out
    for name in ("origin/main", "origin/master", "main", "master"):
        if git(repo, ["rev-parse", "--verify", "--quiet", name])[0] == 0:
            return name
    return None


def merged(repo: Path, branch: str, git: GitRunner = _git) -> bool:
    base = default_branch(repo, git)
    if base is None:
        return False
    for ref in (branch, f"origin/{branch}"):
        if git(repo, ["rev-parse", "--verify", "--quiet", ref])[0] != 0:
            continue
        return git(repo, ["merge-base", "--is-ancestor", ref, base])[0] == 0
    return False


def _done_work_text(paths: HubPaths) -> list[str]:
    from workgraph.agents import worklog

    out = []
    for item in worklog._all_items(paths, None, include_done=True):
        if item.get("status") == "done":
            out.append(json.dumps(item))
    return out


def finished_skills(paths: HubPaths, git: GitRunner = _git) -> list[Finished]:
    root = paths.agents_dir / "skills"
    if not root.is_dir():
        return []
    try:
        done_text = _done_work_text(paths)
    except (OSError, ValueError):
        done_text = []
    out: list[Finished] = []
    for skill in sorted(root.glob("e2e-*/SKILL.md")):
        folder = skill.parent
        if folder.is_symlink():
            continue
        try:
            text = skill.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        reason = ""
        for repo_name, branch in branch_refs(text):
            repo = resolve_repo(paths, repo_name)
            if repo is not None and merged(repo, branch, git):
                reason = f"branch {branch} is merged in {repo.name}"
                break
        if not reason:
            needle = re.compile(rf"(?<![\w-]){re.escape(folder.name)}(?![\w-])")
            if any(needle.search(t) for t in done_text):
                reason = "its work item is done"
        if reason:
            out.append(Finished(folder.name, folder, reason))
    return out


def archive(paths: HubPaths, items: list[Finished]) -> list[Path]:
    """Move each skill folder into ``skills-archive``; return new paths."""
    dest_root = paths.agents_dir / "skills-archive"
    dest_root.mkdir(parents=True, exist_ok=True)
    moved = []
    for item in items:
        dest = dest_root / item.name
        if dest.exists():
            dest = dest_root / f"{item.name}.{int(item.path.stat().st_mtime)}"
        shutil.move(str(item.path), str(dest))
        moved.append(dest)
    return moved
