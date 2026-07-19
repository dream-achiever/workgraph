# SPDX-License-Identifier: Apache-2.0
"""Indentation-aware OpenAPI/Swagger ``paths:`` extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_SKIP = frozenset(
    {
        ".git",
        "target",
        "node_modules",
        "graphify-out",
        ".codegraph",
        ".venv",
        "dist",
        "build",
        "__pycache__",
    }
)

_SPEC_NAMES = frozenset(
    {
        "openapi.yaml",
        "openapi.yml",
        "swagger.yaml",
        "swagger.yml",
    }
)

_HTTP_METHODS = frozenset(
    {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
)


@dataclass(frozen=True, slots=True)
class OpenApiRoute:
    """One operation under an OpenAPI/Swagger path template."""

    path_template: str
    method: str  # lowercase HTTP method
    file_path: str
    line: int


def extract_openapi_routes(repo_path: Path) -> list[OpenApiRoute]:
    """Scan recognized OpenAPI/Swagger files; malformed blocks under-extract."""
    root = repo_path.resolve()
    out: list[OpenApiRoute] = []
    for path in _iter_spec_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        out.extend(_parse_paths_block(text, rel))
    return out


def _iter_spec_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(p in _SKIP for p in path.parts):
            continue
        name = path.name.lower()
        if name in _SPEC_NAMES:
            found.append(path)
            continue
        if path.suffix.lower() in {".yaml", ".yml"} and (
            "openapi" in name or "swagger" in name
        ):
            found.append(path)
    return sorted(found)


def _parse_paths_block(text: str, rel: str) -> list[OpenApiRoute]:
    """Extract path+method pairs; bad indentation silently under-extracts."""
    lines = text.splitlines()
    in_paths = False
    paths_indent = 0
    current_path: str | None = None
    path_indent = -1
    routes: list[OpenApiRoute] = []

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = _indent_width(line)

        if not in_paths:
            if re.match(r"^paths\s*:", stripped):
                in_paths = True
                paths_indent = indent
            continue

        if indent <= paths_indent:
            break

        if stripped.startswith("/") and stripped.endswith(":"):
            current_path = stripped[:-1].strip()
            path_indent = indent
            continue

        if current_path is None or indent <= path_indent:
            continue

        if stripped.endswith(":"):
            method = stripped[:-1].strip().lower()
            if method in _HTTP_METHODS:
                routes.append(
                    OpenApiRoute(
                        path_template=current_path,
                        method=method,
                        file_path=rel,
                        line=i,
                    )
                )

    return routes


def _indent_width(line: str) -> int:
    n = 0
    for ch in line:
        if ch == " ":
            n += 1
        elif ch == "\t":
            n += 2
        else:
            break
    return n
