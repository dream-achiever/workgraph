# SPDX-License-Identifier: Apache-2.0
"""Stage a model-proposed patch, tested in a sandbox (plan v4 E14, ADR-0069).

A local model (or any agent) may write a small fix. It reaches a repo only the
way other human-only changes do (ADR-0060): stage, test in a sandbox, a human
applies.

``agents pending stage patch --repo PATH --diff FILE --tests "ARGV"
[--only-file PATH] --why TEXT``:

1. The diff must modify exactly one existing file (``--only-file`` names it;
   without it the one file the diff touches is the allowed one). Adding,
   deleting, renaming, mode changes, binary patches, absolute paths and ``..``
   are refused.
2. The repo is copied to a throw-away folder; the diff is applied there with
   ``git apply``.
3. The tests run in the copy under ``sandbox-exec``: no network, writes only
   inside the throw-away folder, an allow-listed environment (never the
   caller's tokens). Without ``sandbox-exec`` the patch is staged as
   ``untested``. A failing test stages nothing.
4. ``pending show`` prints the diff and the test result. ``pending apply`` (the
   guard keeps it human-only) runs ``git apply --check`` and ``git apply`` in
   the repo. Nothing is committed or pushed.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.pending_store import SANDBOX_EXEC, _profile
from workgraph.state import write_text_atomic

Record = dict[str, Any]
KIND = "patch"
PATCH_TEST_TIMEOUT = 600
MAX_DIFF_BYTES = 200_000
_REFUSED_HEADERS = (
    ("new file mode", "adds a file"),
    ("deleted file mode", "deletes a file"),
    ("rename from", "renames a file"),
    ("rename to", "renames a file"),
    ("copy from", "copies a file"),
    ("old mode", "changes a file mode"),
    ("new mode", "changes a file mode"),
    ("similarity index", "renames or copies a file"),
    ("GIT binary patch", "is a binary patch"),
    ("Binary files", "is a binary patch"),
)


def _git(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=False,
        timeout=120,
    )  # fmt: skip


def _strip(path: str) -> str:
    path = path.strip().split("\t")[0]
    if path.startswith('"') and path.endswith('"'):
        path = path[1:-1]
    return path[2:] if path[:2] in ("a/", "b/") else path


def touched_files(diff: str) -> list[str]:
    """Files a unified diff changes; raises ``ValueError`` for refused shapes."""
    files: list[str] = []
    for line in diff.splitlines():
        for prefix, why in _REFUSED_HEADERS:
            if line.startswith(prefix):
                raise ValueError(f"the diff {why}; only edits to one file are allowed")
        if line.startswith("--- ") or line.startswith("+++ "):
            name = line[4:].strip()
            if name.split("\t")[0] == "/dev/null":
                raise ValueError("the diff adds or deletes a file")
            name = _strip(name)
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"the diff names a path outside the repo: {name}")
            if name not in files:
                files.append(name)
    if not files:
        raise ValueError("no file changes found in the diff (unified diff expected)")
    return files


def check_diff(diff: str, only_file: str | None) -> str:
    """The one file the diff may change; raises when it changes anything else."""
    if len(diff.encode()) > MAX_DIFF_BYTES:
        raise ValueError(f"the diff is over {MAX_DIFF_BYTES} bytes")
    files = touched_files(diff)
    allowed = _strip(only_file) if only_file else None
    if allowed is None:
        if len(files) != 1:
            raise ValueError(
                f"the diff touches {len(files)} files ({', '.join(files)}); "
                "a staged patch changes one file (name it with --only-file)"
            )
        return files[0]
    others = [f for f in files if f != allowed]
    if others:
        raise ValueError(
            f"the diff touches files other than {allowed}: {', '.join(others)}"
        )
    return allowed


# ---- sandboxed test run ------------------------------------------------------------
def _copy_repo(repo: Path, dest: Path) -> None:
    shutil.copytree(repo, dest, symlinks=True)


def _sandbox_env(root: Path) -> dict[str, str]:
    import os

    return {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
        "HOME": str(root),
        "TMPDIR": str(root),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }


def run_sandboxed(
    argv: list[str], cwd: Path, root: Path, timeout: int
) -> tuple[int, str]:

    try:
        proc = subprocess.run(
            [SANDBOX_EXEC, "-p", _profile(root), *argv],
            capture_output=True,
            text=True,
            env=_sandbox_env(root),
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    except OSError as exc:
        return 127, str(exc)
    return proc.returncode, (proc.stdout + proc.stderr)[-2000:]


def test_in_copy(
    repo: Path, diff: str, argv: list[str], *, timeout: int = PATCH_TEST_TIMEOUT
) -> tuple[str, str]:
    """``(status, detail)``: ``passed``, ``failed`` or ``untested``."""
    from workgraph.agents import pending_store

    root = Path(tempfile.mkdtemp(prefix="wg-patch-"))
    try:
        copy = root / "repo"
        _copy_repo(repo, copy)
        diff_file = root / "change.diff"
        diff_file.write_text(diff, encoding="utf-8")
        done = _git(["apply", "--whitespace=nowarn", str(diff_file)], copy)
        if done.returncode != 0:
            raise ValueError(f"the diff does not apply: {done.stderr.strip()[:300]}")
        if not pending_store.tests_supported():
            return "untested", "sandbox-exec not found; tests not run"
        code, out = run_sandboxed(argv, copy, root, timeout)
        return ("passed" if code == 0 else "failed"), f"exit {code}: {out.strip()}"
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---- stage -------------------------------------------------------------------------
def _blob(repo: Path, rel: str) -> str:
    path = repo / rel
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def stage_patch(
    paths: HubPaths,
    *,
    repo: Path,
    diff: str,
    tests: str,
    why: str,
    only_file: str | None = None,
    name: str | None = None,
    agent: str | None = None,
    timeout: int = PATCH_TEST_TIMEOUT,
) -> Record:
    from workgraph.agents import todo
    from workgraph.agents.pending_store import _NAME_RE, APPLY_COMMAND, _path
    from workgraph.agents.secrets import looks_secret
    from workgraph.agents.worklog import agent_name

    if not why.strip():
        raise ValueError("say --why the change is needed")
    repo = repo.expanduser().resolve()
    if _git(["rev-parse", "--show-toplevel"], repo).returncode != 0:
        raise ValueError(f"not a git repository: {repo}")
    argv = shlex.split(tests)
    if not argv:
        raise ValueError("give --tests, the test command to run in the sandbox")
    if looks_secret(diff):
        raise ValueError("the diff looks like it contains a secret")
    rel = check_diff(diff, only_file)
    if not (repo / rel).is_file():
        raise ValueError(f"{rel} is not a file in {repo}")
    status, detail = test_in_copy(repo, diff, argv, timeout=timeout)
    if status == "failed":
        raise ValueError(
            f"nothing staged: the tests failed in the sandbox ({detail[-600:]})"
        )
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", name or f"{repo.name}-{Path(rel).stem}")
    pid = f"{KIND}-{slug.strip('-.')}"[:80]
    if not _NAME_RE.fullmatch(pid):
        raise ValueError(f"bad patch name {pid!r}")
    record: Record = {
        "id": pid,
        "kind": KIND,
        "name": slug,
        "op": "patch",
        "repo": str(repo),
        "file": rel,
        "file_sha256": _blob(repo, rel),
        "diff": diff,
        "tests": argv,
        "test_status": status,
        "test_detail": detail[-2000:],
        "why": why.strip(),
        "staged_by": agent or agent_name(),
        "staged_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    iid, _ = todo.add_item(
        paths,
        f"Review staged patch to {rel} ({status})",
        f"{APPLY_COMMAND} {pid}",
        record["why"][:400],
    )
    record["todo"] = iid
    path = _path(paths, pid)
    path.parent.mkdir(parents=True, exist_ok=True)
    import json

    write_text_atomic(path, json.dumps(record, indent=2) + "\n", mode=0o600)
    return record


# ---- show and apply ----------------------------------------------------------------
def describe(record: Record) -> list[str]:
    lines = [
        f"{record['id']}: patch {record['repo']} :: {record['file']} — {record['why']}",
        f"  tests ({record['test_status']}): {shlex.join(record['tests'])}",
        f"  {record.get('test_detail', '')[-400:]}",
    ]
    return lines + str(record["diff"]).splitlines()


def apply_patch(record: Record, *, dry_run: bool = False) -> str:
    """``git apply`` in the repo after a check; never commits or pushes."""
    repo = Path(record["repo"])
    rel = record["file"]
    check_diff(record["diff"], rel)  # the stored diff is checked again
    if record.get("file_sha256") and _blob(repo, rel) != record["file_sha256"]:
        raise ValueError(
            f"{rel} changed since the patch was staged; stage it again on the new file"
        )
    with tempfile.NamedTemporaryFile("w", suffix=".diff", delete=False) as handle:
        handle.write(record["diff"])
        diff_file = Path(handle.name)
    try:
        done = _git(["apply", "--check", str(diff_file)], repo)
        if done.returncode != 0:
            raise ValueError(f"git apply --check failed: {done.stderr.strip()[:300]}")
        if dry_run:
            return f"would apply to {repo}/{rel}"
        done = _git(["apply", str(diff_file)], repo)
        if done.returncode != 0:
            raise ValueError(f"git apply failed: {done.stderr.strip()[:300]}")
    finally:
        diff_file.unlink(missing_ok=True)
    return (
        f"applied to {repo}/{rel}; not committed (undo: git -C {repo} apply -R "
        "with the diff kept in pending/proposals/applied/)"
    )
