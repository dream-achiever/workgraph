# SPDX-License-Identifier: Apache-2.0
"""What a backup exports of one file: the JSON and Markdown filters, the secret
scan and the size limit.

Split out of :mod:`workgraph.agents.backup_export` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.secrets import (
    URL_CREDENTIALS_RE,
    VALUE_RE,
    find_secrets,
    is_reference,
)

MAX_FILE = 2 * 1024 * 1024


# Text secret rules for the rescan. ``looks_secret``'s loose inline-assignment
# rule is left out for prose ("Secret: see Keychain" is not a secret); the
# quoted-literal rule below covers real assignments.
_TEXT_SECRET_RULES: dict[str, re.Pattern[str]] = {
    "known-token-format": VALUE_RE,
    "jwt": re.compile(
        r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    ),
    "aws-secret": re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*[^\s$<{]{20,}"),
    # No leading word boundary: FOO_TOKEN = "..." and MY_PASSWORD: '...' count.
    "assigned-secret": re.compile(
        r"(?i)(password|passwd|secret|api[_-]?key|token)[A-Za-z0-9_]*\s*[:=]\s*"
        r"['\"][^'\"\s$<{]{8,}['\"]"
    ),
}


# Only outside prose Markdown, where "Token: see the Keychain" is normal text.
_CODE_SECRET_RULES: dict[str, re.Pattern[str]] = {
    # export API_TOKEN=abcd1234... (unquoted literal; $VAR, $(cmd), <ref> are fine)
    "unquoted-assigned-secret": re.compile(
        r"(?im)^\s*(?:export\s+)?[A-Za-z0-9_]*"
        r"(password|passwd|secret|token|api[_-]?key)[A-Za-z0-9_]*\s*=\s*"
        r"(?![$<{(])[^\s\"'#;()\[\]$]{8,}\s*$"
    ),
    "bearer-credential": re.compile(
        r"(?im)(?:authorization\s*[:=]\s*['\"]?\s*)?\b(bearer|basic)\s+"
        r"(?![$<{])[A-Za-z0-9._~+/=-]{16,}"
    ),
}


# A term matches a whole word part. Word parts end at anything that is not a
# letter (digits, ``_``, ``-``, ``.``) and at a camelCase hump, so ``natco``
# hits ``natcoKey``, ``myNatco`` and ``natco_2`` but not ``signature`` for
# ``nat``. Letter classes are case-sensitive inside the ignore-case pattern.
_WORD_EDGE_L = r"(?:(?<![A-Za-z])|(?<=(?-i:[a-z]))(?=(?-i:[A-Z])))"


_WORD_EDGE_R = (
    r"(?:(?![A-Za-z])|(?<=(?-i:[a-z]))(?=(?-i:[A-Z]))"
    r"|(?<=(?-i:[A-Z]))(?=(?-i:[A-Z][a-z])))"
)


def _term_entries(raw: Any) -> list[tuple[str, bool]]:
    """``doc_terms``/``name_terms`` entries as ``(term, substring)``.

    A plain string matches whole word parts only (see ``_WORD_EDGE_L``), so
    ``acme`` hits ``acme-api``, ``acmeApi`` and ``ACME42`` but not ``acmeist``.
    ``{"term": "...", "substring": true}`` opts one term into substring
    matching (product plan v3 D4).
    """
    out: list[tuple[str, bool]] = []
    for entry in raw or ():
        if isinstance(entry, dict):
            term = str(entry.get("term") or "")
            substring = bool(entry.get("substring"))
        else:
            term, substring = str(entry), False
        if term:
            out.append((term, substring))
    return out


def term_pattern(term: str, substring: bool = False) -> str:
    """Regex source for one filter term (case is ignored by the caller)."""
    escaped = re.escape(term)
    return escaped if substring else f"{_WORD_EDGE_L}{escaped}{_WORD_EDGE_R}"


@dataclass(frozen=True)
class Filter:
    hard: tuple[re.Pattern[str], ...] = ()
    soft: re.Pattern[str] | None = None
    name_terms: tuple[str, ...] = ()
    allow_names: frozenset[str] = frozenset()
    soft_terms: tuple[tuple[str, re.Pattern[str]], ...] = ()
    name_patterns: tuple[tuple[str, re.Pattern[str]], ...] = ()

    @classmethod
    def from_data(cls, data: dict[str, Any]) -> Filter:
        hard = tuple(
            re.compile(str(p), re.IGNORECASE)
            for p in data.get("content_patterns") or ()
            if p
        )
        doc = _term_entries(data.get("doc_terms"))
        soft = (
            re.compile("|".join(term_pattern(t, s) for t, s in doc), re.IGNORECASE)
            if doc
            else None
        )
        names = _term_entries(data.get("name_terms"))
        return cls(
            hard=hard,
            soft=soft,
            name_terms=tuple(t.lower() for t, _ in names),
            allow_names=frozenset(str(n) for n in data.get("allow_names") or ()),
            soft_terms=tuple(
                (t, re.compile(term_pattern(t, s), re.IGNORECASE)) for t, s in doc
            ),
            name_patterns=tuple(
                (t, re.compile(term_pattern(t, s), re.IGNORECASE)) for t, s in names
            ),
        )

    def hard_hit(self, text: str) -> bool:
        return any(rx.search(text) for rx in self.hard)

    def soft_hit(self, text: str) -> bool:
        return bool(self.soft and self.soft.search(text))

    def any_hit(self, text: str) -> bool:
        return self.hard_hit(text) or self.soft_hit(text)

    def name_term(self, rel: str) -> str | None:
        """The ``name_terms`` entry that keeps ``rel`` home, if any."""
        parts = Path(rel).parts
        if parts and parts[-1] in self.allow_names:
            return None
        for term, rx in self.name_patterns:
            if any(rx.search(p) for p in parts):
                return term
        return None

    def name_blocked(self, rel: str) -> bool:
        return self.name_term(rel) is not None

    def explain(self, text: str, *, soft: bool = True) -> list[tuple[int, str]]:
        """``(line, label)`` for every filter hit; never the matched text.

        Hard patterns are named by index (``content_patterns[2]``) because a
        pattern can spell out what it protects; terms are the user's own words
        and are named as written.
        """
        hits: list[tuple[int, str]] = []
        for number, line in enumerate(text.splitlines(), 1):
            for idx, rx in enumerate(self.hard):
                if rx.search(line):
                    hits.append((number, f"content_patterns[{idx}]"))
            if soft:
                for term, rx in self.soft_terms:
                    if rx.search(line):
                        hits.append((number, f"doc term {term!r}"))
        return hits

    def first_hit(self, text: str, *, soft: bool = True) -> str:
        """Short ``label, line N`` for the first hit, for skip reasons."""
        hits = self.explain(text, soft=soft)
        if not hits:
            return ""
        line, label = hits[0]
        more = f", +{len(hits) - 1} more" if len(hits) > 1 else ""
        return f"{label}, line {line}{more}"


# ---- Markdown blocks ----------------------------------------------------------
_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s")


def md_blocks(text: str) -> list[tuple[str, list[str]]]:
    """Markdown as blocks: code, heading (h1..h6), table row, item, para, blank."""
    lines = text.split("\n")
    blocks: list[tuple[str, list[str]]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.lstrip().startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].lstrip().startswith("```"):
                j += 1
            blocks.append(("code", lines[i : j + 1]))
            i = j + 1
            continue
        if not line.strip():
            blocks.append(("blank", [line]))
            i += 1
            continue
        if line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            blocks.append((f"h{level}", [line]))
            i += 1
            continue
        if line.lstrip().startswith("|"):
            blocks.append(("row", [line]))
            i += 1
            continue
        match = _ITEM_RE.match(line)
        if match:
            indent = len(match.group(1))
            j = i + 1
            while (
                j < len(lines)
                and lines[j].strip()
                and not _ITEM_RE.match(lines[j])
                and len(lines[j]) - len(lines[j].lstrip()) > indent
                and not lines[j].lstrip().startswith("|")
            ):
                j += 1
            blocks.append(("item", lines[i:j]))
            i = j
            continue
        j = i + 1
        while (
            j < len(lines)
            and lines[j].strip()
            and not lines[j].startswith("#")
            and not _ITEM_RE.match(lines[j])
            and not lines[j].lstrip().startswith(("|", "```"))
        ):
            j += 1
        blocks.append(("para", lines[i:j]))
        i = j
    return blocks


def _level(kind: str) -> int:
    return int(kind[1:]) if kind.startswith("h") and kind[1:].isdigit() else 0


def filter_markdown(text: str, rules: Filter) -> tuple[str, int]:
    """Drop blocks with a soft term; keep headings consistent.

    A dropped heading takes its whole section (down to the next heading of
    the same or a higher level). A heading left with nothing under it is
    removed. Front matter is all-or-nothing. Returns ``(text, dropped)``;
    an empty text means nothing is left.
    """
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end > 0 and rules.any_hit(text[: end + 4]):
            return "", 1
    kept: list[tuple[str, list[str]]] = []
    dropped = 0
    skip_level: int | None = None
    for kind, lines in md_blocks(text):
        if skip_level is not None:
            if _level(kind) and _level(kind) <= skip_level:
                skip_level = None
            else:
                dropped += kind != "blank"
                continue
        if kind != "blank" and rules.any_hit("\n".join(lines)):
            dropped += 1
            if _level(kind):
                skip_level = _level(kind)
            continue
        kept.append((kind, lines))
    out: list[str] = []
    for idx, (kind, lines) in enumerate(kept):
        if _level(kind):
            rest = [k for k, _ in kept[idx + 1 :] if k != "blank"]
            if not rest or (_level(rest[0]) and _level(rest[0]) <= _level(kind)):
                continue
        out.extend(lines)
    result = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"
    if not re.sub(r"[#\s]", "", result):
        return "", dropped
    return result, dropped


_DROP = object()


def filter_json(node: Any, rules: Filter) -> Any:
    """Remove dict entries and list items whose key or value matches."""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if rules.any_hit(str(key)):
                continue
            kept = filter_json(value, rules)
            if kept is not _DROP:
                out[key] = kept
        return out
    if isinstance(node, list):
        return [x for x in (filter_json(v, rules) for v in node) if x is not _DROP]
    # Numbers too: an account id is a number. bool is an int, but never a hit.
    scalar = isinstance(node, (str, int, float)) and not isinstance(node, bool)
    if scalar and rules.any_hit(str(node)):
        return _DROP
    return node


# ---- secret rescan ------------------------------------------------------------
# A regex source (``TOKEN_SOURCE = '\\d+(?:\\.\\d+)*'``) is code, not a secret:
# escaped classes or a non-capturing group never appear in generated tokens.
_REGEX_LITERAL_RE = re.compile(r"\\\\?[dwsDWSb]|\(\?[:=!<]")


def _regex_literal(assignment: str) -> bool:
    quoted = re.search(r"['\"]([^'\"]*)['\"]\s*$", assignment)
    return bool(quoted and _REGEX_LITERAL_RE.search(quoted.group(1)))


def text_secret_hits(text: str, *, prose: bool = True) -> list[str]:
    """Rule names that match ``text``; ``prose=False`` adds the code-only rules."""
    rules = (
        _TEXT_SECRET_RULES if prose else {**_TEXT_SECRET_RULES, **_CODE_SECRET_RULES}
    )
    hits = [
        name
        for name, rx in rules.items()
        if any(not _regex_literal(m.group(0)) for m in rx.finditer(text))
    ]
    for match in URL_CREDENTIALS_RE.finditer(text):
        if not is_reference(match.group(1)):
            hits.append("url-credentials")
            break
    return hits


def scan_file(path: Path) -> list[str]:
    """Rule names that matched in one built file (never the value)."""
    text = _read_text(path)
    if text is None:
        return ["binary or unreadable"]
    hits: list[str] = []
    data: Any = None
    if path.suffix in {".json", ".toml"}:
        try:
            data = json.loads(text) if path.suffix == ".json" else tomllib.loads(text)
        except ValueError:
            data = None
    if data is not None:
        hits += [f"secret at {key}" for key in find_secrets(data)]
    hits += secret_hit_lines(text, prose=path.suffix == ".md")
    return sorted(set(hits))


def secret_hit_lines(text: str, *, prose: bool = True) -> list[str]:
    """``rule (line N)`` for each secret rule that matches; never the value.

    Rules are tried line by line first, so the report can point at a line;
    a rule that matches only across lines is reported without one.
    """
    found: dict[str, int | None] = {}
    for number, line in enumerate(text.splitlines(), 1):
        for name in text_secret_hits(line, prose=prose):
            found.setdefault(name, number)
    for name in text_secret_hits(text, prose=prose):
        found.setdefault(name, None)
    return [
        f"{name} (line {line})" if line is not None else name
        for name, line in found.items()
    ]


# ---- export -------------------------------------------------------------------
def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None
