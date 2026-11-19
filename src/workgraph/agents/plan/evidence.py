# SPDX-License-Identifier: Apache-2.0
"""Evidence checks for plan items (ADR-0073).

Each check returns ``(outcome, detail)``; the outcome is ``pass``, ``fail``,
``unverifiable`` (a ``~`` path or a commit this machine does not have) or
``skipped`` (a ``test`` command without ``--tests``).
"""

from __future__ import annotations

import glob
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

KINDS = ("path", "grep", "no_grep", "glob_min", "git_ancestor", "test")
TEST_TIMEOUT_S = 600


def _target(root: Path, rel: str) -> Path:
    return Path(rel).expanduser() if rel.startswith("~") else root / rel


def run_check(
    check: Any, root: Path, *, tests: bool = False, timeout: int = TEST_TIMEOUT_S
) -> tuple[str, str]:
    if not isinstance(check, dict) or len(check) != 1:
        return "fail", f"malformed check {check!r} (one key of {', '.join(KINDS)})"
    kind, arg = next(iter(check.items()))
    if kind in ("path", "grep", "no_grep"):
        rel = (
            arg
            if kind == "path"
            else (arg or {}).get("path")
            if isinstance(arg, dict)
            else None
        )
        if not isinstance(rel, str) or not rel:
            return "fail", f"{kind}: missing path"
        target = _target(root, rel)
        if not target.exists():
            if rel.startswith("~"):
                return "unverifiable", f"{rel} not on this machine"
            return (
                ("pass", f"{rel} absent")
                if kind == "no_grep"
                else ("fail", f"{rel} missing")
            )
        if kind == "path":
            return "pass", f"{rel} exists"
        pattern = arg.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            return "fail", f"{kind}: missing pattern"
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
            found = re.search(pattern, text, re.MULTILINE) is not None
        except (OSError, re.error) as exc:
            return "fail", f"{kind} {rel}: {exc}"
        ok = found if kind == "grep" else not found
        return ("pass" if ok else "fail"), f"{kind} /{pattern}/ in {rel}"
    if kind == "glob_min":
        if not isinstance(arg, dict) or not isinstance(arg.get("pattern"), str):
            return "fail", "glob_min: needs {pattern, min}"
        need = int(arg.get("min", 1))
        hits = len(glob.glob(str(root / arg["pattern"]), recursive=True))
        return ("pass" if hits >= need else "fail"), (
            f"{hits} files match {arg['pattern']} (need {need})"
        )
    if kind == "git_ancestor":
        proc = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", str(arg), "HEAD"],
            capture_output=True,
            check=False,
        )
        if proc.returncode not in (0, 1):
            return "unverifiable", f"commit {arg} unknown here"
        return ("pass" if proc.returncode == 0 else "fail"), f"commit {arg} in HEAD"
    if kind == "test":
        if not tests:
            return "skipped", f"test `{arg}` (run with --tests)"
        try:
            argv = shlex.split(str(arg))
            proc = subprocess.run(
                argv, cwd=root, capture_output=True, timeout=timeout, check=False
            )
        except (ValueError, OSError) as exc:
            return "fail", f"test `{arg}`: {exc}"
        except subprocess.TimeoutExpired:
            return "fail", f"test `{arg}` timed out after {timeout}s"
        return ("pass" if proc.returncode == 0 else "fail"), (
            f"test `{arg}` exit {proc.returncode}"
        )
    return "fail", f"unknown check type {kind!r}"
