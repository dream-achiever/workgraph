# SPDX-License-Identifier: Apache-2.0
"""Search over the hub's own knowledge (plan v3 E7, ADR-0067).

``workgraph agents search QUERY`` and the MCP tool ``workgraph_search`` with
``corpus="hub"`` scan the hub's skills, memory, guides and lessons, plus the
folders the user declares in ``~/.agents/search.json``::

    {"folders": ["~/notes/postmortems", "~/notes/runbooks"]}

The search is lexical: each markdown file is cut into sections at its
headings, and a section scores one point per distinct query term it contains
(plus a small bonus for repeated hits and for terms in the heading). No model
and no embeddings (VISION principle 4). Every hit names the file and the
section heading and is a lead to open and cite, never evidence. Provenance:
``source=local_scan`` (ADR-0030).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

TEXT_SUFFIXES = (".md", ".markdown", ".txt")
MAX_FILE_BYTES = 1_048_576
DEFAULT_LIMIT = 10
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv"})


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "search.json"


def user_folders(paths: HubPaths) -> list[Path]:
    """Folders declared in ``~/.agents/search.json`` (a broken file is ignored)."""
    try:
        raw = json.loads(config_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    folders = raw.get("folders") if isinstance(raw, dict) else None
    out: list[Path] = []
    for item in folders if isinstance(folders, list) else []:
        if isinstance(item, str) and item.strip():
            text = item.strip()
            if text == "~" or text.startswith("~/"):
                text = str(paths.home / text[2:]) if text != "~" else str(paths.home)
            out.append(Path(text))
    return out


def corpus_roots(paths: HubPaths) -> list[tuple[str, Path]]:
    """``(kind, folder)`` for every place the hub corpus covers."""
    roots = [
        ("skill", paths.skills_dir),
        ("memory", paths.agents_dir / "memory"),
        ("guide", paths.agents_dir / "guides"),
    ]
    roots += [("folder", p) for p in user_folders(paths)]
    return roots


@dataclass(frozen=True, slots=True)
class Section:
    kind: str
    file: Path
    heading: str
    line: int  # 1-based line of the heading (or 1)
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Hit:
    kind: str
    file: str
    section: str
    line: int
    score: float
    snippet: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def split_sections(kind: str, path: Path, text: str) -> list[Section]:
    """Cut markdown at headings outside code fences."""
    sections: list[Section] = []
    heading, start = path.stem, 1
    buf: list[str] = []
    in_fence = False
    for no, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match:
            if buf:
                sections.append(Section(kind, path, heading, start, tuple(buf)))
            heading, start, buf = match.group(2), no, [line]
        else:
            buf.append(line)
    if buf:
        sections.append(Section(kind, path, heading, start, tuple(buf)))
    return sections


def _walk(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        return
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name in _SKIP_DIRS or entry.name.startswith("."):
                continue
            if entry.is_dir():
                stack.append(entry)
            elif entry.suffix.lower() in TEXT_SUFFIXES:
                yield entry


def iter_sections(paths: HubPaths) -> Iterator[Section]:
    seen: set[Path] = set()
    for kind, root in corpus_roots(paths):
        for file in _walk(root):
            try:
                real = file.resolve()
                if real in seen or file.stat().st_size > MAX_FILE_BYTES:
                    continue
                seen.add(real)
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            yield from split_sections(kind, file, text)
    yield from _lesson_sections(paths)


def _lesson_sections(paths: HubPaths) -> Iterator[Section]:
    ledger = paths.agents_dir / "lessons" / "ledger.json"
    try:
        data = json.loads(ledger.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    lessons = data.get("lessons") if isinstance(data, dict) else None
    for lid, row in (lessons or {}).items() if isinstance(lessons, dict) else []:
        if not isinstance(row, dict):
            continue
        heading = (
            f"lesson {lid} ({row.get('component', '?')}, {row.get('status', '?')})"
        )
        body = (f"mistake: {row.get('mistake', '')}", f"fix: {row.get('fix', '')}")
        yield Section("lesson", ledger, heading, 1, body)


def terms_of(query: str) -> list[str]:
    seen: list[str] = []
    for term in re.findall(r"[\w./:-]+", query.lower()):
        if len(term) > 1 and term not in seen:
            seen.append(term)
    return seen


def _score(section: Section, terms: list[str]) -> tuple[float, int, str]:
    text = "\n".join(section.lines).lower()
    head = section.heading.lower()
    present = [t for t in terms if t in text or t in head]
    if not present:
        return 0.0, 0, ""
    score = float(len(present))
    score += 0.5 * sum(1 for t in present if t in head)
    score += min(1.0, 0.05 * sum(text.count(t) for t in present))
    best_no, best_line, best_n = section.line, "", 0
    for offset, line in enumerate(section.lines):
        low = line.lower()
        n = sum(1 for t in present if t in low)
        if n > best_n:
            best_no, best_line, best_n = section.line + offset, line.strip(), n
    return score, best_no, best_line


def search(
    paths: HubPaths,
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
    kinds: set[str] | None = None,
) -> list[Hit]:
    """Top ``limit`` sections for ``query`` (every term counts once)."""
    terms = terms_of(query)
    if not terms:
        raise ValueError("query must contain at least one word")
    hits: list[Hit] = []
    for section in iter_sections(paths):
        if kinds and section.kind not in kinds:
            continue
        score, line, snippet = _score(section, terms)
        if score <= 0:
            continue
        hits.append(
            Hit(
                kind=section.kind,
                file=paths.display(section.file),
                section=section.heading,
                line=line,
                score=round(score, 2),
                snippet=snippet[:200],
            )
        )
    hits.sort(key=lambda h: (-h.score, h.file, h.line))
    return hits[: max(1, limit)]


def format_hits(query: str, hits: list[Hit]) -> str:
    out = [
        f"workgraph_search corpus=hub query={query!r} hits={len(hits)} "
        "source=local_scan (a lead to open and cite, never evidence)"
    ]
    if not hits:
        out.append("(no section matched)")
    for hit in hits:
        out.append(
            f"{hit.file}:{hit.line}  [{hit.kind}] § {hit.section}  ({hit.score})"
        )
        if hit.snippet:
            out.append(f"    {hit.snippet}")
    return "\n".join(out)


# ---- CLI: workgraph agents search ----------------------------------------------------
def add_search_parser(asub: Any) -> None:
    p = asub.add_parser(
        "search", help="Search the hub's skills, memory, guides, lessons and folders"
    )
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    p.add_argument(
        "--kind",
        action="append",
        choices=["skill", "memory", "guide", "lesson", "folder"],
        help="only these kinds (repeatable)",
    )
    p.add_argument(
        "--corpus", choices=["hub"], default="hub", help="only 'hub' for now"
    )
    p.add_argument("--json", action="store_true")


def cmd_search(args: Any, paths: HubPaths) -> int:
    query = " ".join(args.query)
    hits = search(paths, query, limit=args.limit, kinds=set(args.kind or []) or None)
    if args.json:
        print(json.dumps({"query": query, "source": "local_scan",
                          "hits": [h.to_json() for h in hits]}, indent=2))  # fmt: skip
    else:
        print(format_hits(query, hits))
    return 0 if hits else 1
