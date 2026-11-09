# SPDX-License-Identifier: Apache-2.0
"""Checkout roles and pinned refs (ADR-0052).

Multi-repo teams need to ask "what code runs there?" without repeating "use
the release checkout, never the developer clone" in every agent brief.

- Every checkout has a role: ``developer`` (default), ``release`` or
  ``deployed``.
- ``workgraph worktree pin REPO NAME --ref TAG|BRANCH`` creates (or moves) a
  detached worktree of ``REPO`` at that ref, records the pin and the evidence
  the developer cites for it, and leaves indexing to the daemon, which
  discovers new worktrees. It never contacts CI or a deploy system; git only
  fetches when ``--fetch`` is given.
- ``workgraph worktree list`` shows role, ref, pinned SHA, drift (HEAD moved
  away from the pin) and index state; the ``workgraph_checkouts`` MCP tool
  gives agents the same answer.
"""

from __future__ import annotations

import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.db import Database, utcnow_iso
from workgraph.plugins.codegraph import index_state

ROLES = ("developer", "release", "deployed")
GIT_TIMEOUT = 120

GitRunner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _git(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *argv], capture_output=True, text=True, timeout=GIT_TIMEOUT, check=False
    )


@dataclass(frozen=True, slots=True)
class Checkout:
    path: Path
    repo_path: Path
    name: str
    role: str
    ref: str | None
    pinned_sha: str | None
    evidence: str | None
    updated_at: str


class CheckoutStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def upsert(
        self,
        path: Path,
        *,
        repo_path: Path,
        name: str,
        role: str,
        ref: str | None = None,
        pinned_sha: str | None = None,
        evidence: str | None = None,
    ) -> Checkout:
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        self._db.execute(
            """
            INSERT INTO checkouts
                (path, repo_path, name, role, ref, pinned_sha, evidence, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                repo_path = excluded.repo_path, name = excluded.name,
                role = excluded.role, ref = excluded.ref,
                pinned_sha = excluded.pinned_sha, evidence = excluded.evidence,
                updated_at = excluded.updated_at
            """,
            (
                str(path),
                str(repo_path),
                name,
                role,
                ref,
                pinned_sha,
                evidence,
                utcnow_iso(),
            ),
        )
        found = self.get(path)
        assert found is not None
        return found

    def get(self, path: Path) -> Checkout | None:
        rows = self._db.fetchall("SELECT * FROM checkouts WHERE path = ?", (str(path),))
        return _row(rows[0]) if rows else None

    def list(
        self, *, repo: str | None = None, role: str | None = None
    ) -> list[Checkout]:
        rows = [
            _row(r) for r in self._db.fetchall("SELECT * FROM checkouts ORDER BY path")
        ]
        if role:
            rows = [c for c in rows if c.role == role]
        if repo:
            rows = [
                c
                for c in rows
                if repo
                in {str(c.repo_path), c.repo_path.name, str(c.path), c.path.name}
            ]
        return rows

    def remove(self, path: Path) -> bool:
        cur = self._db.execute("DELETE FROM checkouts WHERE path = ?", (str(path),))
        return bool(cur.rowcount)


def _row(row: Any) -> Checkout:
    return Checkout(
        path=Path(row["path"]),
        repo_path=Path(row["repo_path"]),
        name=row["name"],
        role=row["role"],
        ref=row["ref"],
        pinned_sha=row["pinned_sha"],
        evidence=row["evidence"],
        updated_at=row["updated_at"],
    )


