# SPDX-License-Identifier: Apache-2.0
"""Discover outbound HTTP routes via CodeGraph CLI (ADR-0023)."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from workgraph.graph.openapi_paths import OpenApiRoute
from workgraph.log import get_logger
from workgraph.plugins.resolve import ToolNotFoundError, resolve_tool_binary

logger = get_logger(__name__)

_REQUEST_LINE = re.compile(r'@RequestLine\(\s*"([A-Za-z]+)(?:\s+([^"]*))?"\s*\)')
_SPRING_MAP = re.compile(
    r'@(Get|Post|Put|Delete|Patch)Mapping\(\s*(?:value\s*=\s*)?"([^"]*)"\s*\)'
)
_SPRING_MAP_PATH_ONLY = re.compile(
    r"@(Get|Post|Put|Delete|Patch)Mapping\(\s*(?:value\s*=\s*)?\'([^\']*)\'\s*\)"
)
_LINE_PREFIX = re.compile(r"^(\d+)\t(.*)$")

_IMPORT_QUERIES = (
    "RequestLine",
    "GetMapping",
    "PostMapping",
    "PutMapping",
    "DeleteMapping",
    "PatchMapping",
)


@dataclass(frozen=True, slots=True)
class CallSiteRoute:
    """Outbound route discovered from CodeGraph-returned source."""

    method: str
    path: str
    file_path: str
    line: int
    symbol: str
    callers: tuple[str, ...]


class CodeGraphRunner(Protocol):
    """Runnable CodeGraph CLI (real subprocess or test fake)."""

    def run(
        self, argv: Sequence[str], *, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        """Execute ``argv``; return completed process with text streams."""


@dataclass
class SubprocessCodeGraphRunner:
    """Default CodeGraph runner."""

    def run(
        self, argv: Sequence[str], *, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )


@dataclass
class CodeGraphRouteClient:
    """Thin CLI client for ADR-0023 call-site discovery."""

    binary: Path
    runner: CodeGraphRunner
    timeout_seconds: float = 60.0

    @classmethod
    def create(
        cls,
        *,
        binary_override: Path | None = None,
        runner: CodeGraphRunner | None = None,
        timeout_seconds: float = 60.0,
    ) -> CodeGraphRouteClient:
        binary = resolve_tool_binary("codegraph", binary_override)
        return cls(
            binary=binary,
            runner=runner or SubprocessCodeGraphRunner(),
            timeout_seconds=timeout_seconds,
        )

    def discover_call_sites(self, repo_path: Path) -> list[CallSiteRoute]:
        """Find Feign/Spring route annotations via CodeGraph, with a
        wildcard-import fallback (ADR-0034) for files the import-node
        query misses."""
        root = repo_path.expanduser().resolve()
        if not (root / ".codegraph").is_dir():
            raise FileNotFoundError(f"no .codegraph index under {root}")

        files = self._candidate_files(root)
        routes: list[CallSiteRoute] = []
        seen: set[tuple[str, int, str, str]] = set()
        for rel in files:
            text = self._file_source(root, rel)
            if not text:
                continue
            self._collect_routes(root, rel, text, routes, seen)

        fallback_files = sorted(set(self._wildcard_candidate_files(root)) - set(files))
        for rel in fallback_files:
            text = self._read_file_direct(root, rel)
            if not text:
                continue
            self._collect_routes(root, rel, text, routes, seen)

        return routes

    def _collect_routes(
        self,
        root: Path,
        rel: str,
        text: str,
        routes: list[CallSiteRoute],
        seen: set[tuple[str, int, str, str]],
    ) -> None:
        allow_spring = _allows_spring_mapping(rel, text)
        for route in _parse_routes_from_codegraph_text(
            text, rel, allow_spring=allow_spring
        ):
            key = (route.file_path, route.line, route.method, route.path)
            if key in seen:
                continue
            seen.add(key)
            callers = self._callers(root, route.symbol)
            routes.append(
                CallSiteRoute(
                    method=route.method,
                    path=route.path,
                    file_path=route.file_path,
                    line=route.line,
                    symbol=route.symbol,
                    callers=tuple(callers),
                )
            )

    def discover_provider_routes(self, repo_path: Path) -> list[OpenApiRoute]:
        """Find provider routes via CodeGraph's native ``route`` node kind
        (R40).

        Replaces R39's import-query + regex approach: ``route`` nodes are
        resolved by CodeGraph directly, independent of import style (fixes
        R40's wildcard-import blind spot) and already include class-level
        `@RequestMapping` base-path prefixing (a second accuracy gap found
        alongside R40 — see Investigation 046). No local source-text
        parsing is needed for this path.
        """
        root = repo_path.expanduser().resolve()
        if not (root / ".codegraph").is_dir():
            raise FileNotFoundError(f"no .codegraph index under {root}")

        raw = self._run(
            ["query", "", "-p", str(root), "-k", "route", "-l", "500", "-j"]
        )
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []

        routes: list[OpenApiRoute] = []
        seen: set[tuple[str, int, str, str]] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            node = item.get("node")
            if not isinstance(node, dict):
                continue
            name = node.get("name")
            file_path = node.get("filePath")
            line = node.get("startLine")
            if not isinstance(name, str):
                continue
            if not isinstance(file_path, str):
                continue
            if not isinstance(line, int):
                continue
            method, _, path = name.partition(" ")
            method = method.lower()
            path = path.strip()
            if not method or not path:
                continue
            key = (file_path, line, method, path)
            if key in seen:
                continue
            seen.add(key)
            routes.append(
                OpenApiRoute(
                    path_template=path,
                    method=method,
                    file_path=file_path,
                    line=line,
                )
            )
        return routes

    def _candidate_files(self, root: Path) -> list[str]:
        found: set[str] = set()
        for q in _IMPORT_QUERIES:
            raw = self._run(["query", q, "-p", str(root), "-l", "50", "-j"])
            if raw is None:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, list):
                continue
            for item in data:
                if not isinstance(item, dict):
                    continue
                node = item.get("node")
                if not isinstance(node, dict):
                    continue
                fp = node.get("filePath")
                if isinstance(fp, str) and fp.endswith(".java"):
                    found.add(fp)
        return sorted(found)

    def _wildcard_candidate_files(self, root: Path) -> list[str]:
        """ADR-0034 fallback: CodeGraph's own file-listing query, which
        (unlike `_candidate_files`'s import-node query) is independent of
        import style. Used only to find confirmed misses; never a
        substitute for `_candidate_files`'s own result."""
        raw = self._run(["files", "-p", str(root), "--pattern", "*.java", "-j"])
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []
        found: list[str] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            fp = item.get("path")
            if isinstance(fp, str) and fp.endswith(".java"):
                found.append(fp)
        return found

    def _file_source(self, root: Path, rel: str) -> str:
        raw = self._run(["node", "-p", str(root), "-f", rel, "--limit", "5000"])
        return raw or ""

    def _read_file_direct(self, root: Path, rel: str) -> str:
        """ADR-0034 fallback-only direct filesystem read, bypassing
        CodeGraph, for files `_candidate_files`'s import-node query
        confirmed missing."""
        try:
            return (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _callers(self, root: Path, symbol: str) -> list[str]:
        if not symbol:
            return []
        raw = self._run(["callers", symbol, "-p", str(root), "-l", "20", "-j"])
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, dict):
            return []
        out: list[str] = []
        callers = data.get("callers")
        if not isinstance(callers, list):
            return []
        for c in callers:
            if not isinstance(c, dict):
                continue
            name = c.get("name")
            fp = c.get("filePath")
            line = c.get("startLine")
            if isinstance(name, str):
                loc = f"{fp}:{line}" if fp is not None else ""
                out.append(f"{name}@{loc}" if loc else name)
        return out

    def _run(self, args: list[str]) -> str | None:
        argv = [str(self.binary), *args]
        try:
            completed = self.runner.run(argv, timeout=self.timeout_seconds)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("codegraph failed argv=%s err=%s", argv, exc)
            return None
        if completed.returncode != 0:
            logger.debug(
                "codegraph exit=%s stderr=%s",
                completed.returncode,
                (completed.stderr or "")[:200],
            )
            return None
        return completed.stdout or ""


def _parse_routes_from_codegraph_text(
    text: str,
    default_file: str,
    *,
    allow_spring: bool = True,
) -> list[CallSiteRoute]:
    """Parse annotation routes from CodeGraph ``node -f`` / explore dumps."""
    lines = _materialize_source_lines(text)
    out: list[CallSiteRoute] = []
    for i, src in enumerate(lines):
        line_no = i + 1
        for m in _REQUEST_LINE.finditer(src):
            method = m.group(1).upper()
            path = (m.group(2) or "").strip()
            if not path:
                continue
            symbol = _guess_symbol(lines, i)
            out.append(
                CallSiteRoute(
                    method=method,
                    path=path if path.startswith("/") else f"/{path}",
                    file_path=default_file,
                    line=line_no,
                    symbol=symbol,
                    callers=(),
                )
            )
        if not allow_spring:
            continue
        for pat in (_SPRING_MAP, _SPRING_MAP_PATH_ONLY):
            for m in pat.finditer(src):
                method = m.group(1).upper()
                path = m.group(2).strip()
                if not path:
                    continue
                symbol = _guess_symbol(lines, i)
                out.append(
                    CallSiteRoute(
                        method=method,
                        path=path if path.startswith("/") else f"/{path}",
                        file_path=default_file,
                        line=line_no,
                        symbol=symbol,
                        callers=(),
                    )
                )
    return out


def _allows_spring_mapping(rel: str, text: str) -> bool:
    """Spring @*Mapping is outbound only on Feign-style clients, not MVC controllers."""
    lower = rel.lower()
    if "feign" in lower:
        return True
    return bool(re.search(r"\bfeign\.", text, re.IGNORECASE))


def _materialize_source_lines(text: str) -> list[str]:
    """Turn CodeGraph dumps (``N\\tsource`` or plain) into 0-indexed source lines."""
    # Prefer numbered blocks inside ``` fences; else whole text.
    body = text
    fence = re.search(r"```(?:java|javascript|typescript)?\n(.*?)```", text, re.DOTALL)
    if fence:
        body = fence.group(1)
    numbered: dict[int, str] = {}
    plain: list[str] = []
    for line in body.splitlines():
        m = _LINE_PREFIX.match(line)
        if m:
            numbered[int(m.group(1))] = m.group(2)
        else:
            plain.append(line)
    if numbered:
        max_n = max(numbered)
        return [numbered.get(i, "") for i in range(1, max_n + 1)]
    return plain


def _guess_symbol(lines: list[str], ann_index: int) -> str:
    """Best-effort method name on/after the annotation line."""
    for j in range(ann_index, min(ann_index + 6, len(lines))):
        m = re.search(
            r"\b(?:public|private|protected|default)?\s*"
            r"(?:static\s+)?(?:[\w.<>,\[\]?]+\s+)+(\w+)\s*\(",
            lines[j],
        )
        if m and m.group(1) not in {"if", "for", "while", "switch", "catch"}:
            return m.group(1)
        m2 = re.search(r"\b(\w+)\s*\([^;]*\)\s*;", lines[j])
        if m2:
            return m2.group(1)
    return ""


def try_create_client(
    *,
    binary_override: Path | None = None,
    runner: CodeGraphRunner | None = None,
    timeout_seconds: float = 60.0,
) -> CodeGraphRouteClient | None:
    """Return a client or ``None`` when the binary is missing."""
    try:
        return CodeGraphRouteClient.create(
            binary_override=binary_override,
            runner=runner,
            timeout_seconds=timeout_seconds,
        )
    except ToolNotFoundError:
        return None
