# SPDX-License-Identifier: Apache-2.0
"""Index trust: is each repo's index there, fresh and complete? (ADR-0051)

``workgraph repos health [REPO…]`` answers, per repo or worktree, without the
developer forcing a reindex to find out:

- CodeGraph index state (``ok`` / ``broken`` folder without a database /
  ``missing``, ADR-0046) and freshness against HEAD (the same probe MCP answers
  use, ``mcp/freshness.probe_freshness``);
- Graphify graph size (nodes, bytes) against the HTML view's node limit;
- the newest failure cause recorded for the repo (``jobs/failures``);
- **coverage gaps**: files of a language whose optional extractor is not
  installed — they add nothing to the graph, silently. Each gap names the
  exact pinned install command.

``workgraph graphify-ignore suggest REPO [--write]`` proposes ignore lines for
tracked data and binary files, which only add noise to a code graph.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from workgraph.plugins.codegraph import index_state
from workgraph.state import write_text_atomic

GRAPH_HTML_NODE_LIMIT = 5000  # graphify's aggregated-view threshold
MAX_GRAPH_PARSE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Extractor:
    """An optional parser a tool needs for some file types."""

    language: str
    suffixes: tuple[str, ...]
    tool: str  # command on PATH
    package: str  # installable distribution
    extra: str  # package extra that pulls the parser in
    module: str  # importable module that proves it is installed


# Verified: graphify skips .sql without tree_sitter_sql (graphifyy[sql]).
# Add rows as other extras are verified; a guessed row would send users to
# install something that does not help.
EXTRACTORS: tuple[Extractor, ...] = (
    Extractor("SQL", (".sql",), "graphify", "graphifyy", "sql", "tree_sitter_sql"),
)

DATA_SUFFIXES = frozenset(
    {
        ".csv", ".tsv", ".parquet", ".avro", ".orc", ".xlsx", ".xls", ".db",
        ".sqlite", ".sqlite3", ".jar", ".war", ".zip", ".tar", ".gz", ".tgz",
        ".7z", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".mp4",
        ".mov", ".woff", ".woff2", ".ttf", ".class", ".so", ".dylib", ".dll",
        ".p12", ".jks", ".keystore", ".bin", ".dat", ".alias",
    }
)  # fmt: skip


@dataclass
class RepoHealth:
    path: Path
    codegraph: str
    stale: bool | None = None
    freshness: str = ""
    graph_nodes: int | None = None
    graph_bytes: int = 0
    last_failure: str = ""
    coverage_gaps: list[str] = field(default_factory=list)

    @property
    def problems(self) -> list[str]:
        out = []
        if self.codegraph != "ok":
            out.append(f"codegraph index {self.codegraph}")
        if self.stale:
            out.append(f"stale: {self.freshness}")
        if self.last_failure:
            out.append(f"last failure: {self.last_failure}")
        out.extend(self.coverage_gaps)
        return out

    @property
    def notes(self) -> list[str]:
        """Worth knowing, not a fault."""
        if self.graph_nodes and self.graph_nodes > GRAPH_HTML_NODE_LIMIT:
            return [
                f"graph has {self.graph_nodes} nodes; graph.html shows an aggregated "
                f"view above {GRAPH_HTML_NODE_LIMIT} (queries are unaffected)"
            ]
        return []


# ---- tools -------------------------------------------------------------------------
def tool_version(tool: str) -> str | None:
    """``<tool> --version``'s last version-looking token, or None."""
    exe = shutil.which(tool)
    if exe is None:
        return None
    try:
        done = subprocess.run(
            [exe, "--version"], capture_output=True, text=True, timeout=20, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.findall(r"\d+\.\d+(?:\.\d+)?", done.stdout + done.stderr)
    return found[-1] if found else None


def tool_python(tool: str) -> Path | None:
    """The interpreter of a Python console script on PATH (its shebang)."""
    exe = shutil.which(tool)
    if exe is None:
        return None
    try:
        with open(exe, "rb") as handle:  # open() follows the symlink
            first = handle.readline(300).decode("utf-8", "replace").strip()
    except OSError:
        return None
    if not first.startswith("#!"):
        return None
    candidate = Path(first[2:].split()[0])
    return candidate if candidate.name.startswith("python") else None


def module_available(python: Path, module: str) -> bool:
    code = (
        "import importlib.util, sys; "
        f"sys.exit(0 if importlib.util.find_spec({module!r}) else 1)"
    )
    try:
        return (
            subprocess.run(
                [str(python), "-c", code], timeout=30, check=False
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def missing_extractors() -> list[Extractor]:
    """Extractors whose tool is installed but whose parser module is not."""
    out = []
    for ext in EXTRACTORS:
        python = tool_python(ext.tool)
        if python is not None and not module_available(python, ext.module):
            out.append(ext)
    return out


def install_command(ext: Extractor) -> str:
    version = tool_version(ext.tool)
    pin = f"=={version}" if version else ""
    return f'uv tool install --force "{ext.package}[{ext.extra}]{pin}"'


# ---- repos -------------------------------------------------------------------------
def tracked_files(repo: Path) -> list[str]:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "-z"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [p for p in done.stdout.split("\0") if p] if done.returncode == 0 else []


def graph_stats(repo: Path) -> tuple[int | None, int]:
    graph = repo / "graphify-out" / "graph.json"
    if not graph.is_file():
        return None, 0
    size = graph.stat().st_size
    if size > MAX_GRAPH_PARSE_BYTES:
        return None, size
    try:
        data = json.loads(graph.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, size
    nodes = data.get("nodes") if isinstance(data, dict) else None
    return (len(nodes) if isinstance(nodes, list) else None), size


def coverage_gaps(files: list[str], missing: list[Extractor]) -> list[str]:
    counts = Counter(Path(f).suffix.lower() for f in files)
    out = []
    for ext in missing:
        n = sum(counts[s] for s in ext.suffixes)
        if n:
            out.append(
                f"{n} {ext.language} file(s) add nothing to the {ext.tool} graph: "
                f"its parser is not installed -> {install_command(ext)}"
            )
    return out


def repo_health(
    repo: Path,
    *,
    missing: list[Extractor] | None = None,
    last_failure: str = "",
    probe: bool = True,
) -> RepoHealth:
    from workgraph.graph.freshness import probe_freshness

    health = RepoHealth(path=repo, codegraph=index_state(repo))
    if probe:
        fresh = probe_freshness(repo)
        health.stale, health.freshness = fresh.stale, fresh.detail
    health.graph_nodes, health.graph_bytes = graph_stats(repo)
    health.last_failure = last_failure
    if missing:
        health.coverage_gaps = coverage_gaps(tracked_files(repo), missing)
    return health


# ---- .graphifyignore suggestions -----------------------------------------------------
def _ignored_patterns(repo: Path) -> set[str]:
    path = repo / ".graphifyignore"
    if not path.is_file():
        return set()
    return {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }


def suggest_ignores(repo: Path) -> list[tuple[str, int]]:
    """``(pattern, tracked file count)`` for data/binary suffixes not ignored."""
    existing = _ignored_patterns(repo)
    counts = Counter(
        Path(f).suffix.lower()
        for f in tracked_files(repo)
        if Path(f).suffix.lower() in DATA_SUFFIXES
    )
    return sorted(
        (
            (f"*{suffix}", n)
            for suffix, n in counts.items()
            if f"*{suffix}" not in existing
        ),
        key=lambda item: (-item[1], item[0]),
    )


def write_ignores(repo: Path, patterns: list[str]) -> Path:
    """Append patterns to ``.graphifyignore``.

    Append-only (existing lines are never changed), so no backup file is left
    in the repo — a stray ``.bak`` is exactly the clutter this tool reports.
    """
    path = repo / ".graphifyignore"
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    block = "\n# data and binary files (workgraph graphify-ignore suggest)\n"
    block += "".join(f"{p}\n" for p in patterns)
    write_text_atomic(path, old.rstrip("\n") + ("\n" if old else "") + block)
    return path
