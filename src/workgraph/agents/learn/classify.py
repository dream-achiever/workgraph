# SPDX-License-Identifier: Apache-2.0
"""Sort a commit's files by kind and match it to themes (deterministic, no model).

A *kind* says what a file is (script, skill, hook, schedule, ...). A *theme*
says which general problem a commit works on (schedule, local model, gate, ...)
and which workgraph feature already owns it. The theme catalog is data:
``themes.json`` in this package plus the user's ``themes`` in ``learn.json``.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

# Kind rules, first match wins. Order matters: SKILL.md before *.md.
_KIND_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(rx, re.IGNORECASE))
    for kind, rx in (
        ("skill", r"(^|/)SKILL\.md$"),
        ("rule", r"(^|/)(AGENTS|CLAUDE|GEMINI)\.md$|\.cursor/rules/|\.mdc$"),
        ("schedule", r"\.plist$|(^|/)(cron|launchd)"),
        ("hook", r"(^|/)hooks?/|hooks\.json$|(^|/)\.pre-commit|(^|/)\.githooks/"),
        ("mcp-config", r"\.mcp\.json$|(^|/)mcp/.*\.(json|toml|ya?ml)$|servers\.json$"),
        ("test", r"(^|/)tests?/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.spec\.[a-z]+$"),
        ("script", r"\.(sh|bash|zsh|py|js|mjs|ts|rb|pl)$|(^|/)bin/[^/.]+$"),
        ("doc", r"\.(md|rst|txt|adoc)$"),
        (
            "config",
            r"(^|/)\.[^/]+ignore$|\.(toml|ini|cfg|env\.example)$|(^|/)\.[a-z]+rc$",
        ),
        ("data", r"\.(ya?ml|json|jsonl|csv|tsv|xml|graphml|html|svg|png|jpg)$"),
    )
)
# Kinds that are tooling (worth a product look) rather than site content.
TOOLING_KINDS = frozenset(
    {"skill", "rule", "schedule", "hook", "mcp-config", "script", "test", "config"}
)


@dataclass(frozen=True)
class Theme:
    id: str
    title: str
    feature: str
    item: str
    paths: tuple[re.Pattern[str], ...]
    subject: tuple[re.Pattern[str], ...]


@dataclass
class Classification:
    kinds: dict[str, int] = field(default_factory=dict)
    themes: list[str] = field(default_factory=list)
    suggestion: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "kinds": self.kinds,
            "themes": self.themes,
            "suggestion": self.suggestion,
        }


def file_kind(path: str) -> str:
    for kind, rx in _KIND_RULES:
        if rx.search(path):
            return kind
    return "other"


def _compile(rows: list[str]) -> tuple[re.Pattern[str], ...]:
    out = []
    for rx in rows:
        try:
            out.append(re.compile(rx, re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"bad theme pattern {rx!r}: {exc}") from exc
    return tuple(out)


def load_themes(extra: list[dict[str, Any]] | None = None) -> list[Theme]:
    """Built-in catalog, then the user's themes (same id replaces)."""
    text = resources.files(__package__).joinpath("themes.json").read_text("utf-8")
    rows: dict[str, dict[str, Any]] = {r["id"]: r for r in json.loads(text)["themes"]}
    for row in extra or []:
        if not row.get("id"):
            raise ValueError("every user theme needs an id")
        rows[str(row["id"])] = row
    return [
        Theme(
            id=str(r["id"]),
            title=str(r.get("title") or r["id"]),
            feature=str(r.get("feature") or ""),
            item=str(r.get("item") or ""),
            paths=_compile(list(r.get("paths") or [])),
            subject=_compile(list(r.get("subject") or [])),
        )
        for r in rows.values()
    ]


def excluded(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def classify(subject: str, files: list[str], themes: list[Theme]) -> Classification:
    kinds: dict[str, int] = {}
    for path in files:
        kind = file_kind(path)
        kinds[kind] = kinds.get(kind, 0) + 1
    matched = [
        t.id
        for t in themes
        if any(rx.search(subject) for rx in t.subject)
        or any(rx.search(p) for rx in t.paths for p in files)
    ]
    return Classification(
        kinds=dict(sorted(kinds.items())),
        themes=matched,
        suggestion=_suggest(kinds, matched, themes),
    )


def _suggest(kinds: dict[str, int], matched: list[str], themes: list[Theme]) -> str:
    tooling = TOOLING_KINDS.intersection(kinds)
    if not kinds:
        return "empty commit: skip"
    if not tooling:
        return "site content only (docs/data): likely site-specific"
    by_id = {t.id: t for t in themes}
    owners = [
        by_id[t].feature + (f" [{by_id[t].item}]" if by_id[t].item else "")
        for t in matched
        if by_id[t].feature
    ]
    if owners:
        return "compare with " + "; ".join(owners[:3])
    return "tooling with no known theme: candidate new feature"
