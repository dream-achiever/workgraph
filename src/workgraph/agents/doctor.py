# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (one-line Finding(...) entries read better unwrapped)
"""``workgraph agents doctor``: find what would confuse an agent (ADR-0045).

Read-only. Each finding has a level (``error`` breaks an agent or a safety
control, ``warn`` degrades it, ``info`` is context) and a fix. Exit code 1
when any error is found.

Checks: skills (duplicate names, missing or empty description, broken links,
client folders not linked), MCP launchers that do not exist, hooks pointing at
missing programs, guard installed in every hook client, clients that have no
guard, instruction blocks present once and not oversized, guard errors and
denials, lessons waiting, and a version stamp so a workgraph update or
downgrade that was not followed by a sync is noticed.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from workgraph.agents.assets import MARK_START, SKILL_LINKS
from workgraph.agents.capabilities import CAP_START
from workgraph.agents.context import HubPaths
from workgraph.agents.hooks import GUARD_MODULE, HOOK_CLIENTS, _commands
from workgraph.agents.lessons import LESSONS_START, READY_COUNT, list_lessons
from workgraph.agents.mcp_clients import _expand, load_registry

HUB_SCHEMA = 1
MAX_INSTRUCTIONS_BYTES = 32 * 1024
GUARD_WINDOW_DAYS = 7
# Clients that exist on this machine but whose hook format workgraph has not
# verified, so the guard cannot be installed there (ADR-0043 TODO-VERIFY).
NO_HOOK_CLIENTS = {
    "codex": ".codex",
    "copilot": ".copilot",
    "junie": ".junie",
    "kiro": ".kiro",
    "vscode": "Library/Application Support/Code/User",
}


@dataclass(frozen=True)
class Finding:
    level: str  # error | warn | info
    area: str
    message: str
    fix: str = ""


def stamp_path(paths: HubPaths) -> Path:
    return paths.agents_dir / ".hub-version"


def workgraph_version() -> str:
    try:
        return version("workgraph")
    except PackageNotFoundError:
        return "unknown"


def write_stamp(paths: HubPaths) -> None:
    stamp_path(paths).write_text(
        json.dumps({"workgraph": workgraph_version(), "schema": HUB_SCHEMA}) + "\n",
        encoding="utf-8",
    )


def _front_matter(text: str) -> dict[str, str]:
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    out: dict[str, str] = {}
    for line in (match.group(1) if match else "").splitlines():
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            out[key.strip()] = value.strip().strip("\"'")
    return out


def check_skills(paths: HubPaths) -> list[Finding]:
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
        elif len(meta["description"]) > 1024:
            out.append(
                Finding(
                    "warn",
                    "skills",
                    f"{folder.name}: description over 1024 characters",
                    "shorten it",
                )
            )
    for rel in SKILL_LINKS:
        link = paths.home / rel
        if link.parent.is_dir() and not (
            link.is_symlink() and link.resolve() == central.resolve()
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


def check_mcp(paths: HubPaths) -> list[Finding]:
    out: list[Finding] = []
    try:
        registry = load_registry(paths)
    except (ValueError, OSError) as exc:
        return [
            Finding("error", "mcp", f"servers.json unreadable: {exc}", "fix the JSON")
        ]
    for name, server in registry.servers.items():
        command = server.get("command")
        if not command:
            continue
        path = _expand(command, paths.home)
        if not (os.access(path, os.X_OK) or shutil.which(path)):
            out.append(
                Finding(
                    "error",
                    "mcp",
                    f"{name}: launcher {path} is missing or not executable",
                    "reinstall it or remove the entry",
                )
            )
    pending = registry.data.get("_pending", {})
    if pending:
        out.append(
            Finding(
                "info",
                "mcp",
                f"{len(pending)} repo-sourced server(s) await approval: {', '.join(pending)}",
                "workgraph agents approve --list",
            )
        )
    return out


def _program(command: str) -> str:
    first = command.strip().split()[0] if command.strip() else ""
    return first.strip("'\"")


def check_hooks(paths: HubPaths) -> list[Finding]:
    out: list[Finding] = []
    policy_off = False
    with contextlib.suppress(OSError, ValueError, AttributeError):
        policy = json.loads((paths.agents_dir / "guard.json").read_text())
        policy_off = policy.get("enabled") is False
    if policy_off:
        out.append(
            Finding(
                "warn",
                "guard",
                "guard is disabled in ~/.agents/guard.json",
                "set enabled to true",
            )
        )
    for client in HOOK_CLIENTS:
        path = client.path(paths)
        if not path.parent.is_dir():
            continue
        try:
            data = (
                json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            )
        except ValueError:
            out.append(
                Finding(
                    "warn",
                    "hooks",
                    f"{client.name}: {path.name} is not plain JSON; workgraph cannot manage it",
                    "edit by hand",
                )
            )
            continue
        section = data.get("hooks", data) if isinstance(data, dict) else {}
        commands = [
            c
            for groups in section.values()
            if isinstance(groups, list)
            for g in groups
            for c in _commands(g)
        ]
        for command in commands:
            program = _program(command)
            if (
                program.startswith(("/", "~"))
                and not Path(program).expanduser().exists()
            ):
                out.append(
                    Finding(
                        "warn",
                        "hooks",
                        f"{client.name}: hook program {program} does not exist",
                        "remove the hook or reinstall its tool",
                    )
                )
        if not policy_off and not any(GUARD_MODULE in c for c in commands):
            out.append(
                Finding(
                    "error",
                    "guard",
                    f"{client.name}: production guard is not installed",
                    "workgraph agents sync",
                )
            )
    for name, rel in NO_HOOK_CLIENTS.items():
        if (paths.home / rel).is_dir():
            out.append(
                Finding(
                    "warn",
                    "guard",
                    f"{name}: installed but has no guard (hook format not verified)",
                    "relies on the AGENTS.md safety rules; avoid prod access from it",
                )
            )
    return out


def check_guard_log(paths: HubPaths) -> list[Finding]:
    out: list[Finding] = []
    folder = paths.agents_dir / "guard"
    cutoff = time.time() - GUARD_WINDOW_DAYS * 86400
    errors = folder / "errors.log"
    if errors.is_file() and errors.stat().st_mtime > cutoff:
        last = errors.read_text(errors="replace").strip().splitlines()[-1][:160]
        out.append(
            Finding(
                "error",
                "guard",
                f"guard failed open recently: {last}",
                f"see {paths.display(errors)}",
            )
        )
    audit = folder / "audit.jsonl"
    if audit.is_file():
        counts: dict[str, int] = {}
        for line in audit.read_text(errors="replace").splitlines():
            try:
                row = json.loads(line)
                stamp = time.mktime(time.strptime(row["ts"], "%Y-%m-%dT%H:%M:%S"))
            except (ValueError, KeyError, OverflowError):
                continue
            if stamp > cutoff:
                key = f"{row.get('severity')}:{row.get('rule')}"
                counts[key] = counts.get(key, 0) + 1
        if counts:
            shown = ", ".join(f"{k} x{v}" for k, v in sorted(counts.items()))
            out.append(
                Finding("info", "guard", f"last {GUARD_WINDOW_DAYS} days: {shown}")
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


def check_lessons(paths: HubPaths) -> list[Finding]:
    try:
        ready = [
            i for i in list_lessons(paths, "pending") if i[1]["count"] >= READY_COUNT
        ]
    except (ValueError, OSError) as exc:
        return [
            Finding(
                "error",
                "lessons",
                f"ledger unreadable: {exc}",
                "fix or delete the file",
            )
        ]
    if not ready:
        return []
    return [
        Finding(
            "info",
            "lessons",
            f"{len(ready)} recurring lesson(s) ready to review",
            "workgraph agents lessons list",
        )
    ]


def check_version(paths: HubPaths) -> list[Finding]:
    path = stamp_path(paths)
    if not path.is_file():
        return [
            Finding("info", "version", "no sync recorded yet", "workgraph agents sync")
        ]
    try:
        stamp: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return [
            Finding(
                "warn", "version", ".hub-version unreadable", "workgraph agents sync"
            )
        ]
    if int(stamp.get("schema", 0)) > HUB_SCHEMA:
        return [
            Finding(
                "error",
                "version",
                f"hub files were written by a newer workgraph (schema {stamp['schema']}); this one is older",
                "upgrade workgraph",
            )
        ]
    now = workgraph_version()
    if stamp.get("workgraph") != now:
        return [
            Finding(
                "warn",
                "version",
                f"workgraph is {now} but the hub last synced with {stamp.get('workgraph')}",
                "workgraph agents sync",
            )
        ]
    return []


def run_doctor(paths: HubPaths) -> list[Finding]:
    findings: list[Finding] = []
    for check in (
        check_skills,
        check_mcp,
        check_hooks,
        check_guard_log,
        check_instructions,
        check_lessons,
        check_version,
    ):
        findings.extend(check(paths))
    return findings


def render(findings: list[Finding]) -> list[str]:
    if not findings:
        return ["OK: no problems found"]
    order = {"error": 0, "warn": 1, "info": 2}
    lines = []
    for f in sorted(findings, key=lambda f: (order[f.level], f.area)):
        fix = f"  -> {f.fix}" if f.fix else ""
        lines.append(f"{f.level.upper():5} [{f.area}] {f.message}{fix}")
    return lines


def to_json(findings: list[Finding]) -> str:
    return json.dumps([asdict(f) for f in findings], indent=2)
