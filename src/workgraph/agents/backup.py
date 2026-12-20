# SPDX-License-Identifier: Apache-2.0
"""Hub backup, restore and backup retention (product plan C1).

``workgraph agents backup init|run|status|check|restore|schedule|prune``

- **Target.** A private git remote the user names at ``init``. workgraph
  pushes with the user's own git and credentials, never creates a remote and
  never pushes to one it was not given. The local checkout defaults to
  ``~/.agents-backup``; the exported copy lives under ``<checkout>/home/``.
- **What goes in** (``CORE``): the portable core of ``~/.agents`` and
  ``~/.mcp``. Installer-owned skills (gstack, graphify, ``skills/synced``,
  ``.skill-lock.json`` entries), symlinked skills and the MCP node packages
  are not copied; ``manifest.json`` lists them with their versions.
- **What stays out.** ``~/.agents/backup-filter.json`` (never backed up)::

      {"content_patterns": [regex, ...],   # hard: the file stays home
       "doc_terms": [word, ...],           # soft: Markdown blocks are dropped
       "name_terms": [word, ...],          # path names that stay home
       "allow_names": [file name, ...]}    # exceptions to name_terms

  Terms match whole word parts: a term next to a letter does not match
  (``om`` in ``commit``), but digits, ``_``, ``-`` and camelCase humps end a
  word (``natco`` in ``natcoKey``). ``{"term": "x", "substring": true}`` opts
  one term into substring matching; use it for plurals and glued words.
  ``backup check PATH...`` shows what a run would do with given files, with
  the term and line of every hit, and writes nothing.

  Without the file the backup refuses to run (fail closed). A soft term in
  Markdown drops only the matching block; a dropped heading takes its whole
  section, and headings left with nothing under them are removed too. In
  JSON, entries that match are removed.
- **Secret rescan.** After the copy is built every file is scanned again
  (``find_secrets`` for JSON/TOML, the ``secrets`` value patterns for text).
  One hit and nothing is committed; ``~/.agents/pending/hub-backup-report.md``
  names the file and the rule, never the value.
- **Commits only on change.** The copy is rebuilt every run (deletions reach
  the backup too); ``git add -A`` plus ``diff --cached`` decides. The
  manifest keeps its previous ``generated`` time when nothing else changed.
- **Restore** is a dry run by default. ``--apply`` merges JSON (objects key
  by key, lists gain missing items), writes a differing Markdown file next to
  the original as ``<name>.restored``, backs up every file it touches into
  ``~/.mcp/backups/<stamp>/`` (undo with ``workgraph agents restore``), and
  prints a reinstall checklist.
- **Schedule.** LaunchAgent ``com.workgraph.agents-backup``: an hourly calendar
  slot (a slot missed during sleep runs at the next wake) and at login.
- **Retention.** ``prune`` keeps the newest N entries per kind in
  ``~/.mcp/backups`` and anything newer than D days. Dry run by default.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.secrets import (
    URL_CREDENTIALS_RE,
    VALUE_RE,
    find_secrets,
    is_reference,
)
from workgraph.state import write_text_atomic

BACKUP_LABEL = "com.workgraph.agents-backup"
BACKUP_INTERVAL_SECONDS = 3600  # informational: the schedule is an hourly calendar slot
BACKUP_MINUTE = 17  # launchd StartCalendarInterval minute: hourly, and once after wake
MAX_FILE = 2 * 1024 * 1024
DEFAULT_KEEP = 20
DEFAULT_DAYS = 14

# Portable core: (path under home, kind).
#   doc     Markdown, soft-filtered by block       json   entries filtered
#   file    copied when clean                     tree   every clean file
#   skills  one folder per skill                  memory facts + rebuilt index
CORE: tuple[tuple[str, str], ...] = (
    (".agents/AGENTS.md", "doc"),
    (".agents/README.md", "doc"),
    (".agents/guides", "tree"),
    (".agents/chains.json", "json"),
    (".agents/hooks.json", "json"),
    (".agents/lessons/ledger.json", "json"),
    (".agents/todo/queue.json", "json"),
    (".agents/worklog", "tree"),
    (".agents/skills", "skills"),
    (".agents/memory", "memory"),
    (".agents/connections.json", "json"),
    (".agents/clients.toml", "file"),
    (".agents/doctor.json", "json"),
    (".agents/gate.json", "json"),
    (".agents/guard.json", "json"),
    (".agents/hub.json", "json"),
    (".agents/secret-providers.toml", "file"),
    (".mcp/servers.json", "json"),
    (".mcp/bin", "tree"),
)
# Never copied, whatever the config says.
NEVER = frozenset(
    {
        ".agents/backup-filter.json",
        ".agents/backup.json",
        ".agents/.backup-state.json",
        ".agents/employer.json",
    }
)
# Folders never copied, whatever the config says: career data (brag log,
# debriefs, mocks) is private and may hold employer material (ADR-0081).
NEVER_DIRS = (".agents/career/",)
# Retired skills (`agents skills archive|park`): a secret-looking value there
# leaves the file out instead of blocking the run (Export._leave_out_archived_secret).
ARCHIVE_DIR = ".agents/skills-archive/"


def never(rel: str) -> bool:
    return rel in NEVER or any(
        rel.startswith(d) or rel == d.rstrip("/") for d in NEVER_DIRS
    )


# ".trash": a skill installer's bin of removed skills (deleted content, never copied).
SKIP_PARTS = frozenset(
    {
        "__pycache__",
        ".DS_Store",
        ".git",
        "node_modules",
        ".pytest_cache",
        ".venv",
        ".trash",
    }
)
SKIP_SUFFIXES = (".pyc", ".log", ".lock")
# Generated files whose content changes without a real change.
GENERATED_NAMES = frozenset({"OPEN.md"})
# Skills an installer writes; recorded in the manifest, not copied.
INSTALLER_SKILLS = frozenset({"graphify", "synced", "gstack", ".system"})


def is_gstack_skill(head: str) -> bool:
    """gstack-generated skill: "(gstack)" in the description, or gstack's own
    ``preamble-tier:`` front-matter key (some gstack skills lack the suffix)."""
    front = head.split("---", 2)[1] if head.startswith("---") else ""
    return "(gstack)" in head or "\npreamble-tier:" in f"\n{front}"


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


# ---- locations ----------------------------------------------------------------
def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "backup.json"


def filter_path(paths: HubPaths) -> Path:
    """``backup-filter.json``; or a legacy ``employer.json`` (same keys)."""
    path = paths.agents_dir / "backup-filter.json"
    legacy = paths.agents_dir / "employer.json"
    return legacy if not path.is_file() and legacy.is_file() else path


def state_path(paths: HubPaths) -> Path:
    return paths.agents_dir / ".backup-state.json"


def report_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "hub-backup-report.md"


@dataclass(frozen=True, slots=True)
class BackupConfig:
    remote: str
    checkout: Path
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


def default_checkout(paths: HubPaths) -> Path:
    return paths.home / ".agents-backup"


def load_config(paths: HubPaths) -> BackupConfig | None:
    path = config_path(paths)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    raw = str(data.get("checkout") or "")
    checkout = Path(raw).expanduser() if raw else default_checkout(paths)
    return BackupConfig(
        remote=str(data.get("remote") or ""),
        checkout=checkout,
        include=tuple(str(x) for x in data.get("include") or ()),
        exclude=tuple(str(x) for x in data.get("exclude") or ()),
    )


def save_config(paths: HubPaths, config: BackupConfig) -> None:
    data: dict[str, Any] = {"remote": config.remote, "checkout": str(config.checkout)}
    if config.include:
        data["include"] = list(config.include)
    if config.exclude:
        data["exclude"] = list(config.exclude)
    SyncContext(paths).write_text(config_path(paths), json.dumps(data, indent=2) + "\n")


def load_state(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(paths: HubPaths, **values: Any) -> None:
    state = load_state(paths)
    state.update(values)
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, indent=2, sort_keys=True) + "\n")


# ---- filter -------------------------------------------------------------------
class FilterMissingError(RuntimeError):
    pass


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


def load_filter(paths: HubPaths) -> Filter:
    """The local filter; refuse to run without it (fail closed)."""
    path = filter_path(paths)
    if not path.is_file():
        raise FilterMissingError(
            f"{paths.display(path)} is missing; refusing to back up without it. "
            "It lists what must never leave this machine (employer names, "
            "hosts, account ids). If nothing needs filtering, create an empty "
            'one on purpose: echo \'{"content_patterns": [], "doc_terms": [], '
            f'"name_terms": [], "allow_names": []}}\' > {path}'
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise FilterMissingError(f"{path} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise FilterMissingError(f"{path}: expected a JSON object")
    try:
        return Filter.from_data(data)
    except re.error as exc:
        raise FilterMissingError(f"{path}: bad content pattern ({exc})") from exc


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


@dataclass
class CheckResult:
    """What a backup run would do with one file (``backup check``)."""

    path: str
    verdict: str  # kept | blocks dropped | left out | blocked | unreadable
    hits: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "verdict": self.verdict, "hits": self.hits}


def check_file(path: Path, rules: Filter, rel: str | None = None) -> CheckResult:
    """Filter and scan one file the way ``Export.file`` does; write nothing.

    ``rel`` is the name the name terms see: the path under home for files in
    home (as a backup run sees them), else the path under the folder checked.
    """
    shown = str(path)
    term = rules.name_term(rel if rel is not None else path.name)
    if term is not None:
        return CheckResult(shown, "left out", [f"name term {term!r}"])
    text = _read_text(path)
    if text is None:
        return CheckResult(shown, "unreadable", ["binary, unreadable or over 2 MB"])
    explained = [f"line {n}: {label}" for n, label in rules.explain(text)]
    if path.suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            return CheckResult(shown, "left out", ["invalid JSON"])
        text = json.dumps(filter_json(data, rules), indent=2) + "\n"
        if rules.hard_hit(text):
            return CheckResult(shown, "left out", explained)
    elif rules.hard_hit(text):
        return CheckResult(shown, "left out", explained)
    elif path.suffix == ".md":
        text, dropped = filter_markdown(text, rules)
        if not text:
            return CheckResult(shown, "left out", explained or ["nothing left"])
        if dropped:
            secrets = secret_hit_lines(text, prose=True)
            if secrets:
                return CheckResult(shown, "blocked", secrets)
            return CheckResult(shown, "blocks dropped", explained)
    elif rules.soft_hit(text):
        return CheckResult(shown, "left out", explained)
    secrets = scan_text(text, path.suffix)
    if secrets:
        return CheckResult(shown, "blocked", secrets)
    verdict = "blocks dropped" if explained and path.suffix == ".json" else "kept"
    return CheckResult(shown, verdict, explained)


def scan_text(text: str, suffix: str) -> list[str]:
    """``scan_file`` for text already in memory."""
    hits: list[str] = []
    data: Any = None
    if suffix in {".json", ".toml"}:
        try:
            data = json.loads(text) if suffix == ".json" else tomllib.loads(text)
        except ValueError:
            data = None
    if data is not None:
        hits += [f"secret at {key}" for key in find_secrets(data)]
    hits += secret_hit_lines(text, prose=suffix == ".md")
    return sorted(set(hits))


def check_paths(paths: HubPaths, targets: list[Path]) -> list[CheckResult]:
    """``backup check``: files (folders are walked) as a backup run sees them."""
    rules = load_filter(paths)
    out: list[CheckResult] = []
    for target in targets:
        target = target.expanduser()
        target = target.absolute()
        if target.is_dir():
            base = target
            files = sorted(
                f
                for f in target.rglob("*")
                if f.is_file() and not (set(f.relative_to(base).parts) & SKIP_PARTS)
            )
        elif target.exists():
            base, files = target.parent, [target]
        else:
            out.append(CheckResult(str(target), "unreadable", ["no such file"]))
            continue
        for f in files:
            try:
                rel = str(f.relative_to(paths.home))
            except ValueError:
                rel = str(f.relative_to(base))
            out.append(check_file(f, rules, rel))
    return out


def scan_tree(root: Path) -> list[tuple[str, list[str]]]:
    found = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts:
            rel = str(path.relative_to(root))
            hits = scan_file(path)
            if hits:
                found.append((rel, hits))
    return found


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


@dataclass
class Export:
    """One build of the portable core into ``out/home``."""

    paths: HubPaths
    rules: Filter
    out: Path
    exclude: tuple[str, ...] = ()
    included: list[str] = field(default_factory=list)
    excluded: list[tuple[str, str]] = field(default_factory=list)
    linked: list[str] = field(default_factory=list)
    installer_owned: list[dict[str, str]] = field(default_factory=list)

    @property
    def home(self) -> Path:
        return self.paths.home

    def skip(self, rel: str, why: str) -> None:
        self.excluded.append((rel, why))

    def _excluded_by_config(self, rel: str) -> bool:
        p = Path(rel)
        return any(
            rel == e or p.match(e) or rel.startswith(e.rstrip("/") + "/")
            for e in self.exclude
        )

    def write(self, rel: str, text: str, mode: int | None = None) -> None:
        dest = self.out / "home" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(dest, text)
        if mode is not None:
            os.chmod(dest, (mode & 0o755) | 0o600)
        self.included.append(rel)

    def file(self, rel: str, kind: str = "file") -> None:
        src = self.home / rel
        if never(rel) or self._excluded_by_config(rel):
            return
        if src.is_symlink():
            self.linked.append(rel)
            return
        term = self.rules.name_term(rel)
        if term is not None:
            self.skip(rel, f"filtered name (name term {term!r})")
            return
        text = _read_text(src)
        if text is None:
            self.skip(rel, "binary, unreadable or larger than 2 MB")
            return
        if kind == "json" or (kind == "file" and rel.endswith(".json")):
            try:
                data = json.loads(text)
            except ValueError:
                self.skip(rel, "invalid JSON")
                return
            text = json.dumps(filter_json(data, self.rules), indent=2) + "\n"
            if self.rules.hard_hit(text):  # belt and braces after the filter
                why = self.rules.first_hit(text, soft=False)
                self.skip(rel, f"hard filter pattern after JSON filtering ({why})")
                return
        elif self.rules.hard_hit(text):
            why = self.rules.first_hit(text, soft=False)
            self.skip(rel, f"hard filter pattern ({why})")
            return
        elif kind == "doc" or rel.endswith(".md"):
            text, _ = filter_markdown(text, self.rules)
            if not text:
                self.skip(rel, "nothing left after the filter")
                return
        elif self.rules.soft_hit(text):
            why = self.rules.first_hit(text)
            self.skip(rel, f"filtered term outside Markdown ({why})")
            return
        self.write(rel, text, src.stat().st_mode)
        if rel.startswith(ARCHIVE_DIR):
            self._leave_out_archived_secret(rel)

    def _leave_out_archived_secret(self, rel: str) -> None:
        """A retired skill (``skills-archive``) whose text holds a secret-looking
        value (third-party docs ship sample keys) is left out, not copied: one
        such file blocked the whole hub backup for 20 days (2026-11-24 to
        2026-12-14). Anywhere else a hit still blocks the run (``scan_tree``)."""
        dest = self.out / "home" / rel
        hits = scan_file(dest)
        if hits:
            dest.unlink(missing_ok=True)
            self.included.remove(rel)
            self.skip(
                rel, f"archived skill with a secret-looking value ({', '.join(hits)})"
            )

    def walk(self, rel: str) -> Iterator[str]:
        base = self.home / rel
        for root, dirs, files in os.walk(base):
            root_path = Path(root)
            for d in list(dirs):
                if d in SKIP_PARTS:
                    dirs.remove(d)
                elif (root_path / d).is_symlink():
                    self.linked.append(str((root_path / d).relative_to(self.home)))
                    dirs.remove(d)
            dirs.sort()
            for name in sorted(files):
                if (
                    name in SKIP_PARTS
                    or name in GENERATED_NAMES
                    or name.endswith(SKIP_SUFFIXES)
                ):
                    continue
                yield str((root_path / name).relative_to(self.home))

    def tree(self, rel: str) -> None:
        for f in self.walk(rel):
            self.file(f, "doc" if f.endswith(".md") else "file")

    # skills -------------------------------------------------------------------
    def _lock_entries(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(
                (self.paths.agents_dir / ".skill-lock.json").read_text("utf-8")
            )
        except (OSError, ValueError):
            return {}
        skills = data.get("skills") if isinstance(data, dict) else None
        return skills if isinstance(skills, dict) else {}

    def _installer_owner(self, skill: Path, lock: dict[str, Any]) -> str | None:
        if skill.name in lock:
            return "skills.sh"
        if skill.name in INSTALLER_SKILLS:
            return skill.name.lstrip(".")
        head = (_read_text(skill / "SKILL.md") or "")[:2000]
        if is_gstack_skill(head):
            return "gstack"
        return None

    def _version(self, skill: Path, owner: str, lock: dict[str, Any]) -> str:
        if owner == "skills.sh":
            entry = lock.get(skill.name) or {}
            return str(entry.get("skillFolderHash") or entry.get("updatedAt") or "")
        for cand in (skill / "VERSION", self.paths.skills_dir / owner / "VERSION"):
            text = _read_text(cand) if cand.is_file() else None
            if text:
                return text.strip()
        return ""

    def skills(self, rel: str) -> None:
        base = self.home / rel
        if not base.is_dir():
            return
        lock = self._lock_entries()
        for skill in sorted(base.iterdir()):
            srel = str(skill.relative_to(self.home))
            if skill.is_symlink():
                self.linked.append(srel)
                continue
            if (
                not skill.is_dir()
                or skill.name in SKIP_PARTS
                or self._excluded_by_config(srel)
            ):
                continue
            owner = self._installer_owner(skill, lock)
            if owner is not None:
                if not self.rules.name_blocked(srel):
                    self.installer_owned.append(
                        {
                            "skill": skill.name,
                            "owner": owner,
                            "version": self._version(skill, owner, lock),
                        }
                    )
                continue
            if self.rules.name_blocked(srel):
                self.skip(srel, "filtered name")
                continue
            files = list(self.walk(srel))
            # Hard material anywhere, or a soft term in a script: the whole
            # skill stays home. Soft terms in Markdown drop only those blocks.
            bad = 0
            for f in files:
                text = _read_text(self.home / f)
                if text is not None and (
                    self.rules.hard_hit(text)
                    or (self.rules.soft_hit(text) and not f.endswith(".md"))
                ):
                    bad += 1
            if bad:
                self.skip(srel, f"filtered content in {bad} file(s)")
                continue
            start = len(self.included)
            for f in files:
                self.file(f)
            if not any(p.endswith("/SKILL.md") for p in self.included[start:]):
                for p in self.included[start:]:
                    (self.out / "home" / p).unlink(missing_ok=True)
                del self.included[start:]
                self.skip(srel, "SKILL.md is filtered")

    # memory -------------------------------------------------------------------
    def memory(self, rel: str) -> None:
        base = self.home / rel
        if not base.is_dir():
            return
        for f in self.walk(rel):
            if Path(f).name == "MEMORY.md" or f in NEVER:
                continue
            if self.rules.name_blocked(f):
                self.skip(f, "filtered name")
                continue
            text = _read_text(self.home / f)
            if text is None or self.rules.any_hit(text):
                self.skip(f, "filtered content")
                continue
            self.write(f, text)
        # Rebuild each MEMORY.md index from the facts that were kept.
        for index in sorted(base.rglob("MEMORY.md")):
            irel = str(index.relative_to(self.home))
            if self.rules.name_blocked(irel):
                continue
            kept = []
            for line in (_read_text(index) or "").split("\n"):
                link = re.search(r"\]\(([^)]+)\)", line)
                if link and str(Path(irel).parent / link.group(1)) not in self.included:
                    continue
                if self.rules.any_hit(line):
                    continue
                kept.append(line)
            if any(line.strip() for line in kept if not line.startswith("#")):
                self.write(irel, "\n".join(kept).rstrip("\n") + "\n")

    def run(self, include: tuple[str, ...] = ()) -> None:
        sources = list(CORE) + [(rel, "auto") for rel in include]
        for rel, kind in sources:
            path = self.home / rel
            if not path.exists() and not path.is_symlink():
                continue
            if self._excluded_by_config(rel):
                continue
            if kind == "skills":
                self.skills(rel)
            elif kind == "memory":
                self.memory(rel)
            elif kind == "tree" or (kind == "auto" and path.is_dir()):
                term = self.rules.name_term(rel)
                if term is not None:
                    self.skip(rel, f"filtered name (name term {term!r})")
                else:
                    self.tree(rel)
            else:
                self.file(rel, _auto_kind(rel) if kind == "auto" else kind)


def _auto_kind(rel: str) -> str:
    """An ``include`` file gets the filter of its type: JSON entries and markdown
    blocks carrying filtered material are dropped, other files are all-or-nothing."""
    if rel.endswith(".json"):
        return "json"
    if rel.endswith(".md"):
        return "doc"
    return "file"


# ---- manifest -----------------------------------------------------------------
def node_packages(paths: HubPaths) -> dict[str, str]:
    """``~/.mcp/node`` packages with their locked versions (not copied)."""
    node = paths.mcp_dir / "node"
    try:
        pkg = json.loads((node / "package.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    try:
        lock = json.loads((node / "package-lock.json").read_text("utf-8"))
    except (OSError, ValueError):
        lock = {}
    locked = lock.get("packages", {}) if isinstance(lock, dict) else {}
    out: dict[str, str] = {}
    for name, wanted in sorted((pkg.get("dependencies") or {}).items()):
        entry = locked.get(f"node_modules/{name}") or {}
        out[name] = str(entry.get("version") or wanted)
    return out


def _workgraph_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("workgraph")
    except PackageNotFoundError:
        return ""


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def build_manifest(ex: Export, previous: dict[str, Any]) -> dict[str, Any]:
    rules = ex.rules
    linked = sorted(
        Path(rel).name
        for rel in ex.linked
        if rel.startswith(".agents/skills/") and not rules.name_blocked(rel)
    )
    manifest: dict[str, Any] = {
        "generated": clock.local().isoformat(timespec="seconds"),
        "format": 1,
        "files": len(ex.included),
        "left_out": {
            "filtered_or_unreadable": len(ex.excluded),
            "linked_skills": linked,
            "linked_withheld": sum(1 for rel in ex.linked if rules.name_blocked(rel)),
            "installer_owned_skills": sorted(
                ex.installer_owned, key=lambda d: d["skill"]
            ),
            "node_packages": node_packages(ex.paths),
            "always": ["secrets", "caches", "logs", "~/.mcp/backups", "node_modules"],
        },
        "versions": {
            "workgraph": _workgraph_version(),
            "python": sys.version.split()[0],
        },
        "content_sha256": _tree_digest(ex.out / "home"),
    }
    manifest = filter_json(manifest, rules)
    same = {k: v for k, v in previous.items() if k != "generated"} == {
        k: v for k, v in manifest.items() if k != "generated"
    }
    if same and previous.get("generated"):
        manifest["generated"] = previous["generated"]
    return manifest


README_TEXT = """# Agent hub backup (private)

