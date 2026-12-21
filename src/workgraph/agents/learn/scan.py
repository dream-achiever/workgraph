# SPDX-License-Identifier: Apache-2.0
"""Scan sources into the ledger and check that the ledger is complete.

Local refs only: no fetch, no network. A scan adds every commit in the source
range that the ledger lacks (merges left out) and never changes a decided row.
``check`` returns every way the ledger can be wrong: commits not scanned, rows
not decided, rows whose commit left the branch (rebase or force-push), and plan
items named by a decision that the plan does not contain.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub.plan_tracker import tracker_ids
from workgraph.agents.learn import classify, ledger
from workgraph.agents.learn.config import Config, Source

FILES_CAP = 200  # file names kept per row; the count is always exact


def _git(repo: Path, *args: str, stdin: str | None = None, timeout: float = 30) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            input=stdin,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"git {args[0]} in {repo}: {exc}") from exc
    if done.returncode != 0:
        raise ValueError(f"git {' '.join(args[:3])} in {repo}: {done.stderr.strip()}")
    return done.stdout


def commits_in_range(source: Source) -> list[tuple[str, str, str]]:
    """``(sha, author date, subject)`` oldest first, merges left out."""
    for ref in filter(None, (source.branch, source.base)):
        _git(source.repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    out = _git(
        source.repo, "log", "--no-merges", "--reverse",
        "--format=%H%x1f%aI%x1f%s", source.range,
    )  # fmt: skip
    rows = []
    for line in out.splitlines():
        sha, date, subject = [*line.split("\x1f"), "", ""][:3]
        rows.append((sha, date, subject))
    return rows


def _files(repo: Path, sha: str) -> list[str]:
    out = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha)
    return [f for f in out.splitlines() if f]


def _patch_id(repo: Path, sha: str) -> str:
    """``git show SHA | git patch-id --stable`` on raw bytes (binary-safe)."""
    try:
        show = subprocess.run(
            ["git", "-C", str(repo), "show", "--format=", sha],
            capture_output=True, timeout=60, check=False,
        )  # fmt: skip
        if show.returncode != 0 or not show.stdout.strip():
            return ""
        pid = subprocess.run(
            ["git", "-C", str(repo), "patch-id", "--stable"],
            input=show.stdout, capture_output=True, timeout=60, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    out = pid.stdout.decode("ascii", "replace").split()
    return out[0] if out else ""


@dataclass
class ScanResult:
    added: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return sum(len(v) for v in self.added.values())


def scan(paths: HubPaths, config: Config, only: str | None = None) -> ScanResult:
    themes = classify.load_themes(config.themes)
    book = ledger.load(paths)
    by_patch = {
        row.get("patch_id"): row
        for entries in book.values()
        for row in entries.values()
        if row.get("patch_id")
    }
    result = ScanResult()
    for source in config.sources:
        if only and source.name != only:
            continue
        entries = book.setdefault(source.name, {})
        try:
            commits = commits_in_range(source)
        except ValueError as exc:
            result.errors[source.name] = str(exc)
            continue
        added = []
        for sha, date, subject in commits:
            if sha in entries:
                continue
            files = _files(source.repo, sha)
            kept = [f for f in files if not classify.excluded(f, source.exclude)]
            found = classify.classify(subject, kept, themes)
            patch = _patch_id(source.repo, sha)
            row: dict[str, Any] = {
                "source": source.name,
                "sha": sha,
                "date": date,
                "subject": subject,
                "files_total": len(files),
                "files_excluded": len(files) - len(kept),
                "files": kept[:FILES_CAP],
                **found.to_json(),
                "patch_id": patch,
                "scanned_at": ledger.now_iso(),
                "status": "new",
            }
            twin = by_patch.get(patch) if patch else None
            if twin:
                row["same_patch_as"] = twin["sha"]
            entries[sha] = row
            if patch:
                by_patch.setdefault(patch, row)
            added.append(row)
        result.added[source.name] = added
    ledger.save(paths, book)
    return result


# ---- check -----------------------------------------------------------------------
@dataclass
class Check:
    total: int = 0
    decided: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def coverage(self) -> str:
        pct = 100.0 if not self.total else 100.0 * self.decided / self.total
        return f"{self.decided}/{self.total} decided ({pct:.0f}%)"

    def to_json(self) -> dict[str, Any]:
        return {"ok": self.ok, "total": self.total, "decided": self.decided,
                "coverage": self.coverage, "problems": self.problems}  # fmt: skip


def plan_text(plan_dir: str) -> str:
    root = Path(plan_dir).expanduser()
    if not root.is_dir():
        return ""
    return "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(root.rglob("*.md"))
    )


def _item_in_plan(item: str, text: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9-]){re.escape(item)}(?![0-9])", text))


def check(paths: HubPaths, config: Config) -> Check:
    book = ledger.load(paths)
    result = Check()
    text = plan_text(config.plan_dir) if config.plan_dir else ""
    # ADR-0073: tracker ids first; plans without a tracker are searched as text.
    ids = (
        tracker_ids([Path(config.plan_dir).expanduser()]) if config.plan_dir else set()
    )
    if config.plan_dir and not text:
        result.problems.append(f"plan_dir {config.plan_dir}: no markdown found")
    if not config.sources:
        result.problems.append(
            "no sources (workgraph agents learn source add PATH --branch B)"
        )
    for source in config.sources:
        entries = book.get(source.name, {})
        try:
            in_range = {sha for sha, _, _ in commits_in_range(source)}
        except ValueError as exc:
            result.problems.append(f"{source.name}: cannot read range: {exc}")
            continue
        missing = sorted(in_range - entries.keys())
        if missing:
            result.problems.append(
                f"{source.name}: {len(missing)} commit(s) not scanned: "
                + ", ".join(m[:9] for m in missing[:10])
            )
        for sha, row in sorted(entries.items(), key=lambda kv: kv[1].get("date", "")):
            if sha not in in_range:
                result.problems.append(
                    f"{source.name}: {sha[:9]} {row.get('subject', '')!r} is no longer "
                    f"in {source.range} (rebased or force-pushed); decide its rewrite "
                    "and drop it with `learn forget`"
                )
                continue
            result.total += 1
            status = row.get("status", "new")
            if status == "new":
                result.problems.append(
                    f"{source.name}: {sha[:9]} not decided: {row.get('subject', '')}"
                )
                continue
            result.decided += 1
            for item in filter(None, re.split(r"[,\s]+", row.get("item", ""))):
                if not config.plan_dir:
                    result.problems.append(
                        f"{source.name}: {sha[:9]} names {item} but plan_dir is not set"
                    )
                elif item not in ids and text and not _item_in_plan(item, text):
                    result.problems.append(
                        f"{source.name}: {sha[:9]} names {item}, "
                        f"which is not in {config.plan_dir}"
                    )
        result.total += len(missing)
    return result


def forget(
    paths: HubPaths, config: Config, source: str, sha_prefix: str
) -> dict[str, Any]:
    """Drop a row whose commit left the branch; refuses a commit still in range."""
    spec = config.source(source)
    if spec is None:
        raise ValueError(f"no source named {source}")
    book = ledger.load(paths)
    hits = ledger.find(book, sha_prefix, source)
    if not hits:
        raise ValueError(f"{sha_prefix}: not in the ledger for {source}")
    row = hits[0]
    if row["sha"] in {sha for sha, _, _ in commits_in_range(spec)}:
        raise ValueError(
            f"{row['sha'][:9]} is still in {spec.range}: decide it instead"
        )
    del book[source][row["sha"]]
    ledger.save(paths, book)
    return row
