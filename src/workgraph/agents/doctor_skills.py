# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (one-line Finding(...) entries read better unwrapped)
"""Doctor checks of skills and instruction files: skill folders, size, hygiene and
descriptions, agent files, instruction size and the paths they name.

Split out of :mod:`workgraph.agents.doctor` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from workgraph.agents import skill_scopes
from workgraph.agents.assets import MARK_START, skill_links
from workgraph.agents.capabilities import CAP_START, fold_value
from workgraph.agents.clientset import load_enabled
from workgraph.agents.context import HubPaths
from workgraph.agents.doctor_checks import (
    Finding,
)
from workgraph.agents.lessons import LESSONS_START
from workgraph.agents.lint import INSTALLER_NAMES
from workgraph.agents.mcp_clients import _expand, load_registry
from workgraph.state import write_text_atomic

MAX_INSTRUCTIONS_BYTES = 32 * 1024


DEFAULT_DESCRIPTION_MAX = 1024


def _front_matter(text: str) -> dict[str, str]:
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    out: dict[str, str] = {}
    last = ""
    for line in (match.group(1) if match else "").splitlines():
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            last = key.strip()
            out[last] = value.strip().strip("\"'")
        elif last and line.strip():  # a value folded over indented lines
            out[last] = fold_value(out[last], line)
    return out


def load_rules(paths: HubPaths) -> dict[str, Any]:
    """``~/.agents/doctor.json`` (ADR-0048): per-skill limits and silences.

    ``{"description_max": {"e2e-*": 300}, "silence": [{"area": "guard",
    "match": "codex", "reason": "..."}]}``. Unreadable -> no rules.
    """
    try:
        data = json.loads((paths.agents_dir / "doctor.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def description_limit(rules: dict[str, Any], skill: str) -> int:
    limits = rules.get("description_max")
    if isinstance(limits, dict):
        for pattern, value in limits.items():
            if fnmatch.fnmatch(skill, str(pattern)) and isinstance(value, int):
                return value
    return DEFAULT_DESCRIPTION_MAX


def check_skills(paths: HubPaths) -> list[Finding]:
    rules = load_rules(paths)
    out: list[Finding] = []
    central = paths.skills_dir
    names: dict[str, str] = {}
    for folder in sorted(central.iterdir()) if central.is_dir() else []:
        if folder.name.startswith("."):
            continue
        if folder.is_symlink() and not folder.exists():
            out.append(
                Finding("error", "skills", f"{folder.name}: broken link", "remove it")
            )
            continue
        md = folder / "SKILL.md"
        if not md.is_file() and folder.name in INSTALLER_NAMES:
            # Installer-owned stores (e.g. the Claude desktop app's ``synced/``)
            # hold skills one level down; they are not the user's to fix.
            continue
        if not md.is_file():
            out.append(
                Finding(
                    "warn",
                    "skills",
                    f"{folder.name}: no SKILL.md",
                    "add one or archive it",
                )
            )
            continue
        meta = _front_matter(md.read_text(encoding="utf-8", errors="replace"))
        name = meta.get("name") or folder.name
        if name in names:
            out.append(
                Finding(
                    "error",
                    "skills",
                    f"name '{name}' is used by {names[name]} and {folder.name}",
                    "rename one; agents pick one at random",
                )
            )
        names[name] = folder.name
        if not meta.get("description"):
            out.append(
                Finding(
                    "error",
                    "skills",
                    f"{folder.name}: no description, so no agent can choose it",
                    "add 'description:' to the front matter",
                )
            )
        elif len(meta["description"]) > (
            limit := description_limit(rules, folder.name)
        ):
            out.append(
                Finding(
                    "warn",
                    "skills",
                    f"{folder.name}: description over {limit} characters "
                    f"({len(meta['description'])})",
                    "shorten it",
                )
            )
    try:
        enabled = load_enabled(paths)
    except (ValueError, OSError):
        enabled = None
    for rel, client in skill_links(paths):
        if enabled is not None and client not in enabled:
            continue  # the developer chose not to manage this client
        link = paths.home / rel
        if link.parent.is_dir() and not (
            link.is_symlink() and skill_scopes.is_hub_skills_dir(paths, link)
        ):
            out.append(
                Finding(
                    "warn",
                    "skills",
                    f"~/{rel} is not linked to the central folder",
                    "workgraph agents sync",
                )
            )
    return out


def check_instructions(paths: HubPaths) -> list[Finding]:
    out: list[Finding] = []
    source = paths.instructions
    if not source.is_file():
        return [
            Finding(
                "warn", "instructions", "~/.agents/AGENTS.md is missing", "create it"
            )
        ]
    text = source.read_text(encoding="utf-8")
    if len(text.encode()) > MAX_INSTRUCTIONS_BYTES:
        out.append(
            Finding(
                "warn",
                "instructions",
                f"AGENTS.md is {len(text.encode()) // 1024} KB; long instructions get ignored",
                "move detail into skills",
            )
        )
    for marker, label in ((CAP_START, "capability map"), (LESSONS_START, "lessons")):
        if text.count(marker.split(" (")[0]) > 1:
            out.append(
                Finding(
                    "error",
                    "instructions",
                    f"{label} block appears more than once in AGENTS.md",
                    "delete the duplicate",
                )
            )
    claude = paths.home / ".claude/CLAUDE.md"
    if (
        claude.is_file()
        and claude.read_text(encoding="utf-8").count(MARK_START.split(" (")[0]) > 1
    ):
        out.append(
            Finding(
                "error",
                "instructions",
                "~/.claude/CLAUDE.md has more than one managed block",
                "workgraph agents sync",
            )
        )
    return out


_VERSION_FILE_RE = re.compile(r"^\.([A-Za-z0-9_-]+)_version$")


_STRAY_RE = re.compile(r"(\.bak(-\w+)?|\.orig|~)$")


def check_skill_hygiene(paths: HubPaths) -> list[Finding]:
    """Skill copies older than their tool, and stray files (ADR-0051).

    A tool that installs a skill and records its version in
    ``.<tool>_version`` (graphify does) is compared with ``<tool> --version``.
    """
    from workgraph.index_health import tool_version

    central = paths.skills_dir
    if not central.is_dir():
        return []
    out: list[Finding] = []
    versions: dict[str, str | None] = {}
    for folder in sorted(p for p in central.iterdir() if p.is_dir()):
        for item in folder.iterdir():
            match = _VERSION_FILE_RE.match(item.name)
            if match and item.is_file():
                tool = match.group(1)
                if tool not in versions:
                    versions[tool] = tool_version(tool)
                recorded = item.read_text(encoding="utf-8").strip()
                current = versions[tool]
                if current and recorded and recorded != current:
                    out.append(
                        Finding(
                            "warn",
                            "skills",
                            f"{folder.name}: skill is from {tool} {recorded}, "
                            f"installed {tool} is {current}",
                            f"re-run {tool}'s skill installer (one run updates "
                            "every client: their skill folders link here)",
                        )
                    )
            if _STRAY_RE.search(item.name):
                out.append(
                    Finding(
                        "warn",
                        "skills",
                        f"{folder.name}/{item.name}: stray file in the shared "
                        "skills folder (every client loads this folder)",
                        f"move it to {paths.display(paths.agents_dir / 'skills-archive')}",
                    )
                )
    return out


_BACKTICK_PATH_RE = re.compile(
    r"`(~/[^`\s]+|/(?:Users|home|opt|usr|etc|Library)/[^`\s]+)`"
)


def check_instruction_paths(paths: HubPaths) -> list[Finding]:
    """Backticked absolute paths in instruction files must exist (ADR-0051)."""
    files = [paths.instructions, *sorted(paths.projects_dir.glob("*/AGENTS.md"))]
    out: list[Finding] = []
    for source in files:
        if not source.is_file():
            continue
        text = source.read_text(encoding="utf-8", errors="replace")
        # Only the developer's own text: blocks workgraph generates name
        # optional hub files (guard.json, ...) on purpose.
        text = re.sub(
            r"<!-- (CAPABILITY-MAP|LESSONS|CENTRAL-AGENTS):START.*?" r"<!-- \1:END -->",
            "",
            text,
            flags=re.S,
        )
        missing = []
        for raw in sorted(set(_BACKTICK_PATH_RE.findall(text))):
            if any(ch in raw for ch in "<>*{}$…"):  # a pattern or `~/.claude/…`
                continue  # a placeholder or glob, not a path
            if not Path(_expand(raw.rstrip(".,;:)"), paths.home)).exists():
                missing.append(raw)
        if missing:
            shown = ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else "")
            out.append(
                Finding(
                    "warn",
                    "instructions",
                    f"{paths.display(source)} names paths that do not exist: {shown}",
                    "fix or remove them; agents follow these paths",
                )
            )
    return out


SKILL_DUPLICATE_RATIO = 0.9


def _launcher_dirs(paths: HubPaths) -> set[Path]:
    """Folders that hold MCP launchers: ``~/.mcp/bin`` and any folder under
    ``~/.mcp`` that a registry command lives in. Shared folders such as
    ``~/.local/bin`` are left out: tools there shadow on purpose."""
    mcp_root = paths.mcp_dir.resolve()
    dirs = {(paths.mcp_dir / "bin").resolve()}
    try:
        servers = load_registry(paths).servers
    except (ValueError, OSError):
        servers = {}
    for server in servers.values():
        command = server.get("command")
        if isinstance(command, str) and "/" in command:
            folder = Path(_expand(command, paths.home)).parent.resolve()
            if folder == mcp_root or mcp_root in folder.parents:
                dirs.add(folder)
    return dirs


def check_path_shadowing(paths: HubPaths) -> list[Finding]:
    """An MCP launcher on PATH named like a system command (field: an MCP
    launcher called ``git`` broke every terminal ``git``). Toolchains that
    deliberately come first on PATH (a JDK, a virtualenv) are not reported."""
    from workgraph.agents.path_check import shadowed_commands

    launcher_dirs = _launcher_dirs(paths)
    return [
        Finding(
            "error",
            "path",
            f"{name}: {shadow} hides {system} for every shell on this PATH",
            "rename the launcher (for example mcp-" + name + ") or move its folder "
            "off PATH",
        )
        for name, shadow, system in shadowed_commands(os.environ.get("PATH", ""))
        if Path(shadow).parent.resolve() in launcher_dirs
    ]


def check_agent_files(paths: HubPaths) -> list[Finding]:
    """Hub files over their hard size limit or with invalid front matter
    (plan v3 D3). Budgets: ``~/.agents/budgets.json``, one source for the
    doctor and ``agents lint``."""
    from workgraph.agents.lint import run_lint

    try:
        report = run_lint(paths)
    except (OSError, ValueError) as exc:
        return [Finding("warn", "agent-files", str(exc), "fix ~/.agents/budgets.json")]
    out = []
    for row in report.results:
        if row.level == "over":
            out.append(
                Finding(
                    "warn",
                    "agent-files",
                    f"{paths.display(Path(row.path.split('#')[0]))}: {row.value} "
                    f"{row.unit} ({row.kind} limit {row.hard})",
                    "split it: workgraph agents split-doc FILE (skill agent-hub)",
                )
            )
        elif row.level == "invalid":
            out.append(
                Finding(
                    "warn",
                    "agent-files",
                    f"{row.path}: {row.detail}",
                    "workgraph agents lint --fix",
                )
            )
    return out


def check_skill_size(paths: HubPaths) -> list[Finding]:
    """Near-duplicate skill bodies (B6.1); sizes moved to ``check_agent_files``.
    Linked (installer- or repo-owned) skills are not checked: they are edited
    elsewhere."""
    import difflib

    from workgraph.agents.bundle import owned_skills

    out: list[Finding] = []
    bodies: list[tuple[str, str]] = []
    central = paths.skills_dir
    if not central.is_dir():
        return out
    # Only skills the user owns: installer-owned ones (gstack, graphify,
    # npx skills) are rewritten by their installer, so advice is noise.
    owned = set(owned_skills(paths))
    for folder in sorted(central.iterdir()):
        md = folder / "SKILL.md"
        if folder.name not in owned or not md.is_file():
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        body = text.split("---", 2)[-1].strip()[:6000]
        if len(body) > 400:
            bodies.append((folder.name, body))
    # A full ratio() costs ~0.15 s a pair; ~550 pairs pass the quick bounds,
    # so the scan took 80 s. A pair's ratio only changes with its bodies, so
    # it is kept by the bodies' hashes and computed again only for edits.
    cache_file = paths.agents_dir / "health" / "skill-duplicates.json"
    try:
        old = json.loads(cache_file.read_text(encoding="utf-8"))
        old = old if isinstance(old, dict) else {}
    except (OSError, ValueError):
        old = {}
    new: dict[str, float] = {}
    digest = {
        name: hashlib.sha1(body.encode()).hexdigest()[:16] for name, body in bodies
    }
    for i, (name_a, a) in enumerate(bodies):
        for name_b, b in bodies[i + 1 :]:
            key = digest[name_a] + digest[name_b]
            ratio = old.get(key)
            if not isinstance(ratio, (int, float)):
                matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
                if matcher.real_quick_ratio() < SKILL_DUPLICATE_RATIO:
                    continue
                if matcher.quick_ratio() < SKILL_DUPLICATE_RATIO:
                    continue
                ratio = matcher.ratio()
            new[key] = float(ratio)
            if ratio >= SKILL_DUPLICATE_RATIO:
                out.append(
                    Finding(
                        "warn",
                        "skills",
                        f"{name_a} and {name_b} are near duplicates",
                        "merge them, or link one from the other",
                    )
                )
    if new != old:  # only pairs still present are kept
        with contextlib.suppress(OSError):
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(cache_file, json.dumps(new))
    return out