Portable core of an AI agent setup: global rules, skills the owner wrote,
memory, guides, chains, hooks, lessons, the work log, the MCP registry
(secret references only) and launchers. Written by
`workgraph agents backup run`.

Not in here on purpose: secret values, anything the local filter
(`~/.agents/backup-filter.json`, never backed up) keeps on the machine, and
installer-owned skills and packages (listed in `manifest.json`).

## Restore on a new machine

1. `git clone <this remote> ~/.agents-backup`
2. `workgraph agents backup restore --from ~/.agents-backup` (dry run)
3. `workgraph agents backup restore --from ~/.agents-backup --apply`
4. Follow the checklist it prints.
"""


# ---- git ----------------------------------------------------------------------
def _git(
    checkout: Path, *args: str, check: bool = True, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GIT_SSH_COMMAND=os.environ.get(
            "GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=20"
        ),
    )
    done = subprocess.run(
        ["git", "-C", str(checkout), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=timeout,
    )
    if check and done.returncode != 0:
        reason = (done.stderr or done.stdout).strip()[:400]
        raise RuntimeError(f"git {args[0]}: {reason}")
    return done


def _branch(checkout: Path) -> str:
    done = _git(checkout, "symbolic-ref", "--short", "HEAD", check=False)
    return done.stdout.strip() or "main"


def unpushed_commits(checkout: Path) -> int | None:
    """Commits on HEAD not on the remote branch (None: no commits yet)."""
    if _git(checkout, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode:
        return None
    ref = f"refs/remotes/origin/{_branch(checkout)}"
    has_remote = _git(checkout, "rev-parse", "--verify", "-q", ref, check=False)
    span = f"{ref}..HEAD" if has_remote.returncode == 0 else "HEAD"
    out = _git(checkout, "rev-list", "--count", span, check=False).stdout.strip()
    return int(out) if out.isdigit() else None


def init_backup(
    paths: HubPaths,
    remote: str,
    checkout: Path | None = None,
    include: tuple[str, ...] = (),
) -> str:
    """Clone ``remote`` into the checkout, or start one pointing at it.

    Never creates the remote. An existing checkout is reused (its ``origin``
    is set to ``remote``).
    """
    if not remote.strip():
        raise ValueError("--remote is required (a private git remote you own)")
    target = (checkout or default_checkout(paths)).expanduser()
    if (target / ".git").exists():
        _git(target, "remote", "remove", "origin", check=False)
        _git(target, "remote", "add", "origin", remote)
        note = f"reusing {target}; origin set to the given remote"
    elif target.exists() and any(target.iterdir()):
        raise ValueError(f"{target} exists and is not a git checkout; pick --checkout")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(
            ["git", "clone", "-q", remote, str(target)],
            capture_output=True,
            text=True,
            check=False,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
            timeout=300,
        )
        if done.returncode == 0:
            note = f"cloned into {target}"
        else:
            target.mkdir(parents=True, exist_ok=True)
            _git(target, "init", "-q", "-b", "main")
            _git(target, "remote", "add", "origin", remote)
            reason = (done.stderr or "").strip().splitlines()
            note = (
                f"could not clone ({reason[-1] if reason else 'unknown error'}); "
                f"started an empty checkout at {target}. The remote is not "
                "created by workgraph: create it yourself before the first push"
            )
    old = load_config(paths)
    save_config(
        paths,
        BackupConfig(
            remote=remote,
            checkout=target,
            # --include adds to what an earlier init configured (never drops paths)
            include=tuple(dict.fromkeys((*(old.include if old else ()), *include))),
            exclude=old.exclude if old else (),
        ),
    )
    return note


# ---- run ----------------------------------------------------------------------
@dataclass
class RunResult:
    status: str  # pushed | committed-not-pushed | no-change | blocked | dry-run
    included: int = 0
    excluded: int = 0
    blocked: list[tuple[str, list[str]]] = field(default_factory=list)
    committed: bool = False
    pushed: bool = False
    error: str = ""
    files: list[str] = field(default_factory=list)


def _write_report(
    paths: HubPaths, ex: Export, blocked: list[tuple[str, list[str]]], target: str
) -> None:
    lines = [
        "# Hub backup report",
        "",
        f"Run: {clock.local().isoformat(timespec='seconds')}",
        f"Target: {target}",
        "",
        f"Included files: {len(ex.included)}. Left out: {len(ex.excluded)}. "
        f"Symlinks recorded, not copied: {len(ex.linked)}.",
        "",
    ]
    if blocked:
        lines += [
            "## BLOCKED: the secret scan found values that must not leave this "
            "machine. Nothing was committed.",
            "",
            "Fix: move the value into the Keychain or an env_from reference, "
            "or add the file to `exclude` in ~/.agents/backup.json.",
            "",
        ]
        lines += [f"- `{rel}`: {', '.join(hits)}" for rel, hits in blocked]
        lines.append("")
    lines += ["## Left out (stays on this machine)", ""]
    lines += [f"- `{rel}`: {why}" for rel, why in ex.excluded] or ["- none"]
    path = report_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, "\n".join(lines) + "\n")


def build_export(
    paths: HubPaths, rules: Filter, out: Path, config: BackupConfig | None
) -> tuple[Export, dict[str, Any]]:
    """Build ``out/home`` + manifest from the hub (``out`` is a scratch dir)."""
    ex = Export(paths, rules, out, exclude=config.exclude if config else ())
    (out / "home").mkdir(parents=True, exist_ok=True)
    ex.run(config.include if config else ())
    previous: dict[str, Any] = {}
    if config is not None:
        try:
            previous = json.loads((config.checkout / "manifest.json").read_text())
        except (OSError, ValueError):
            previous = {}
    manifest = build_manifest(ex, previous)
    write_text_atomic(out / "manifest.json", json.dumps(manifest, indent=2) + "\n")
    write_text_atomic(out / "README.md", README_TEXT)
    return ex, manifest


def run_backup(
    paths: HubPaths, *, push: bool = True, dry_run: bool = False
) -> RunResult:
    """Export, filter, rescan, commit on change, push. See the module doc."""
    rules = load_filter(paths)  # fail closed before anything else
    config = load_config(paths)
    if config is None and not dry_run:
        raise ValueError(
            "backup is not set up: run `workgraph agents backup init --remote URL`"
        )
    if config is not None and not dry_run and not (config.checkout / ".git").exists():
        raise ValueError(
            f"{config.checkout} is not a git checkout: run "
            "`workgraph agents backup init --remote URL` again"
        )
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    with open(paths.agents_dir / ".backup.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("another backup run is in progress") from exc
        with tempfile.TemporaryDirectory(prefix="wg-backup-") as tmp:
            stage = Path(tmp)
            ex, _ = build_export(paths, rules, stage, config)
            blocked = scan_tree(stage)
            target = config.remote if config else "(dry run)"
            _write_report(paths, ex, blocked, target)
            result = RunResult(
                status="blocked" if blocked else "dry-run",
                included=len(ex.included),
                excluded=len(ex.excluded),
                blocked=blocked,
                files=sorted(ex.included),
            )
            now = clock.local().isoformat(timespec="seconds")
            if dry_run:
                return result
            assert config is not None
            if blocked:
                _save_state(
                    paths,
                    last_run=now,
                    last_result="blocked",
                    blocked_files=len(blocked),
                )
                return result
            _replace_copy(stage, config.checkout)
        return _commit_and_push(paths, config, result, push=push, now=now)


def _replace_copy(stage: Path, checkout: Path) -> None:
    home = checkout / "home"
    if home.exists():
        shutil.rmtree(home)  # rebuilt every time, so deletions reach the backup
    shutil.copytree(stage / "home", home, symlinks=False)
    for name in ("manifest.json", "README.md"):
        shutil.copy2(stage / name, checkout / name)


def _commit_and_push(
    paths: HubPaths, config: BackupConfig, result: RunResult, *, push: bool, now: str
) -> RunResult:
    checkout = config.checkout
    try:
        _git(checkout, "add", "-A")
        changed = _git(checkout, "diff", "--cached", "--quiet", check=False).returncode
        if changed:
            names = _git(checkout, "diff", "--cached", "--name-only").stdout.split()
            stamp = clock.local().strftime("%Y-%m-%d %H:%M")
            _git(
                checkout,
                "commit",
                "-q",
                "-m",
                f"backup {stamp}: {len(names)} file(s) changed",
            )
            result.committed = True
    except RuntimeError as exc:
        _save_state(paths, last_run=now, last_result="git-error", last_error=str(exc))
        raise
    pending = unpushed_commits(checkout) or 0
    if push and pending:
        done = _git(
            checkout,
            "push",
            "-q",
            "origin",
            f"HEAD:{_branch(checkout)}",
            check=False,
            timeout=300,
        )
        if done.returncode == 0:
            _git(checkout, "fetch", "-q", "origin", check=False)
            result.pushed = True
        else:
            result.error = (done.stderr or done.stdout).strip()[:300]
    pending = unpushed_commits(checkout) or 0
    if result.pushed and not pending:
        result.status = "pushed"
    elif pending:
        result.status = "committed-not-pushed"
    else:
        result.status = "no-change"
    values: dict[str, Any] = {
        "last_run": now,
        "last_result": result.status,
        "files": result.included,
        "excluded": result.excluded,
        "unpushed": pending,
        "last_error": result.error,
        "blocked_files": 0,
    }
    if result.pushed:
        values["last_push"] = now
    if result.committed:
        values["last_commit"] = now
    _save_state(paths, **values)
    return result


# ---- status and health --------------------------------------------------------
def _age_hours(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return (clock.local() - then).total_seconds() / 3600


def backup_status(paths: HubPaths) -> dict[str, Any]:
    config = load_config(paths)
    state = load_state(paths)
    out: dict[str, Any] = {
        "configured": config is not None,
        "filter": filter_path(paths).is_file(),
        **state,
    }
    if config is not None:
        out["remote"] = config.remote
        out["checkout"] = str(config.checkout)
        if (config.checkout / ".git").exists():
            out["unpushed"] = unpushed_commits(config.checkout)
    return out


def backup_health(paths: HubPaths) -> list[str]:
    """Findings for the hub review: one line each, with the fix."""
    if load_config(paths) is None:
        return [
            "hub backup is not set up: `workgraph agents backup init --remote URL` "
            "(a private git remote you own)"
        ]
    out: list[str] = []
    if not filter_path(paths).is_file():
        out.append(
            f"backup filter {paths.display(filter_path(paths))} is missing, so "
            "backups refuse to run: create it (empty lists if nothing to filter)"
        )
    state = load_state(paths)
    age = _age_hours(state.get("last_run"))
    if age is None:
        out.append("hub backup never ran: `workgraph agents backup run`")
    elif age > 24:
        out.append(
            f"last hub backup ran {age:.0f} h ago: check the schedule "
            "(`workgraph agents backup schedule status`)"
        )
    result = state.get("last_result")
    if result == "blocked":
        out.append(
            f"last hub backup was BLOCKED by the secret scan "
            f"({state.get('blocked_files', '?')} file(s)): see "
            f"{paths.display(report_path(paths))}"
        )
    elif result == "git-error":
        out.append(f"last hub backup failed in git: {state.get('last_error', '')}")
    elif result == "committed-not-pushed" or state.get("unpushed"):
        out.append(
            f"{state.get('unpushed', '?')} backup commit(s) not pushed "
            f"({state.get('last_error') or 'push failed'}): "
            "check the remote and your git credentials, then "
            "`workgraph agents backup run`"
        )
    push_age = _age_hours(state.get("last_push"))
    if age is not None and (push_age is None or push_age > 24 * 7):
        when = "never" if push_age is None else f"{push_age / 24:.0f} days ago"
        out.append(f"last successful backup push: {when}")
    return out


# ---- restore ------------------------------------------------------------------
def deep_merge(base: Any, over: Any) -> Any:
    """Never removes what the machine has: dicts merge, lists gain items."""
    if isinstance(base, dict) and isinstance(over, dict):
        for key, value in over.items():
            base[key] = deep_merge(base[key], value) if key in base else value
        return base
    if isinstance(base, list) and isinstance(over, list):
        return base + [x for x in over if x not in base]
    return over


@dataclass(frozen=True, slots=True)
class RestoreStep:
    action: str  # create | merge | side-by-side | replace
    rel: str
    source: Path
    dest: Path


def plan_restore(paths: HubPaths, source: Path) -> list[RestoreStep]:
    home_src = source / "home"
    if not home_src.is_dir():
        raise ValueError(f"{source} has no home/ folder; is it a backup checkout?")
    home = paths.home.resolve()
    steps: list[RestoreStep] = []
    for path in sorted(home_src.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(home_src)
        if never(str(rel)) or ".." in rel.parts:
            continue
        dest = paths.home / rel
        try:
            dest.resolve().relative_to(home)
        except ValueError:
            continue
        if not dest.exists():
            action = "create"
        elif dest.read_bytes() == path.read_bytes():
            continue
        elif path.suffix == ".json":
            action = "merge"
        elif path.suffix == ".md":
            action = "side-by-side"
        else:
            action = "replace"
        steps.append(RestoreStep(action, str(rel), path, dest))
    return steps


def apply_restore(paths: HubPaths, steps: list[RestoreStep]) -> SyncContext:
    ctx = SyncContext(paths)
    for step in steps:
        step.dest.parent.mkdir(parents=True, exist_ok=True)
        if step.action == "merge":
            try:
                merged = deep_merge(
                    json.loads(step.dest.read_text("utf-8")),
                    json.loads(step.source.read_text("utf-8")),
                )
            except ValueError:
                ctx.backup(step.dest)
                shutil.copy2(step.source, step.dest)
                continue
            ctx.write_text(step.dest, json.dumps(merged, indent=2) + "\n")
        elif step.action == "side-by-side":
            side = step.dest.with_name(step.dest.name + ".restored")
            ctx.backup(side)
            shutil.copy2(step.source, side)
        else:
            ctx.backup(step.dest)
            shutil.copy2(step.source, step.dest)
    for sub in ("skills", "lessons", "todo", "memory", "pending", "worklog"):
        (paths.agents_dir / sub).mkdir(parents=True, exist_ok=True)
    return ctx


def _secret_references(paths: HubPaths) -> list[str]:
    try:
        data = json.loads(paths.registry.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    servers = data.get("servers", data) if isinstance(data, dict) else {}
    refs: set[str] = set()
    for server in servers.values() if isinstance(servers, dict) else ():
        env_from = server.get("env_from") if isinstance(server, dict) else None
        for spec in (env_from or {}).values():
            ref = spec.get("from") if isinstance(spec, dict) else spec
            if isinstance(ref, str):
                refs.add(ref.split("/")[0] if ref.startswith("cmd:") else ref)
    return sorted(refs)


def restore_checklist(paths: HubPaths, source: Path, ctx: SyncContext) -> list[str]:
    try:
        manifest = json.loads((source / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError):
        manifest = {}
    left = manifest.get("left_out") or {}
    installer = left.get("installer_owned_skills") or []
    by_owner: dict[str, list[str]] = {}
    for item in installer:
        label = item.get("skill", "?")
        if item.get("version"):
            label += f" ({item['version'][:12]})"
        by_owner.setdefault(item.get("owner", "?"), []).append(label)
    packages = left.get("node_packages") or {}
    version = (manifest.get("versions") or {}).get("workgraph") or "?"
    refs = _secret_references(paths)
    lines = [
        f"Files touched were backed up to {paths.display(ctx.backup_root)} "
        f"(undo: `workgraph agents restore {ctx.stamp}`).",
        "Next steps, in this order:",
        f"  1. workgraph {version} is installed (`workgraph --version`)",
        "  2. filter: write ~/.agents/backup-filter.json BEFORE the next backup",
    ]
    lines.append(
        "  3. installer-owned skills: "
        + (
            "; ".join(f"{o}: {', '.join(s)}" for o, s in sorted(by_owner.items()))
            or "none"
        )
    )
    lines.append(
        "  4. MCP node packages: "
        + (
            "cd ~/.mcp/node && npm install --ignore-scripts "
            + " ".join(f"{n}@{v}" for n, v in sorted(packages.items()))
            if packages
            else "none"
        )
    )
    lines += [
        "  5. secrets to re-enter (Keychain items, providers): "
        + (", ".join(refs) or "none referenced by the registry"),
        "  6. linked skills to re-clone: "
        + (", ".join(left.get("linked_skills") or []) or "none"),
        "  7. wire up: workgraph agents init && workgraph agents autosync install",
        "  8. schedule: workgraph agents backup schedule install",
        "  9. review every *.restored file next to its original",
    ]
    return lines


# ---- schedule -----------------------------------------------------------------
def schedule_argv() -> list[str]:
    from workgraph.daemon import resolve_workgraph_executable

    return [*resolve_workgraph_executable(), "agents", "backup", "run", "--quiet"]


def render_schedule_plist(paths: HubPaths, log_dir: Path) -> str:
    from workgraph.agents.autosync import autosync_path_env
    from workgraph.daemon import render_plist

    return render_plist(
        program_argv=schedule_argv(),
        stdout_path=log_dir / "agents-backup.out.log",
        stderr_path=log_dir / "agents-backup.err.log",
        workdir=paths.home,
        label=BACKUP_LABEL,
        keep_alive=False,
        run_at_load=True,
        start_calendar_minute=BACKUP_MINUTE,
        environment={"PATH": autosync_path_env(paths.home)},
    )


def install_schedule(paths: HubPaths, *, load: bool = True) -> Path:
    from workgraph.daemon import _launchctl_bootout, _launchctl_bootstrap, plist_path
    from workgraph.platform import get_platform

    plat = get_platform()
    if plat.name != "darwin":
        raise RuntimeError(f"backup schedule is macOS-only (this is {plat.name!r})")
    log_dir = plat.default_paths().log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    dest = plist_path(paths.home, label=BACKUP_LABEL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest, render_schedule_plist(paths, log_dir))
    if load:
        _launchctl_bootout(label=BACKUP_LABEL)
        _launchctl_bootstrap(dest, label=BACKUP_LABEL)
    return dest


def uninstall_schedule(paths: HubPaths, *, unload: bool = True) -> bool:
    from workgraph.daemon import _launchctl_bootout, plist_path

    dest = plist_path(paths.home, label=BACKUP_LABEL)
    if unload:
        _launchctl_bootout(label=BACKUP_LABEL)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def schedule_status(paths: HubPaths) -> dict[str, bool]:
    from workgraph.daemon import launch_agent_loaded, plist_path

    return {
        "installed": plist_path(paths.home, label=BACKUP_LABEL).is_file(),
        "loaded": launch_agent_loaded(label=BACKUP_LABEL),
    }


# ---- retention ----------------------------------------------------------------
# A timestamp inside a backup entry name: 20261108-155549[-420087],
# 20261107212413, or a 10-digit epoch (1794071649).
_STAMP_RE = re.compile(r"(?<![0-9])(?:(\d{8})-?(\d{6})(?:-\d{6})?|(1\d{9}))(?![0-9])")


@dataclass(frozen=True, slots=True)
class BackupEntry:
    path: Path
    kind: str
    when: float


def parse_entry(path: Path) -> BackupEntry | None:
    """Kind (name before the timestamp) and time; None when there is no stamp."""
    match = _STAMP_RE.search(path.name)
    if match is None:
        return None
    if match.group(3):
        when = float(match.group(3))
    else:
        try:
            when = clock.strptime_local(
                match.group(1) + match.group(2), "%Y%m%d%H%M%S"
            ).timestamp()
        except ValueError:
            return None
    kind = path.name[: match.start()].rstrip(".-_") or "sync"
    return BackupEntry(path, kind, when)


def prune_plan(
    paths: HubPaths,
    *,
    keep: int = DEFAULT_KEEP,
    days: float = DEFAULT_DAYS,
    now: float | None = None,
) -> tuple[list[BackupEntry], list[BackupEntry]]:
    """``(keep, delete)``: newest ``keep`` per kind and anything newer than
    ``days`` stay. Entries without a timestamp are never deleted."""
    root = paths.backups_dir
    if not root.is_dir():
        return [], []
    cutoff = (now if now is not None else time.time()) - days * 86400
    groups: dict[str, list[BackupEntry]] = {}
    for path in root.iterdir():
        entry = parse_entry(path)
        if entry is not None:
            groups.setdefault(entry.kind, []).append(entry)
    kept: list[BackupEntry] = []
    delete: list[BackupEntry] = []
    for entries in groups.values():
        entries.sort(key=lambda e: e.when, reverse=True)
        for i, entry in enumerate(entries):
            (kept if i < keep or entry.when >= cutoff else delete).append(entry)
    delete.sort(key=lambda e: (e.kind, e.when))
    return kept, delete


def apply_prune(entries: list[BackupEntry]) -> int:
    for entry in entries:
        if entry.path.is_dir() and not entry.path.is_symlink():
            shutil.rmtree(entry.path)
        else:
            entry.path.unlink(missing_ok=True)
    return len(entries)


# ---- CLI ----------------------------------------------------------------------
def add_backup_parser(
    asub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    backup = asub.add_parser(
        "backup", help="Back up the hub's portable core to your private git remote"
    )
    bsub = backup.add_subparsers(dest="backup_command", required=True)
    init = bsub.add_parser("init", help="Clone or start the local backup checkout")
    init.add_argument("--remote", required=True, help="Private git remote you own")
    init.add_argument("--checkout", type=Path, help="Default: ~/.agents-backup")
    init.add_argument(
        "--include",
        action="append",
        default=[],
        help="Extra path under $HOME to back up (repeatable), e.g. .mcp/lib",
    )
    run = bsub.add_parser("run", help="Export, filter, scan, commit on change, push")
    run.add_argument("--no-push", action="store_true", help="Commit only")
    run.add_argument(
        "--dry-run", action="store_true", help="Build and scan; write no checkout"
    )
    run.add_argument("--quiet", action="store_true", help="Print only problems")
    bsub.add_parser("status", help="Last run, last push, blocked files")
    check = bsub.add_parser(
        "check",
        help="Show what a backup run would do with these files (writes nothing)",
    )
    check.add_argument("targets", nargs="+", type=Path, metavar="PATH")
    check.add_argument("--json", action="store_true", help="Print JSON")
    restore = bsub.add_parser("restore", help="Restore a backup (dry run by default)")
    restore.add_argument("--from", dest="source", type=Path, help="Backup checkout")
    restore.add_argument("--apply", action="store_true", help="Write the changes")
    schedule = bsub.add_parser(
        "schedule", help="LaunchAgent: hourly, after wake and at login (macOS)"
    )
    schedule.add_argument("action", choices=["install", "uninstall", "status"])
    schedule.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="Print the command and plist instead of installing",
    )
    prune = bsub.add_parser("prune", help="Retention for ~/.mcp/backups (dry run)")
    prune.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    prune.add_argument("--days", type=float, default=DEFAULT_DAYS)
    prune.add_argument("--yes", action="store_true", help="Delete the listed entries")


def cmd_backup(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.backup_command
    try:
        if command == "init":
            include = tuple(getattr(args, "include", None) or ())
            print(init_backup(paths, args.remote, args.checkout, include))
            print("next: `workgraph agents backup run --dry-run`")
            return 0
        if command == "run":
            return _cmd_run(args, paths)
        if command == "status":
            print(json.dumps(backup_status(paths), indent=2, sort_keys=True))
            for line in backup_health(paths):
                print(f"! {line}")
            return 0
        if command == "restore":
            return _cmd_restore(args, paths)
        if command == "check":
            return _cmd_check(args, paths)
        if command == "schedule":
            return _cmd_schedule(args, paths)
        return _cmd_prune(args, paths)
    except FilterMissingError as exc:
        print(f"agents backup: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"agents backup {command}: {exc}", file=sys.stderr)
        return 1


def _cmd_check(args: argparse.Namespace, paths: HubPaths) -> int:
    """Exit 0 when every file would be kept as is, 3 when any is filtered or
    blocked, so agents can run it before adding a path to ``--include``."""
    results = check_paths(paths, list(args.targets))
    if args.json:
        print(json.dumps([r.to_json() for r in results], indent=2))
    else:
        for r in results:
            print(f"{r.verdict:<14} {r.path}")
            for hit in r.hits:
                print(f"    {hit}")
    return 0 if all(r.verdict == "kept" for r in results) else 3


def _cmd_run(args: argparse.Namespace, paths: HubPaths) -> int:
    result = run_backup(paths, push=not args.no_push, dry_run=args.dry_run)
    report = paths.display(report_path(paths))
    if result.blocked:
        print(
            f"agents backup: BLOCKED, nothing committed: {len(result.blocked)} "
            f"file(s) hold secret values. See {report}",
            file=sys.stderr,
        )
        from workgraph import featurelog

        # the secret scan's answer (a gate, like pre-commit), not a failure
        featurelog.verdict(
            f"agents backup: BLOCKED, {len(result.blocked)} file(s) hold secrets"
        )
        return 2
    if result.status == "dry-run":
        for rel in result.files:
            print(f"  + ~/{rel}")
        print(
            f"dry run: {result.included} file(s) would be backed up, "
            f"{result.excluded} left out (see {report})"
        )
        return 0
    if result.status == "committed-not-pushed" and not args.no_push:
        print(
            f"agents backup: committed locally, push failed: {result.error}",
            file=sys.stderr,
        )
        return _push_failed_exit(paths, str(result.error or ""))
    if not args.quiet:
        print(
            f"backup: {result.included} file(s), "
            f"{'changes committed' if result.committed else 'no changes'}, "
            f"{result.status}"
        )
    return 0


def _push_failed_exit(paths: HubPaths, error: str) -> int:
    """1, or 75 (``featurelog.LATER_EXIT``: run again later) when the push
    failed for want of the network: the commit is kept and the next run
    pushes it (05:42 on 2026-12-15, github.com did not resolve)."""
    from workgraph import featurelog
    from workgraph.agents.schedule import remedies

    try:
        found = remedies.match(paths, error)
    except ValueError:
        return 1
    return featurelog.LATER_EXIT if found and found.name == "network" else 1


def _cmd_restore(args: argparse.Namespace, paths: HubPaths) -> int:
    source = args.source
    if source is None:
        config = load_config(paths)
        if config is None:
            raise ValueError("no backup configured; pass --from PATH")
        source = config.checkout
    source = source.expanduser().resolve()
    steps = plan_restore(paths, source)
    for step in steps:
        print(f"{step.action:<13} ~/{step.rel}")
    print(
        f"\n{len(steps)} change(s). "
        + ("Applying." if args.apply else "Dry run: add --apply to write them.")
    )
    if not args.apply:
        return 0
    ctx = apply_restore(paths, steps)
    for line in restore_checklist(paths, source, ctx):
        print(line)
    return 0


def _cmd_schedule(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.action == "status":
        print(json.dumps(schedule_status(paths), indent=2))
        return 0
    if args.print_only:
        verb = "install" if args.action == "install" else "uninstall"
        print(f"workgraph agents backup schedule {verb}")
        if args.action == "install":
            print(
                f"# runs hourly, after wake and at login: {' '.join(schedule_argv())}"
            )
        return 0
    if args.action == "install":
        dest = install_schedule(paths)
        print(
            f"installed {BACKUP_LABEL} ({paths.display(dest)}): "
            "hourly, after wake and at login"
        )
        return 0
    removed = uninstall_schedule(paths)
    print(f"{'removed' if removed else 'not installed:'} {BACKUP_LABEL}")
    return 0


def _cmd_prune(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.keep < 1:
        raise ValueError("--keep must be at least 1")
    kept, delete = prune_plan(paths, keep=args.keep, days=args.days)
    for entry in delete:
        print(f"delete  {paths.display(entry.path)}")
    print(
        f"{len(delete)} to delete, {len(kept)} kept "
        f"(newest {args.keep} per kind, and anything newer than {args.days:g} days)"
    )
    if delete and not args.yes:
        print("Dry run: add --yes to delete them.")
        return 0
    if delete:
        apply_prune(delete)
        print(f"deleted {len(delete)}")
    return 0


def copy_skill(src: Path, dest: Path) -> list[str]:
    """Copy one skill; return secret hits (then nothing is copied)."""
    files = []
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in SKIP_PARTS for part in rel.parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.endswith(SKIP_SUFFIXES):
            continue
        hits = scan_file(path)
        if hits:
            return [f"{rel}: {', '.join(hits)}"]
        files.append(rel)
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, target)
    return []
