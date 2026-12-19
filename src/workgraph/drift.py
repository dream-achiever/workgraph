# SPDX-License-Identifier: Apache-2.0
"""Pinned-ref drift: newer tags, user proofs, rollback and recovery (ADR-0069).

``workgraph worktree pin --check-newer`` answers "is the code a pin names still
what runs there?" without ever claiming a deployment itself:

- **Series.** A tag belongs to a series: semver (``1.2.3``), prefixed semver
  (``release-svc-22.0.10``, ``v1.4``) or a date series
  (``prefix-YYYY.MM.DD[-N]``). "Newer" only ever means newer *within the pin's
  series*, so ``app-2.0`` never counts as newer than ``release-app-1.9``.
- **Candidates.** ``git fetch --tags`` (the user's own git; the only network
  call besides ``ls-remote`` below) and then every tag newer than the pin in
  its series is listed with the pin's evidence line. A candidate is never
  called deployed.
- **Proof.** ``--proof-command ARGV`` is the user's command (it may ask CI or a
  deploy system; workgraph does not). It prints JSON ``{tag, commit, proven,
  evidence}`` (one object or a list). With ``{tag}`` in ARGV it runs once per
  candidate; otherwise once per pin. workgraph cross-checks ``commit`` with
  ``git ls-remote`` and records the evidence. Without a proof a candidate stays
  a candidate.
- **Rollback.** A proven tag older than the pin is reported as a rollback.
- **Recovery.** ``--incident TAG`` lists the tags newer than the incident tag
  in its series, for the user to prove.
- **Apply.** ``--apply`` moves only the pin, and only its detached, clean
  checkout, to the newest proven tag. A dirty tree or a checked-out branch is
  reported and skipped.
- **Review.** New drift since the last run becomes one line per pin in the
  hub review (``pending/pinned-ref-drift.json``).
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.checkouts import Checkout, CheckoutStore, GitRunner, _git, pin_worktree
from workgraph.state import write_text_atomic

PROOF_TIMEOUT = 120
STATE_NAME = "pinned-ref-drift.json"

ProofRunner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run_proof(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=PROOF_TIMEOUT, check=False
    )


# ---- tag series ------------------------------------------------------------------
_DATE = re.compile(
    r"^(?P<prefix>.*?)(?P<y>\d{4})[.\-_](?P<m>\d{2})[.\-_](?P<d>\d{2})"
    r"(?:[-.](?P<n>\d+))?$"
)
_SEMVER = re.compile(
    r"^(?P<prefix>.*?)(?P<nums>\d+(?:\.\d+){1,3})(?:-(?P<pre>[0-9A-Za-z.\-]+))?$"
)


@dataclass(frozen=True, slots=True)
class Series:
    kind: str  # "date" or "semver"
    prefix: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.prefix or '-'}"


@dataclass(frozen=True, slots=True)
class TagVersion:
    tag: str
    series: Series
    key: tuple[Any, ...]


def parse_tag(tag: str) -> TagVersion | None:
    """The series and sort key of ``tag``; ``None`` when it is in no series."""
    m = _DATE.match(tag)
    if (
        m
        and 1990 <= int(m["y"]) <= 2200
        and 1 <= int(m["m"]) <= 12
        and 1 <= int(m["d"]) <= 31
    ):
        key: tuple[Any, ...] = (
            int(m["y"]),
            int(m["m"]),
            int(m["d"]),
            int(m["n"] or 0),
        )
        return TagVersion(tag, Series("date", m["prefix"]), key)
    m = _SEMVER.match(tag)
    if m is None:
        return None
    nums = [int(x) for x in m["nums"].split(".")]
    nums += [0] * (4 - len(nums))
    pre = m["pre"]
    # A pre-release sorts below its release: 1.2.3-rc.1 < 1.2.3.
    key = (*nums, 0 if pre else 1, _pre_key(pre or ""))
    return TagVersion(tag, Series("semver", m["prefix"]), key)


def _pre_key(pre: str) -> tuple[tuple[int, int, str], ...]:
    return tuple(
        (0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.\-]", pre)
    )


def newer_in_series(ref: str, tags: Sequence[str]) -> list[str]:
    """Tags newer than ``ref`` in the same series, oldest first."""
    base = parse_tag(ref)
    if base is None:
        return []
    found = [
        v
        for v in (parse_tag(t) for t in tags)
        if v is not None and v.series == base.series and v.key > base.key
    ]
    return [v.tag for v in sorted(found, key=lambda v: v.key)]


def compare(a: str, b: str) -> int | None:
    """-1/0/1 when both tags share a series, else ``None``."""
    va, vb = parse_tag(a), parse_tag(b)
    if va is None or vb is None or va.series != vb.series:
        return None
    return (va.key > vb.key) - (va.key < vb.key)


# ---- git -------------------------------------------------------------------------
def local_tags(repo: Path, git: GitRunner = _git) -> dict[str, str]:
    """Tag -> commit SHA (annotated tags peeled)."""
    done = git(
        [
            "-C",
            str(repo),
            "for-each-ref",
            "refs/tags",
            "--format=%(refname:short)%09%(objectname)%09%(*objectname)",
        ]
    )
    out: dict[str, str] = {}
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0]:
            out[parts[0]] = parts[2] if len(parts) > 2 and parts[2] else parts[1]
    return out


def remote_tag_sha(repo: Path, tag: str, git: GitRunner = _git) -> str | None:
    done = git(
        [
            "-C",
            str(repo),
            "ls-remote",
            "--tags",
            "origin",
            f"refs/tags/{tag}",
            f"refs/tags/{tag}^{{}}",
        ]
    )
    if done.returncode != 0:
        return None
    plain = peeled = None
    for line in done.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name.endswith("^{}"):
            peeled = sha
        elif name:
            plain = sha
    return peeled or plain


def _on_branch(path: Path, git: GitRunner) -> str | None:
    done = git(["-C", str(path), "symbolic-ref", "-q", "--short", "HEAD"])
    return done.stdout.strip() or None if done.returncode == 0 else None


def _dirty(path: Path, git: GitRunner) -> bool:
    done = git(["-C", str(path), "status", "--porcelain", "--untracked-files=no"])
    return bool(done.stdout.strip())


# ---- proofs ----------------------------------------------------------------------
def _fill(argv: Sequence[str], values: dict[str, str]) -> list[str]:
    out = []
    for arg in argv:
        for key, value in values.items():
            arg = arg.replace("{" + key + "}", value)
        out.append(arg)
    return out


def _parse_proofs(text: str) -> list[dict[str, Any]]:
    data = json.loads(text or "null")
    rows = data if isinstance(data, list) else [data]
    return [r for r in rows if isinstance(r, dict) and r.get("tag")]


def run_proofs(
    checkout: Checkout,
    candidates: Sequence[str],
    proof_argv: Sequence[str],
    *,
    runner: ProofRunner = _run_proof,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Raw proof rows from the user's command, and errors (never raises)."""
    base = {
        "repo": str(checkout.repo_path),
        "name": checkout.name,
        "path": str(checkout.path),
        "ref": checkout.ref or "",
    }
    per_tag = any("{tag}" in a for a in proof_argv)
    calls = (
        [_fill(proof_argv, {**base, "tag": t}) for t in candidates]
        if per_tag
        else [_fill(proof_argv, base)]
    )
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for argv in calls:
        try:
            done = runner(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"{shlex.join(argv)}: {exc}")
            continue
        if done.returncode != 0:
            errors.append(
                f"{shlex.join(argv)}: exit {done.returncode} "
                f"{done.stderr.strip()[:200]}"
            )
            continue
        try:
            rows += _parse_proofs(done.stdout)
        except ValueError:
            errors.append(f"{shlex.join(argv)}: output is not JSON")
    return rows, errors


