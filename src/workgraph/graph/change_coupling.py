# SPDX-License-Identifier: Apache-2.0
"""Cross-repo change coupling from git histories (Decision 025)."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from workgraph.graph.models import EDGE_TYPE_CHANGE_COUPLING
from workgraph.log import get_logger

logger = get_logger(__name__)

DEFAULT_LOOKBACK = timedelta(days=180)
DEFAULT_PROXIMITY = timedelta(hours=24)
MIN_COVERED = 3
MAX_EVIDENCE_PAIRS = 10
GIT_LOG_TIMEOUT_SECONDS = 120.0

_WINDOW_RE = re.compile(r"^(\d+)\s*d$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class GitCommit:
    """One commit from ``git log``."""

    sha: str
    committer_unix: int
    committer_iso: str


@dataclass(frozen=True, slots=True)
class CouplingPairEvidence:
    """One temporally linked commit pair."""

    src_sha: str
    dst_sha: str
    src_iso: str
    dst_iso: str
    delta_seconds: int


def parse_window(value: str | timedelta | None) -> timedelta:
    """Parse ``180d`` / ``90d`` or pass through a ``timedelta``; default 180d."""
    if value is None:
        return DEFAULT_LOOKBACK
    if isinstance(value, timedelta):
        if value.total_seconds() <= 0:
            raise ValueError("window must be positive")
        return value
    m = _WINDOW_RE.fullmatch(value.strip())
    if not m:
        raise ValueError(f"invalid window {value!r}; expected e.g. '180d'")
    days = int(m.group(1))
    if days <= 0:
        raise ValueError("window must be positive")
    return timedelta(days=days)


def list_commits_since(
    repo_path: Path,
    *,
    lookback: timedelta,
    timeout_seconds: float = GIT_LOG_TIMEOUT_SECONDS,
    git_binary: str | None = None,
) -> list[GitCommit]:
    """Return commits in ``lookback`` via ``git log`` (newest first from git)."""
    root = repo_path.expanduser().resolve()
    if not root.is_dir():
        raise RuntimeError(f"not a directory: {root}")
    git = git_binary or shutil.which("git")
    if git is None:
        raise RuntimeError("git not found on PATH")
    since = _since_string(lookback)
    argv = [
        git,
        "-C",
        str(root),
        "log",
        f"--since={since}",
        "--format=%H%x00%ct%x00%cI",
    ]
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git log timed out after {timeout_seconds:.0f}s in {root}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"failed to execute git: {exc}") from exc
    if completed.returncode != 0:
        err = (completed.stderr or "").strip() or f"exit {completed.returncode}"
        lower = err.lower()
        # Stub / empty repos (test fixtures, brand-new clones): no commits.
        if any(
            needle in lower
            for needle in (
                "bad object",
                "unknown revision",
                "does not have any commits",
                "your current branch",
                "ambiguous argument",
            )
        ):
            return []
        raise RuntimeError(f"git log failed in {root}: {err}")
    out: list[GitCommit] = []
    for line in (completed.stdout or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("\0")
        if len(parts) < 3:
            continue
        sha, cts, iso = parts[0], parts[1], parts[2]
        try:
            unix = int(cts)
        except ValueError:
            continue
        out.append(GitCommit(sha=sha, committer_unix=unix, committer_iso=iso))
    return out


def compute_coupling(
    commits_a: list[GitCommit],
    commits_b: list[GitCommit],
    *,
    proximity: timedelta = DEFAULT_PROXIMITY,
) -> tuple[float, int, int, float, float, list[CouplingPairEvidence]]:
    """Return (confidence, covered_a, covered_b, rate_a, rate_b, evidence pairs).

    Formula: Decision 025 (harmonic mean of coverage rates).
    """
    tau = int(proximity.total_seconds())
    if tau <= 0:
        raise ValueError("proximity must be positive")
    a = sorted(commits_a, key=lambda c: c.committer_unix)
    b = sorted(commits_b, key=lambda c: c.committer_unix)
    if not a or not b:
        return 0.0, 0, 0, 0.0, 0.0, []

    covered_a, covered_b, closest = _cover_and_pairs(a, b, tau)
    rate_a = covered_a / len(a)
    rate_b = covered_b / len(b)
    if rate_a <= 0.0 or rate_b <= 0.0:
        confidence = 0.0
    else:
        confidence = 2.0 * rate_a * rate_b / (rate_a + rate_b)
    closest.sort(key=lambda p: p.delta_seconds)
    return (
        confidence,
        covered_a,
        covered_b,
        rate_a,
        rate_b,
        closest[:MAX_EVIDENCE_PAIRS],
    )


def change_coupling_edges(
    member_paths: dict[str, Path],
    member_keys: dict[str, str],
    *,
    lookback: timedelta = DEFAULT_LOOKBACK,
    proximity: timedelta = DEFAULT_PROXIMITY,
    min_covered: int = MIN_COVERED,
) -> tuple[list[tuple[str, str, str, str, str, float, dict[str, object]]], list[str]]:
    """Compute ``change_coupling`` edge tuples for all repo pairs.

    Isolates per-repo git failures: a bad history yields an error and empty
    commits for that repo without aborting the group.
    """
    errors: list[str] = []
    commits_by: dict[str, list[GitCommit]] = {}
    for name, path in sorted(member_paths.items()):
        try:
            commits_by[name] = list_commits_since(path, lookback=lookback)
        except Exception as exc:
            errors.append(
                f"{name}: git history failed: {type(exc).__name__}: {exc}"
            )
            logger.exception("git history failed repo=%s", name)
            commits_by[name] = []

    names = sorted(member_paths)
    lookback_days = max(1, int(lookback.total_seconds() // 86400))
    tau_s = int(proximity.total_seconds())
    rows: list[tuple[str, str, str, str, str, float, dict[str, object]]] = []

    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if a not in member_keys or b not in member_keys:
                continue
            conf, cov_a, cov_b, rate_a, rate_b, pairs = compute_coupling(
                commits_by[a],
                commits_by[b],
                proximity=proximity,
            )
            if cov_a < min_covered or cov_b < min_covered:
                continue
            n_a, n_b = len(commits_by[a]), len(commits_by[b])
            src_ref = (
                f"git:{lookback_days}d;covered={cov_a}/{n_a};rate={rate_a:.3f}"
            )
            dst_ref = (
                f"git:{lookback_days}d;covered={cov_b}/{n_b};rate={rate_b:.3f}"
            )
            evidence: dict[str, object] = {
                "src_repo": a,
                "dst_repo": b,
                "lookback_days": lookback_days,
                "proximity_seconds": tau_s,
                "src_commits": n_a,
                "dst_commits": n_b,
                "src_covered": cov_a,
                "dst_covered": cov_b,
                "src_rate": round(rate_a, 6),
                "dst_rate": round(rate_b, 6),
                "confidence": round(conf, 6),
                "formula": "harmonic_mean(coverage_rates); Decision 025",
                "pairs": [
                    {
                        "src_sha": p.src_sha,
                        "dst_sha": p.dst_sha,
                        "src_iso": p.src_iso,
                        "dst_iso": p.dst_iso,
                        "delta_seconds": p.delta_seconds,
                    }
                    for p in pairs
                ],
            }
            rows.append(
                (
                    EDGE_TYPE_CHANGE_COUPLING,
                    member_keys[a],
                    src_ref,
                    member_keys[b],
                    dst_ref,
                    float(conf),
                    evidence,
                )
            )
    return rows, errors


def _since_string(lookback: timedelta) -> str:
    days = max(1, int(lookback.total_seconds() // 86400))
    return f"{days} days ago"


def _cover_and_pairs(
    a: list[GitCommit],
    b: list[GitCommit],
    tau: int,
) -> tuple[int, int, list[CouplingPairEvidence]]:
    """Two-pointer cover counts + closest pairs (a/b sorted by time)."""
    covered_a_flags = [False] * len(a)
    covered_b_flags = [False] * len(b)
    best_for_a: list[CouplingPairEvidence | None] = [None] * len(a)

    j0 = 0
    for i, ca in enumerate(a):
        while j0 < len(b) and b[j0].committer_unix < ca.committer_unix - tau:
            j0 += 1
        j = j0
        while j < len(b) and b[j].committer_unix <= ca.committer_unix + tau:
            cb = b[j]
            covered_a_flags[i] = True
            covered_b_flags[j] = True
            delta = abs(ca.committer_unix - cb.committer_unix)
            ev = CouplingPairEvidence(
                src_sha=ca.sha,
                dst_sha=cb.sha,
                src_iso=ca.committer_iso,
                dst_iso=cb.committer_iso,
                delta_seconds=delta,
            )
            prev = best_for_a[i]
            if prev is None or delta < prev.delta_seconds:
                best_for_a[i] = ev
            j += 1

    covered_a = sum(1 for f in covered_a_flags if f)
    covered_b = sum(1 for f in covered_b_flags if f)
    pairs = [p for p in best_for_a if p is not None]
    return covered_a, covered_b, pairs