# ---- git -----------------------------------------------------------------------
def _common_dir(path: Path, git: GitRunner) -> Path | None:
    done = git(
        ["-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    )
    return Path(done.stdout.strip()).resolve() if done.returncode == 0 else None


def head_sha(path: Path, git: GitRunner = _git) -> str | None:
    done = git(["-C", str(path), "rev-parse", "HEAD"])
    return done.stdout.strip() or None if done.returncode == 0 else None


def resolve_ref(repo: Path, ref: str, *, fetch: bool, git: GitRunner = _git) -> str:
    def lookup() -> str | None:
        done = git(
            ["-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]
        )
        return done.stdout.strip() if done.returncode == 0 else None

    sha = lookup()
    if sha is None and fetch:
        done = git(["-C", str(repo), "fetch", "--tags", "--quiet", "origin"])
        if done.returncode != 0:
            raise ValueError(f"git fetch failed: {done.stderr.strip()[:200]}")
        sha = lookup()
    if sha is None:
        hint = "" if fetch else " (pass --fetch to fetch from origin first)"
        raise ValueError(f"{ref!r} is not a commit, branch or tag in {repo}{hint}")
    return sha


def pin_worktree(
    store: CheckoutStore,
    repo: Path,
    name: str,
    ref: str,
    *,
    path: Path | None = None,
    role: str = "deployed",
    evidence: str | None = None,
    fetch: bool = False,
    git: GitRunner = _git,
) -> tuple[Checkout, str]:
    """Create or move a detached worktree at ``ref``; return it and what happened."""
    repo = repo.expanduser().resolve()
    common = _common_dir(repo, git)
    if common is None:
        raise ValueError(f"not a git repository: {repo}")
    target = (path or repo.parent / f"{repo.name}-{name}").expanduser().resolve()
    sha = resolve_ref(repo, ref, fetch=fetch, git=git)
    if target.exists():
        if _common_dir(target, git) != common:
            raise ValueError(f"{target} exists and is not a worktree of {repo}")
        dirty = git(
            ["-C", str(target), "status", "--porcelain", "--untracked-files=no"]
        )
        if dirty.stdout.strip():
            raise ValueError(f"{target} has uncommitted changes; not moving it")
        done = git(["-C", str(target), "checkout", "--quiet", "--detach", sha])
        action = "moved"
    else:
        done = git(["-C", str(repo), "worktree", "add", "--detach", str(target), sha])
        action = "created"
    if done.returncode != 0:
        raise ValueError(f"git failed: {done.stderr.strip()[:300]}")
    checkout = store.upsert(
        target,
        repo_path=repo,
        name=name,
        role=role,
        ref=ref,
        pinned_sha=sha,
        evidence=evidence,
    )
    return checkout, action


def describe(checkout: Checkout, git: GitRunner = _git) -> dict[str, Any]:
    """A checkout plus live facts: present, HEAD, drift from the pin, index."""
    present = checkout.path.is_dir()
    head = head_sha(checkout.path, git) if present else None
    drift = None
    if checkout.pinned_sha and head:
        drift = head != checkout.pinned_sha
    return {
        "path": str(checkout.path),
        "repo": str(checkout.repo_path),
        "name": checkout.name,
        "role": checkout.role,
        "ref": checkout.ref,
        "pinned_sha": checkout.pinned_sha,
        "head_sha": head,
        "drifted": drift,
        "present": present,
        "codegraph": index_state(checkout.path) if present else "missing",
        "evidence": checkout.evidence,
        "updated_at": checkout.updated_at,
    }


# ---- roles on query hits (B5.1) -------------------------------------------------
DEFAULT_ROLE = "developer"


def check_role(role: str | None) -> str | None:
    """``None``/empty means "no filter"; anything else must be a known role."""
    if role is None or not role.strip():
        return None
    cleaned = role.strip().lower()
    if cleaned not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}; got {role!r}")
    return cleaned


def roles_by_path(database: Database) -> dict[str, str]:
    """Resolved checkout path -> role for every checkout with a recorded role.

    Never raises on a database without the ``checkouts`` table (an older
    schema or a test fixture): every checkout is then a developer checkout.
    """
    try:
        rows = database.fetchall("SELECT path, role FROM checkouts")
    except sqlite3.OperationalError:  # no checkouts table: no roles recorded
        return {}
    out: dict[str, str] = {}
    for row in rows:
        out[_norm(Path(row["path"]))] = str(row["role"])
    return out


def role_for(path: Path, roles: dict[str, str]) -> str:
    """The role of the checkout at ``path``; ``developer`` when unregistered."""
    return roles.get(_norm(path), DEFAULT_ROLE)


def roles_for_members(
    member_paths: Sequence[Path], roles: dict[str, str]
) -> dict[str, str]:
    """Member *name* -> role, the key query results use for each hit."""
    return {p.name: role_for(p, roles) for p in member_paths}


def _norm(path: Path) -> str:
    try:
        return str(path.expanduser().resolve())
    except OSError:
        return str(path)


# ---- pin many from a file (B5.3) -----------------------------------------------
@dataclass(frozen=True, slots=True)
class PinLineResult:
    line_no: int
    repo: str
    ref: str
    ok: bool
    message: str
    checkout: Checkout | None = None


def parse_pin_lines(text: str) -> list[tuple[int, str, str, str | None]]:
    """``repo ref evidence...`` lines -> ``(line_no, repo, ref, evidence)``.

    Blank lines and ``#`` comments are skipped. A line with fewer than two
    fields is returned with an empty ref so the caller reports it per line.
    """
    out: list[tuple[int, str, str, str | None]] = []
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        repo = parts[0]
        ref = parts[1] if len(parts) > 1 else ""
        evidence = parts[2].strip() if len(parts) > 2 else None
        out.append((no, repo, ref, evidence or None))
    return out


def pin_from_lines(
    store: CheckoutStore,
    text: str,
    *,
    name: str | None = None,
    role: str = "deployed",
    fetch: bool = False,
    base_dir: Path | None = None,
    resolve_repo: Callable[[str], Path | None] | None = None,
    git: GitRunner = _git,
) -> list[PinLineResult]:
    """Pin each ``repo ref evidence`` line; never stops at the first failure.

    ``name`` defaults to the role, so the same list re-pinned later moves the
    existing ``<repo>-deployed`` worktree instead of creating a new one.
    ``repo`` is a path (``~`` and paths relative to ``base_dir`` work) or,
    through ``resolve_repo``, a name workgraph already knows. Only local git
    runs; with ``fetch`` git may fetch from ``origin``. No CI or deploy
    system is ever contacted.
    """
    results: list[PinLineResult] = []
    worktree_name = name or role
    for no, repo_text, ref, evidence in parse_pin_lines(text):
        if not ref:
            results.append(
                PinLineResult(no, repo_text, ref, False, "expected: repo ref evidence")
            )
            continue
        repo = _resolve_repo_arg(repo_text, base_dir, resolve_repo)
        if repo is None:
            results.append(PinLineResult(no, repo_text, ref, False, "repo not found"))
            continue
        try:
            checkout, action = pin_worktree(
                store,
                repo,
                worktree_name,
                ref,
                role=role,
                evidence=evidence,
                fetch=fetch,
                git=git,
            )
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            results.append(PinLineResult(no, repo_text, ref, False, str(exc)))
            continue
        results.append(
            PinLineResult(
                no,
                repo_text,
                ref,
                True,
                f"{action} {checkout.path} at {(checkout.pinned_sha or '')[:12]}",
                checkout,
            )
        )
    return results


def _resolve_repo_arg(
    text: str,
    base_dir: Path | None,
    resolve_repo: Callable[[str], Path | None] | None,
) -> Path | None:
    candidate = Path(text).expanduser()
    if not candidate.is_absolute() and base_dir is not None:
        candidate = base_dir / candidate
    if candidate.is_dir():
        return candidate
    if resolve_repo is not None:
        return resolve_repo(text)
    return None