def verify_proof(
    row: dict[str, Any],
    checkout: Checkout,
    tags: dict[str, str],
    git: GitRunner = _git,
) -> dict[str, Any]:
    """Cross-check one proof row against git; returns the recorded proof."""
    tag = str(row.get("tag"))
    commit = str(row.get("commit") or "").strip()
    claimed = bool(row.get("proven"))
    out: dict[str, Any] = {
        "tag": tag,
        "commit": commit or None,
        "claimed": claimed,
        "evidence": str(row.get("evidence") or "")[:500],
        "proven": False,
        "reason": "",
        "relation": None,
    }
    rel = compare(tag, checkout.ref or "")
    out["relation"] = {1: "newer", 0: "pin", -1: "older", None: None}[rel]
    if rel is None:
        out["reason"] = "tag is not in the pin's series"
        return out
    if not claimed:
        out["reason"] = "the proof command did not prove it"
        return out
    remote = remote_tag_sha(checkout.repo_path, tag, git)
    local = tags.get(tag)
    if remote is None:
        out["reason"] = "tag not found on origin (git ls-remote)"
    elif commit and not remote.startswith(commit) and not commit.startswith(remote):
        out["reason"] = f"commit {commit[:12]} differs from origin's {remote[:12]}"
    elif local and local != remote:
        out["reason"] = f"local tag {local[:12]} differs from origin's {remote[:12]}"
    else:
        out["proven"] = True
        out["commit"] = remote
    return out


