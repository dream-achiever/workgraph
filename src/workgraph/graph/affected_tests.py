# SPDX-License-Identifier: Apache-2.0
"""In-repo affected-test recommendations (Phase 9 / ADR-0027).

Recommends only — does not run tests. Classification prefers CodeGraph node
``kind`` when it signals a test; otherwise path/name heuristics (CodeGraph
``impact -j`` currently exposes ``kind`` as ``function``|``file`` only).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from workgraph.discovery.groups import RepoGroupStore
from workgraph.graph.blast_radius import BlastRadiusRequest, resolve_member_path
from workgraph.plugins import PluginInfo, PluginManager
from workgraph.plugins.codegraph import CODEGRAPH_PLUGIN_NAME, CodeGraphPlugin
from workgraph.plugins.process import ProcessRunner, SubprocessRunner
from workgraph.plugins.verbs import OP_IMPACT

# CodeGraph kinds that already mean "this is a test" (forward-compatible).
_TEST_KINDS = frozenset(
    {
        "test",
        "test_case",
        "testcase",
        "test_function",
        "testfunction",
        "unittest",
        "spec",
    }
)

_TEST_DIR_PARTS = frozenset(
    {
        "tests",
        "test",
        "__tests__",
        "spec",
        "specs",
    }
)

_TEST_FILE_RE = re.compile(
    r"(^test_[^/]+$|_test\.[^/]+$|Tests?\.(java|kt|cs|go)$|\.(test|spec)\.[^/]+$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class AffectedTest:
    """One recommended test symbol or test file."""

    name: str
    file_path: str
    kind: str
    start_line: int | None
    reason: str  # why classified as test


def is_test_node(
    *,
    name: str,
    file_path: str,
    kind: str | None = None,
) -> tuple[bool, str]:
    """Return (is_test, reason). Prefer CodeGraph kind; else path/name heuristic."""
    k = (kind or "").strip().lower()
    if k in _TEST_KINDS:
        return True, f"kind={k}"

    posix = PurePosixPath(file_path.replace("\\", "/"))
    parts_lower = {p.lower() for p in posix.parts}
    # Java/Maven / Gradle: src/test/...
    lowered_parts = [p.lower() for p in posix.parts]
    if "src" in lowered_parts:
        idx = lowered_parts.index("src")
        if idx + 1 < len(lowered_parts) and lowered_parts[idx + 1] == "test":
            return True, "path=src/test"

    if parts_lower & _TEST_DIR_PARTS:
        return True, "path=test-dir"

    base = posix.name
    if _TEST_FILE_RE.search(base):
        return True, "filename"

    # pytest-style function names even if path is unusual.
    if name.startswith("test_"):
        return True, "name=test_"

    return False, ""


def parse_impact_affected(stdout: str) -> list[dict[str, object]]:
    """Extract the ``affected`` list from CodeGraph ``impact -j`` stdout."""
    raw = (stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        affected = data.get("affected")
        if isinstance(affected, list):
            return [a for a in affected if isinstance(a, dict)]
    return []


def classify_affected_tests(nodes: list[dict[str, object]]) -> list[AffectedTest]:
    """Filter impact nodes to test recommendations (deduped by file+name)."""
    out: list[AffectedTest] = []
    seen: set[tuple[str, str]] = set()
    for node in nodes:
        name = str(node.get("name") or "").strip()
        file_path = str(node.get("filePath") or node.get("path") or "").strip()
        kind = str(node.get("kind") or "").strip()
        if not name and not file_path:
            continue
        ok, reason = is_test_node(
            name=name or file_path, file_path=file_path, kind=kind
        )
        if not ok:
            continue
        key = (file_path, name)
        if key in seen:
            continue
        seen.add(key)
        start_raw = node.get("startLine")
        start_line: int | None
        if isinstance(start_raw, bool):
            # bool is a subclass of int; reject before int() coerces True→1.
            start_line = None
        elif isinstance(start_raw, int):
            start_line = start_raw
        elif isinstance(start_raw, str):
            try:
                start_line = int(start_raw)
            except ValueError:
                start_line = None
        else:
            start_line = None
        out.append(
            AffectedTest(
                name=name or file_path,
                file_path=file_path,
                kind=kind or "unknown",
                start_line=start_line,
                reason=reason,
            )
        )
    out.sort(key=lambda t: (t.file_path, t.start_line or 0, t.name))
    return out


def build_affected_tests(
    request: BlastRadiusRequest,
    *,
    groups: RepoGroupStore,
    runner: ProcessRunner | None = None,
) -> str:
    """Recommend in-repo tests affected by changing ``request.symbol``."""
    name = request.group_name
    if not name:
        all_g = groups.list_groups()
        if len(all_g) != 1:
            raise ValueError("pass group_name when multiple (or zero) groups exist")
        name = all_g[0].name
    seed_name, seed_path, _members = resolve_member_path(
        groups, group_name=name, repo=request.repo
    )

    run = runner or SubprocessRunner()
    cg = CodeGraphPlugin(
        binary=Path(request.codegraph_binary),
        timeout_seconds=request.timeout_seconds,
        runner=run,
    )
    mgr = PluginManager()
    mgr.register(
        PluginInfo(
            name=CODEGRAPH_PLUGIN_NAME,
            command=(str(cg.binary),),
            enabled=True,
        )
    )
    mgr.set_host(CODEGRAPH_PLUGIN_NAME, cg)
    impact = mgr.invoke(
        CODEGRAPH_PLUGIN_NAME,
        OP_IMPACT,
        {
            "path": str(seed_path),
            "symbol": request.symbol,
            "query": request.symbol,
            "json": True,
            "depth": request.depth,
            "timeout_seconds": request.timeout_seconds,
        },
    )

    from workgraph.graph.freshness import probe_freshness, stale_impact_warning_lines

    seed_freshness = probe_freshness(
        seed_path,
        repo_name=seed_name,
        codegraph_binary=request.codegraph_binary,
    )

    lines = [
        f"workgraph_affected_tests group={name} repo={seed_name} "
        f"symbol={request.symbol!r}",
        "",
        "## Freshness (ADR-0017 — commit-only sync)",
        seed_freshness.as_of_line(),
        "",
        *stale_impact_warning_lines(seed_freshness, symbol=request.symbol),
        "## Affected tests (source=cli provider=codegraph operation=impact)",
        "# recommendations only — WorkGraph does not run tests (ADR-0020)",
    ]

    if not impact.get("ok"):
        lines.append(f"(impact failed: {impact.get('error')})")
        return "\n".join(lines).rstrip() + "\n"

    nodes = parse_impact_affected(str(impact.get("stdout") or ""))
    tests = classify_affected_tests(nodes)
    if not tests:
        lines.append("(no test symbols in impact walk)")
        return "\n".join(lines).rstrip() + "\n"

    for t in tests:
        loc = f":{t.start_line}" if t.start_line is not None else ""
        lines.append(
            f"[test source=cli kind={t.kind} via={t.reason}] "
            f"{t.name} ({t.file_path}{loc})"
        )
    return "\n".join(lines).rstrip() + "\n"
