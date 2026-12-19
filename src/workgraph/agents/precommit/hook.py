# SPDX-License-Identifier: Apache-2.0
"""Install the pre-commit hook (ADR-0074). Never overwrites a hook or a hook manager."""

from __future__ import annotations

import shlex
from pathlib import Path

from workgraph.agents.precommit.scan import git
from workgraph.state import write_text_atomic

HOOK_MARK = "# workgraph agents precommit (plan v4 D10.4, ADR-0074)"
RUN_LINE = "workgraph agents precommit run"
HOOK_MANAGERS = (
    ".husky",
    ".pre-commit-config.yaml",
    "lefthook.yml",
    "lefthook.yaml",
    ".lefthook.yml",
    ".overcommit.yml",
)


def _fallback_argv() -> str:
    try:
        from workgraph.daemon import resolve_workgraph_executable

        return shlex.join(resolve_workgraph_executable())
    except Exception:  # c) the hook still works through PATH: record why
        from workgraph import report

        report.exception(
            "precommit-hook",
            "resolve the workgraph executable",
            handled=report.Handled.HOOK_MUST_NOT_BLOCK,
        )
        return ""


def hook_text(fallback: str | None = None) -> str:
    fallback = _fallback_argv() if fallback is None else fallback
    lines = [
        "#!/bin/sh",
        HOOK_MARK,
        "# Stops secrets and data dumps before the commit. Do not bypass it with",
        "# --no-verify: remove the secret or the file, or ask a person to review it.",
        "if command -v workgraph >/dev/null 2>&1; then",
        f"  exec {RUN_LINE}",
        "fi",
    ]
    if fallback:
        lines += [f"exec {fallback} agents precommit run"]
    else:
        lines += [
            'echo "pre-commit: workgraph is not installed, so staged changes cannot be '
            'scanned. Commit blocked." >&2',
            "exit 1",
        ]
    return "\n".join(lines) + "\n"


def repo_top(repo: Path) -> Path:
    top = git(repo.expanduser(), "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise ValueError(f"{repo} is not a git repository")
    return Path(top.stdout.strip())


def hook_path(root: Path) -> Path:
    git_dir = git(root, "rev-parse", "--absolute-git-dir").stdout.strip()
    return Path(git_dir) / "hooks" / "pre-commit"


def installed(root: Path) -> bool:
    hook = hook_path(root)
    try:
        return hook.is_file() and RUN_LINE in hook.read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return False


def install(repo: Path) -> tuple[bool, str]:
    """``(written, message)``."""
    root = repo_top(repo)
    managers = [m for m in HOOK_MANAGERS if (root / m).exists()]
    hooks_path = git(root, "config", "--get", "core.hooksPath").stdout.strip()
    if managers or hooks_path:
        why = ", ".join(managers) or f"core.hooksPath={hooks_path}"
        return (
            False,
            f"{root} uses a hook manager ({why}); add this line to it: {RUN_LINE}",
        )
    hook = hook_path(root)
    if hook.exists():
        if installed(root):
            return False, f"{hook} already runs the pre-commit guard"
        return False, f"{hook} exists; add this line to it: {RUN_LINE}"
    hook.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(hook, hook_text())
    hook.chmod(0o755)
    return True, f"wrote {hook}"