# ---- check -----------------------------------------------------------------------
def check_checkout(
    checkout: Checkout,
    *,
    fetch: bool = True,
    proof_argv: Sequence[str] | None = None,
    incident: str | None = None,
    git: GitRunner = _git,
    runner: ProofRunner = _run_proof,
) -> dict[str, Any]:
    ref = checkout.ref or ""
    pin = parse_tag(ref)
    out: dict[str, Any] = {
        "path": str(checkout.path),
        "name": checkout.name,
        "repo": str(checkout.repo_path),
        "role": checkout.role,
        "ref": checkout.ref,
        "pinned_sha": checkout.pinned_sha,
        "evidence": checkout.evidence,
        "series": str(pin.series) if pin else None,
        "fetch_error": None,
        "candidates": [],
        "proofs": [],
        "proof_errors": [],
        "rollback": None,
        "recovery": [],
        "skipped": None,
    }
    if pin is None:
        out["skipped"] = f"ref {ref!r} is not a tag in a known series"
        return out
    if fetch:
        done = git(["-C", str(checkout.repo_path), "fetch", "--tags", "--quiet"])
        if done.returncode != 0:
            out["fetch_error"] = done.stderr.strip()[:200] or "git fetch failed"
    tags = local_tags(checkout.repo_path, git)
    out["candidates"] = [
        {"tag": t, "sha": tags.get(t)} for t in newer_in_series(ref, list(tags))
    ]
    if incident:
        inc = parse_tag(incident)
        if inc is not None and inc.series == pin.series:
            out["recovery"] = newer_in_series(incident, list(tags))
    if proof_argv:
        names = [c["tag"] for c in out["candidates"]]
        rows, errors = run_proofs(checkout, names, proof_argv, runner=runner)
        out["proof_errors"] = errors
        out["proofs"] = [verify_proof(r, checkout, tags, git) for r in rows]
        older = [p for p in out["proofs"] if p["proven"] and p["relation"] == "older"]
        newer_or_pin = [
            p
            for p in out["proofs"]
            if p["proven"] and p["relation"] in ("newer", "pin")
        ]
        if older and not newer_or_pin:
            out["rollback"] = max(older, key=lambda p: parse_tag(p["tag"]).key)  # type: ignore[union-attr]
    return out


