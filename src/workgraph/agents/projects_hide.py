# SPDX-License-Identifier: Apache-2.0
"""Hide and unhide a repo's agent files (sparse checkout), the per-repo project
config, and the automatic re-hide once the agent-file commit is upstream.

Split out of :mod:`workgraph.agents.projects` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import fnmatch
import json
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import SyncContext

AGENT_GLOBS: tuple[str, ...] = (
    "AGENTS.md", "AGENT.md", "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md",
    ".cursorrules", ".windsurfrules",
    "**/AGENTS.md", "**/CLAUDE.md", "**/GEMINI.md",
    ".cursor/rules/**", ".github/copilot-instructions.md", ".github/instructions/**",
    ".junie/guidelines.md", ".junie/guidelines/**", ".kiro/steering/**",
    ".aiassistant/rules/**",
    ".cursor/mcp.json", ".mcp.json", ".vscode/mcp.json", ".junie/mcp/mcp.json",
    ".kiro/settings/mcp.json",
    ".claude/skills/**", ".cursor/skills/**", ".agents/skills/**",
    ".github/skills/**", ".codex/skills/**",
)  # fmt: skip


HOOK_NAMES: tuple[str, ...] = ("post-merge", "post-checkout", "post-rewrite")


HOOK_TAG = "# central-agents-refresh"


DEFAULT_KEEP_GLOBS: tuple[str, ...] = (
    "docs/**", "**/templates/**", "**/node_modules/**", "**/target/**",
    "**/build/**", "**/dist/**",
)  # fmt: skip


@dataclass
class ProjectConfig:
    """``~/.agents/projects/config.json``."""

    roots: list[str] = field(default_factory=list)
    keep_globs: list[str] = field(default_factory=lambda: list(DEFAULT_KEEP_GLOBS))
    skill_sources: list[str] = field(default_factory=list)
    unhidden_repos: list[str] = field(default_factory=list)
    git_hooks: bool = False
    # "table" (default): one row per repo; "compact": repo names on one line
    index_style: str = "table"
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> ProjectConfig:
        known = {
            "roots", "keep_globs", "skill_sources", "unhidden_repos", "git_hooks",
            "index_style",
        }  # fmt: skip
        cfg = cls(extra={k: v for k, v in data.items() if k not in known})
        for key in known & data.keys():
            setattr(cfg, key, data[key])
        return cfg

    def to_mapping(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "roots": self.roots,
            "keep_globs": self.keep_globs,
            "skill_sources": self.skill_sources,
            "unhidden_repos": self.unhidden_repos,
        }
        if self.git_hooks:
            out["git_hooks"] = True
        if self.index_style != "table":
            out["index_style"] = self.index_style
        return {**out, **self.extra}


def load_project_config(ctx: SyncContext) -> ProjectConfig:
    path = ctx.paths.projects_config
    if path.is_file():
        return ProjectConfig.from_mapping(json.loads(path.read_text(encoding="utf-8")))
    cfg = ProjectConfig()  # no roots: project centralisation is opt-in
    ctx.write_text(path, json.dumps(cfg.to_mapping(), indent=2) + "\n")
    return cfg


def save_project_config(ctx: SyncContext, cfg: ProjectConfig) -> None:
    text = json.dumps(cfg.to_mapping(), indent=2) + "\n"
    ctx.write_text(ctx.paths.projects_config, text)


def _git(ctx: SyncContext, repo: Path, *args: str) -> Any:
    return ctx.run(["git", "-C", str(repo), *args])


def _matches(rel: str, globs: tuple[str, ...] | list[str]) -> bool:
    return any(
        fnmatch.fnmatch(rel, g) or (g.startswith("**/") and fnmatch.fnmatch(rel, g[3:]))
        for g in globs
    )


def is_agent_file(rel: str, keep: list[str]) -> bool:
    return _matches(rel, AGENT_GLOBS) and not _matches(rel, keep)


def find_repos(roots: list[str]) -> Iterator[Path]:
    for raw in roots:
        root = Path(raw).expanduser()
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if (
                child.is_dir()
                and (child / ".git").exists()
                and not child.name.endswith(".broken-bak")
            ):
                yield child


def _sparse_patterns(ctx: SyncContext, repo: Path) -> list[str] | None:
    if (
        _git(ctx, repo, "config", "--get", "core.sparseCheckout").stdout.strip()
        != "true"
    ):
        return None
    out = _git(ctx, repo, "sparse-checkout", "list").stdout
    return [line for line in out.splitlines() if line.strip()]


def _hooks_dir(ctx: SyncContext, repo: Path) -> Path:
    common = Path(_git(ctx, repo, "rev-parse", "--git-common-dir").stdout.strip())
    return (common if common.is_absolute() else repo / common) / "hooks"


def _head(ctx: SyncContext, repo: Path) -> str:
    result = _git(ctx, repo, "rev-parse", "HEAD")
    return result.stdout.strip() if result.returncode == 0 else ""


def _unhidden_at(cfg: ProjectConfig) -> dict[str, str]:
    """repo path -> HEAD at unhide (kept in ``extra``: older configs lack it)."""
    value = cfg.extra.get("unhidden_at")
    if not isinstance(value, dict):
        value = {}
        cfg.extra["unhidden_at"] = value
    return value


def rehide_status(
    ctx: SyncContext, repo: Path, since: str, keep: list[str]
) -> tuple[bool, str]:
    """Whether an unhidden repo has finished its agent-file edit.

    Ready means: an agent file changed after ``since`` (the HEAD at unhide),
    no agent-file edit is left uncommitted, and the last commit touching one
    is on the branch's upstream. Requiring a change since unhide stops the
    periodic autosync from re-hiding a repo the moment it is unhidden.
    """
    if not since or _git(ctx, repo, "cat-file", "-t", since).stdout.strip() != "commit":
        return False, "no unhide baseline commit"
    changed = [
        p
        for p in _git(
            ctx, repo, "diff", "--name-only", since, "HEAD"
        ).stdout.splitlines()
        if is_agent_file(p, keep)
    ]
    if not changed:
        return False, "no agent-file commit since unhide"
    dirty = [
        p
        for p in _git(ctx, repo, "diff", "--name-only", "HEAD").stdout.splitlines()
        if is_agent_file(p, keep)
    ]
    if dirty:
        return False, f"uncommitted agent-file edits: {', '.join(sorted(dirty))}"
    upstream = _git(ctx, repo, "rev-parse", "--abbrev-ref", "@{u}")
    if upstream.returncode != 0:
        return False, "branch has no upstream to push to"
    last = _git(
        ctx, repo, "log", "-1", "--format=%H", f"{since}..HEAD", "--", *changed
    ).stdout.strip()
    pushed = _git(ctx, repo, "merge-base", "--is-ancestor", last, "@{u}")
    if not last or pushed.returncode != 0:
        return False, f"agent-file commit not pushed to {upstream.stdout.strip()}"
    return True, f"agent files committed and pushed ({', '.join(sorted(changed))})"


def hide_project(ctx: SyncContext, repo: Path) -> list[str]:
    """Undo ``unhide``: the next project sync hides the repo's agent files again."""
    repo = repo.expanduser().resolve()
    cfg = load_project_config(ctx)
    before = list(cfg.unhidden_repos)
    cfg.unhidden_repos = [
        p for p in cfg.unhidden_repos if Path(p).expanduser().resolve() != repo
    ]
    _unhidden_at(cfg).pop(str(repo), None)
    if cfg.unhidden_repos == before:
        return ["already hidden (not in unhidden_repos)"]
    save_project_config(ctx, cfg)
    return ["will be hidden again on the next `workgraph agents sync`"]


