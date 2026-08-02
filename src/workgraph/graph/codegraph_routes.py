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

_REQUEST_LINE = re.compile(
    r'@RequestLine\(\s*"([A-Za-z]+)(?:\s+([^"]*))?"\s*\)'
)
_SPRING_MAP = re.compile(
    r'@(Get|Post|Put|Delete|Patch)Mapping\(\s*(?:value\s*=\s*)?"([^"]*)"\s*\)'
)
_SPRING_MAP_PATH_ONLY = re.compile(
    r'@(Get|Post|Put|Delete|Patch)Mapping\(\s*(?:value\s*=\s*)?\'([^\']*)\'\s*\)'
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
        """Find Feign/Spring route annotations via CodeGraph only."""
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
        return routes

    def discover_provider_routes(self, repo_path: Path) -> list[OpenApiRoute]:
        """Find `@RestController`-declared routes via CodeGraph only (R39).

        The natural complement of :meth:`discover_call_sites`: reuses the
        same candidate-file discovery (Spring `*Mapping` imports already
        cover `@RestController` files, no new CodeGraph query needed) and
        the same annotation regexes, but trusts `@*Mapping` as an
        *inbound* provider route only in `@RestController`-context files
        (:func:`_allows_provider_mapping`) — the complement of
        :func:`_allows_spring_mapping`'s Feign-context gate for the
        outbound/consumer side. `@RequestLine` is Feign-only and never a
        provider signal, so it is not matched here.
        """
        root = repo_path.expanduser().resolve()
        if not (root / ".codegraph").is_dir():
            raise FileNotFoundError(f"no .codegraph index under {root}")

        files = self._candidate_files(root)
        routes: list[OpenApiRoute] = []
        seen: set[tuple[str, int, str, str]] = set()
        for rel in files:
            text = self._file_source(root, rel)
            if not text or not _allows_provider_mapping(rel, text):
                continue
            for route in _parse_provider_routes_from_codegraph_text(text, rel):
                key = (route.file_path, route.line, route.method, route.path_template)
                if key in seen:
                    continue
                seen.add(key)
                routes.append(route)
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

    def _file_source(self, root: Path, rel: str) -> str:
        raw = self._run(
            ["node", "-p", str(root), "-f", rel, "--limit", "5000"]
        )
        return raw or ""

    def _callers(self, root: Path, symbol: str) -> list[str]:
        if not symbol:
            return []
        raw = self._run(
            ["callers", symbol, "-p", str(root), "-l", "20", "-j"]
        )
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


def _allows_provider_mapping(rel: str, text: str) -> bool:
    """R39: the complement of :func:`_allows_spring_mapping` — Spring
    @*Mapping is an *inbound* provider route only on a `@RestController`,
    never a Feign-style client (checked directly from real Campaign
    fixtures in Investigation 045: no sample file combined both patterns,
    so this and :func:`_allows_spring_mapping` are disjoint in practice,
    not enforced as a hard mutual exclusion here).
    """
    return "@RestController" in text


def _parse_provider_routes_from_codegraph_text(
    text: str, default_file: str
) -> list[OpenApiRoute]:
    """Parse `@RestController`-context @*Mapping routes (R39). `@RequestLine`
    is Feign-only and never a provider signal, so it is not matched here.
    Class-level `@RequestMapping` base-path prefixing is not implemented —
    checked the real Investigation 045 fixtures directly and found every
    sample route fully declared at the method level, no base-path prefix
    pattern in use.
    """
    lines = _materialize_source_lines(text)
    out: list[OpenApiRoute] = []
    for i, src in enumerate(lines):
        line_no = i + 1
        for pat in (_SPRING_MAP, _SPRING_MAP_PATH_ONLY):
            for m in pat.finditer(src):
                method = m.group(1).lower()
                path = m.group(2).strip()
                if not path:
                    continue
                out.append(
                    OpenApiRoute(
                        path_template=path if path.startswith("/") else f"/{path}",
                        method=method,
                        file_path=default_file,
                        line=line_no,
                    )
                )
    return out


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
