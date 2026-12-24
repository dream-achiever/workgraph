# SPDX-License-Identifier: Apache-2.0
"""Markdown report (``~/.agents/pending/learn.md``) and the short session line."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.learn import ledger
from workgraph.agents.learn.config import Config
from workgraph.agents.learn.scan import Check, commits_in_range
from workgraph.state import write_text_atomic

TRIAGE = "workgraph agents learn decide SHA --as STATUS [--item ID] [--note TEXT]"


def report_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "learn.md"


def _row_line(row: dict[str, Any]) -> str:
    kinds = (
        ", ".join(f"{k} x{n}" for k, n in row.get("kinds", {}).items()) or "no files"
    )
    themes = ", ".join(row.get("themes", [])) or "none"
    twin = (
        f" (same patch as {row['same_patch_as'][:9]})"
        if row.get("same_patch_as")
        else ""
    )
    return (
        f"- `{row['sha'][:9]}` {row.get('date', '')[:10]} "
        f"{row.get('subject', '')}{twin}\n"
        f"  - kinds: {kinds}; themes: {themes}\n"
        f"  - suggestion: {row.get('suggestion', '')}"
    )


def render(book: dict[str, dict[str, dict[str, Any]]], result: Check) -> str:
    out = [
        "# Learn: daily tooling commits waiting for a product decision",
        "",
        f"Coverage: {result.coverage}. Check: {'ok' if result.ok else 'NOT ok'}.",
        "",
        f"Decide each commit: `{TRIAGE}`.",
        "Statuses: " + "; ".join(f"`{k}` {v}" for k, v in ledger.STATUSES.items()),
        "",
    ]
    for source in sorted(book):
        all_rows = ledger.rows(book, source)
        counts = Counter(r.get("status", "new") for r in all_rows)
        out.append(f"## {source}")
        out.append("")
        out.append(
            "Status: "
            + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "empty")
        )
        themes = Counter(t for r in all_rows for t in r.get("themes", []))
        if themes:
            out.append(
                "Themes: " + ", ".join(f"{t} {n}" for t, n in themes.most_common())
            )
        out.append("")
        waiting = [r for r in all_rows if r.get("status") == "new"]
        out.append(f"### Not decided ({len(waiting)})")
        out.append("")
        out.extend(_row_line(r) for r in waiting)
        if not waiting:
            out.append("- nothing")
        out.append("")
    if result.problems:
        out.append("## Check problems")
        out.append("")
        out.extend(f"- {p}" for p in result.problems)
        out.append("")
    return "\n".join(out)


def write(paths: HubPaths, result: Check) -> Path:
    path = report_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, render(ledger.load(paths), result))
    return path


def waiting_count(paths: HubPaths, config: Config) -> int:
    """Commits in range that are not scanned or not decided (fast: no patch-id)."""
    book = ledger.load(paths)
    total = 0
    for source in config.sources:
        entries = book.get(source.name, {})
        try:
            shas = [sha for sha, _, _ in commits_in_range(source)]
        except ValueError:
            continue
        total += sum(
            1 for sha in shas if entries.get(sha, {}).get("status", "new") == "new"
        )
    return total


def waiting_rows(paths: HubPaths, config: Config) -> list[dict[str, str]]:
    """The commits :func:`waiting_count` counts, oldest first: ``sha``,
    ``source``, ``date`` (author, ISO) and ``subject``. The inbox reads it
    (ADR-0109); a source whose range cannot be read is left out, as there."""
    book = ledger.load(paths)
    out: list[dict[str, str]] = []
    for source in config.sources:
        entries = book.get(source.name, {})
        try:
            rows = commits_in_range(source)
        except ValueError:
            continue
        out += [
            {"sha": sha, "source": source.name, "date": date, "subject": subject}
            for sha, date, subject in rows
            if entries.get(sha, {}).get("status", "new") == "new"
        ]
    return out