def _auto_rehide(ctx: SyncContext, cfg: ProjectConfig) -> None:
    """Re-hide unhidden repos whose agent-file edit is committed and pushed."""
    if not cfg.unhidden_repos:
        return
    baselines = _unhidden_at(cfg)
    dirty = False
    for raw in list(cfg.unhidden_repos):
        repo = Path(raw).expanduser()
        if not (repo / ".git").exists():
            continue
        key = str(repo.resolve())
        if key not in baselines:
            # Unhidden before baselines existed: start counting from now.
            head = _head(ctx, repo)
            if head:
                baselines[key] = head
                dirty = True
            continue
        ready, why = rehide_status(ctx, repo, baselines[key], cfg.keep_globs)
        if not ready:
            continue
        cfg.unhidden_repos.remove(raw)
        baselines.pop(key, None)
        dirty = True
        ctx.log(f"  re-hide {repo.name}: {why}")
        ctx.change(f"re-hid {repo.name} ({why})")
    if dirty:
        save_project_config(ctx, cfg)


def unhide_project(ctx: SyncContext, repo: Path) -> list[str]:
    """Restore a repo's own agent files and stop hiding them in future."""
    repo = repo.expanduser().resolve()
    if not (repo / ".git").exists():
        raise ValueError(f"not a git repo: {repo}")
    done: list[str] = []
    if _sparse_patterns(ctx, repo) is not None:
        result = _git(ctx, repo, "sparse-checkout", "disable")
        if result.returncode:
            raise RuntimeError(
                f"sparse-checkout disable failed: {result.stderr.strip()}"
            )
        done.append("tracked agent files restored")
    store = ctx.paths.projects_dir / repo.name / "files"
    if store.is_dir():
        copied = 0
        for f in sorted(store.rglob("*")):
            if not f.is_file() or f.name.endswith(".bak"):
                continue
            dest = repo / f.relative_to(store)
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest)
                copied += 1
        done.append(f"{copied} local-only agent file(s) copied back")
    hooks = _hooks_dir(ctx, repo)
    for name in HOOK_NAMES:
        hook = hooks / name
        if hook.is_file() and HOOK_TAG in hook.read_text(
            encoding="utf-8", errors="replace"
        ):
            hook.unlink()
            done.append(f"removed {name} hook")
    cfg = load_project_config(ctx)
    if str(repo) not in cfg.unhidden_repos:
        cfg.unhidden_repos.append(str(repo))
    # Baseline for auto re-hide: sync re-hides once an agent file changed
    # after this commit has been committed and pushed.
    _unhidden_at(cfg)[str(repo)] = _head(ctx, repo)
    save_project_config(ctx, cfg)
    done.append("will no longer be hidden")
    done.append(
        "re-hidden automatically by sync once an agent-file edit is committed "
        "and pushed (or run `workgraph agents hide`)"
    )
    return done


def hidden_repos(ctx: SyncContext) -> list[Path]:
    """Repos under the configured roots that currently have a sparse-checkout."""
    cfg = load_project_config(ctx)
    return [r for r in find_repos(cfg.roots) if _sparse_patterns(ctx, r) is not None]