def apply_target(result: dict[str, Any]) -> str | None:
    """The newest proven tag in the series, if it is not already the pin."""
    proven = [p for p in result["proofs"] if p["proven"]]
    if not proven:
        return None
    best = max(proven, key=lambda p: parse_tag(p["tag"]).key)  # type: ignore[union-attr]
    return None if best["tag"] == result["ref"] else str(best["tag"])


def apply_proven(
    store: CheckoutStore,
    checkout: Checkout,
    result: dict[str, Any],
    git: GitRunner = _git,
) -> dict[str, Any]:
    """Move the pin to its proven tag; only a present, detached, clean checkout."""
    tag = apply_target(result)
    if tag is None:
        return {"action": "none", "reason": "no proven tag other than the pin"}
    if not checkout.path.is_dir():
        return {"action": "skipped", "reason": "checkout is missing", "tag": tag}
    branch = _on_branch(checkout.path, git)
    if branch:
        return {
            "action": "skipped",
            "tag": tag,
            "reason": f"branch {branch!r} is checked out; a pin needs a detached "
            "checkout (git -C PATH checkout --detach)",
        }
    if _dirty(checkout.path, git):
        return {
            "action": "skipped",
            "tag": tag,
            "reason": "the checkout has uncommitted changes (commit or stash them)",
        }
    proof = next(p for p in result["proofs"] if p["tag"] == tag)
    evidence = f"proven {time.strftime('%Y-%m-%d')}: {proof['evidence']}".strip()
    try:
        moved, action = pin_worktree(
            store,
            checkout.repo_path,
            checkout.name,
            tag,
            path=checkout.path,
            role=checkout.role,
            evidence=evidence[:500],
            git=git,
        )
    except ValueError as exc:
        return {"action": "skipped", "tag": tag, "reason": str(exc)}
    return {"action": action, "tag": tag, "sha": moved.pinned_sha}


# ---- review state ----------------------------------------------------------------
def state_path(agents_dir: Path) -> Path:
    return agents_dir / "pending" / STATE_NAME


def _load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def summary_line(result: dict[str, Any]) -> str:
    parts = []
    if result["candidates"]:
        tags = ", ".join(c["tag"] for c in result["candidates"][:5])
        parts.append(f"newer tags (candidates, not proven): {tags}")
    if result["rollback"]:
        parts.append(f"ROLLBACK: proven {result['rollback']['tag']} is older")
    proven = [
        p["tag"] for p in result["proofs"] if p["proven"] and p["relation"] == "newer"
    ]
    if proven:
        parts.append(f"proven newer: {', '.join(proven)}")
    return (
        f"{result['path']} pinned at {result['ref']}: "
        + "; ".join(parts)
        + f" -> `workgraph worktree pin {result['repo']} {result['name']} "
        "--check-newer --proof-command ...`"
    )


def record_drift(
    agents_dir: Path, results: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Update the review state; return the results with drift new since last run."""
    path = state_path(agents_dir)
    state = _load_state(path)
    seen: dict[str, list[str]] = dict(state.get("seen") or {})
    lines: dict[str, str] = dict(state.get("lines") or {})
    new: list[dict[str, Any]] = []
    for r in results:
        if r["skipped"]:
            continue
        key = r["path"]
        marks = [c["tag"] for c in r["candidates"]]
        if r["rollback"]:
            marks.append("rollback:" + r["rollback"]["tag"])
        if not marks:
            seen.pop(key, None)
            lines.pop(key, None)
            continue
        if set(marks) - set(seen.get(key, [])):
            new.append(r)
            lines[key] = summary_line(r)
        seen[key] = marks
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        path,
        json.dumps(
            {
                "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "seen": seen,
                "lines": lines,
            },
            indent=2,
        )
        + "\n",
    )
    return new


def review_lines(agents_dir: Path) -> list[str]:
    """Hub review section: one line per pin with unresolved drift."""
    state = _load_state(state_path(agents_dir))
    return [str(v) for _, v in sorted((state.get("lines") or {}).items())]
