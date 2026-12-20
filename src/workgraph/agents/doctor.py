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
import fnmatch
import hashlib
import json
import os
import re
import time
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from workgraph.agents.assets import MARK_START, skill_links
from workgraph.agents.capabilities import CAP_START
from workgraph.agents.capabilities import fold_value as fold_value
from workgraph.agents.client_table import load_clients
from workgraph.agents.clientset import load_enabled
from workgraph.agents.context import HubPaths
from workgraph.agents.doctor_checks import GUARD_WINDOW_DAYS as GUARD_WINDOW_DAYS
from workgraph.agents.doctor_checks import Finding as Finding
from workgraph.agents.doctor_checks import _guard_built as _guard_built
from workgraph.agents.doctor_checks import _models_in_use as _models_in_use
from workgraph.agents.doctor_checks import _models_status as _models_status
from workgraph.agents.doctor_checks import _program as _program
from workgraph.agents.doctor_checks import _script_shell as _script_shell
from workgraph.agents.doctor_checks import check_guard_log as check_guard_log
from workgraph.agents.doctor_checks import check_hooks as check_hooks
from workgraph.agents.doctor_checks import check_launchers as check_launchers
from workgraph.agents.doctor_checks import check_mcp as check_mcp
from workgraph.agents.doctor_checks import check_mcp_health as check_mcp_health
from workgraph.agents.doctor_checks import check_mcp_risk as check_mcp_risk
from workgraph.agents.doctor_checks import check_models as check_models
from workgraph.agents.hooks import GUARD_MODULE as GUARD_MODULE
from workgraph.agents.hooks import hook_clients as hook_clients
from workgraph.agents.lessons import LESSONS_START, READY_COUNT, list_lessons
from workgraph.agents.lint import INSTALLER_NAMES
from workgraph.agents.mcp_clients import _expand, load_registry
from workgraph.agents.todo import list_items
from workgraph.state import write_text_atomic

HUB_SCHEMA = 1
MAX_INSTRUCTIONS_BYTES = 32 * 1024
DEFAULT_DESCRIPTION_MAX = 1024


def stamp_path(paths: HubPaths) -> Path:
    return paths.agents_dir / ".hub-version"


def workgraph_version() -> str:
    try:
        return version("workgraph")
    except PackageNotFoundError:
        return "unknown"


def write_stamp(paths: HubPaths) -> None:
    write_text_atomic(
        stamp_path(paths),
        json.dumps({"workgraph": workgraph_version(), "schema": HUB_SCHEMA}) + "\n",
    )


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


def check_secrets(paths: HubPaths) -> list[Finding]:
    """Literal secrets in agent and editor config (names only, never values)."""
    from workgraph.agents.mcp_clients import mcp_specs
    from workgraph.agents.secrets import (
        scan_editor_settings,
        scan_file,
        scan_jetbrains,
    )

    found = scan_file(paths.registry, level="error", section="servers")
    try:
        specs = mcp_specs(paths)
    except ValueError:
        specs = ()
    for spec in specs:
        section = spec.key if spec.format == "json" else "mcp_servers"
        found += scan_file(spec.path(paths), section=section)
    # The file-mode row of editor settings is reported by check_secret_modes
    # (D5), with the fix; keep one finding per problem.
    found += [f for f in scan_editor_settings(paths.home) if f.key != "(file mode)"]
    found += scan_jetbrains(paths.home)
    out = []
    for f in found:
        where = f"{paths.display(f.path)}: {f.key}"
        fix = f.note or (
            "move it to env_from (Keychain or a secret provider); the registry "
            "is copied to every client"
            if f.level == "error"
            else "use the tool's own secret storage, or env_from"
        )
        message = f"literal secret at {where}" if not f.note else where
        out.append(Finding(f.level, "secrets", message, fix))
    from workgraph.agents.credentials import tracked_secret_files

    for name, path in tracked_secret_files(paths):
        out.append(
            Finding(
                "error",
                "secrets",
                f"connection {name}: secret file {paths.display(path)} is tracked by git",
                "rotate the secret (it may be pushed: `workgraph preflight --history`), "
                "then `git rm --cached` it and add it to .gitignore",
            )
        )
    return out


def check_todo(paths: HubPaths) -> list[Finding]:
    try:
        items = list_items(paths)
    except (ValueError, OSError) as exc:
        return [
            Finding("error", "todo", f"queue unreadable: {exc}", "fix or delete it")
        ]
    if not items:
        return []
    out = [
        Finding(
            "info",
            "todo",
            f"{len(items)} step(s) wait for the developer",
            "workgraph agents todo list",
        )
    ]
    cutoff = time.strftime(
        "%Y-%m-%d %H:%M", time.localtime(time.time() - TODO_STALE_DAYS * 86400)
    )
    old = [iid for iid, item in items if str(item.get("created", "")) < cutoff]
    if old:
        out.append(
            Finding(
                "warn",
                "todo",
                f"{len(old)} step(s) waited over {TODO_STALE_DAYS} days: {', '.join(old[:5])}",
                "run them, or `workgraph agents todo drop ID`",
            )
        )
    return out


TODO_STALE_DAYS = 7
LESSONS_WAITING_LIMIT = 10
SKILL_DUPLICATE_RATIO = 0.9


def check_lessons_waiting(paths: HubPaths) -> list[Finding]:
    try:
        waiting = list_lessons(paths, "pending")
    except (ValueError, OSError):
        return []  # check_lessons reports an unreadable ledger
    if len(waiting) <= LESSONS_WAITING_LIMIT:
        return []
    return [
        Finding(
            "warn",
            "lessons",
            f"{len(waiting)} lessons wait for review (over {LESSONS_WAITING_LIMIT})",
            "workgraph agents lessons review",
        )
    ]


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


def check_restarts(paths: HubPaths) -> list[Finding]:
    from workgraph.agents.restart import pending_restarts

    return [
        Finding(
            "warn",
            "clients",
            f"{client} still runs MCP config from before {when}",
            f"restart {client}",
        )
        for client, when in pending_restarts(paths)
    ]


def check_staged(paths: HubPaths) -> list[Finding]:
    from workgraph.agents.mcp_stage import list_staged

    staged = list_staged(paths)
    if not staged:
        return []
    names = ", ".join(f"{r['op']} {r['name']}" for r in staged[:5])
    return [
        Finding(
            "info",
            "mcp",
            f"{len(staged)} staged registry change(s): {names}",
            "workgraph agents mcp apply-pending",
        )
    ]


def check_readonly_proxy(paths: HubPaths) -> list[Finding]:
    """A server that will run behind the read-only proxy needs an allow-list,
    or ``agents mcp run`` refuses to start it (C4)."""
    from workgraph.agents.mcp_proxy import resolve_allowlist
    from workgraph.agents.mcp_wrap import wrap_modes

    try:
        servers = load_registry(paths).servers
    except (ValueError, OSError):
        return []  # check_mcp reports it
    out = []
    for name, entry in sorted(servers.items()):
        if "command" not in entry or not wrap_modes(entry)[0]:
            continue
        allow, why = resolve_allowlist(paths, name, entry)
        if allow is None:
            out.append(
                Finding(
                    "error",
                    "mcp",
                    f"{name}: runs behind the read-only proxy but has no allow-list "
                    f"({why}); it will refuse to start",
                    "add a profile to ~/.agents/readonly-allowlists.json, or "
                    "set enforced_by: server-flag if the server has a read-only flag",
                )
            )
    return out


def check_handoff_files(paths: HubPaths) -> list[Finding]:
    """Hand-written handover files next to the shared work log (C2)."""
    out = []
    for root in (paths.agents_dir, paths.mcp_dir):
        for name in ("HANDOFF.md", "handoff.md", "HANDOVER.md"):
            path = root / name
            if path.is_file():
                out.append(
                    Finding(
                        "info",
                        "worklog",
                        f"{paths.display(path)} is a hand-written handover",
                        "move open items into `workgraph agents work start/log`",
                    )
                )
    return out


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


def check_clients(paths: HubPaths) -> list[Finding]:
    """The client table loads, and known quirks of installed clients."""
    try:
        clients = load_clients(paths)
    except ValueError as exc:
        return [Finding("error", "clients", str(exc), "fix ~/.agents/clients.toml")]
    try:
        enabled = load_enabled(paths)
    except (ValueError, OSError):
        enabled = None
    out = []
    for client in clients.values():
        if not client.is_installed(paths) or not client.quirks:
            continue
        if enabled is not None and client.name not in enabled:
            continue
        for quirk in client.quirks:
            out.append(Finding("info", "clients", f"{client.name}: {quirk}"))
    return out


def apply_silences(
    findings: list[Finding], rules: dict[str, Any]
) -> tuple[list[Finding], int]:
    """Drop findings a ``silence`` rule matches (area + message substring).

    A rule without a ``reason`` is ignored: silencing must say why.
    """
    rules_list = [
        r
        for r in rules.get("silence") or []
        if isinstance(r, dict) and r.get("reason") and r.get("area")
    ]
    kept, dropped = [], 0
    for f in findings:
        if any(
            r["area"] == f.area and str(r.get("match", "")) in f.message
            for r in rules_list
        ):
            dropped += 1
        else:
            kept.append(f)
    return kept, dropped


def check_proposals(paths: HubPaths) -> list[Finding]:
    from workgraph.agents.pending import APPLY_COMMAND, list_proposals, stray_proposals

    out = []
    staged = list_proposals(paths)
    if staged:
        names = ", ".join(r["id"] for r in staged[:5])
        out.append(
            Finding("info", "pending", f"{len(staged)} staged proposal(s): {names}",
                    APPLY_COMMAND)
        )  # fmt: skip
    for path in stray_proposals(paths):
        out.append(
            Finding(
                "warn",
                "pending",
                f"hand-written proposal {paths.display(path)}",
                "stage it instead: workgraph agents pending stage KIND NAME --value ...",
            )
        )
    return out


def check_personal_scripts(paths: HubPaths) -> list[Finding]:
    """Personal ~/.agents/bin scripts that a workgraph command now owns (E9)."""
    from workgraph.agents import adopt

    try:
        rows = adopt.scan(paths)
    except ValueError as exc:
        return [Finding("error", "adopt", str(exc), "fix ~/.agents/adopt.toml")]
    return [
        Finding(
            "info",
            "adopt",
            f"{paths.display(Path(r.path))} duplicates {r.owner}",
            f"workgraph agents adopt {r.name}  # dry run; the developer adds --yes",
        )
        for r in rows
        if r.state == "personal"
    ]


def check_personal_launchagents(paths: HubPaths) -> list[Finding]:
    """Hand-written LaunchAgents that `agents schedule` could own (ADR-0076)."""
    from workgraph.agents import adopt_launchd

    out = []
    for a in adopt_launchd.scan(paths):
        if a.state == "adoptable":
            out.append(
                Finding(
                    "info",
                    "adopt",
                    f"LaunchAgent {a.label} runs outside workgraph's schedule",
                    f"workgraph agents adopt --launchd {a.label}  # dry run",
                )
            )
        elif a.state == "blocked":
            out.append(
                Finding(
                    "info",
                    "adopt",
                    f"LaunchAgent {a.label} cannot move to the schedule yet: "
                    f"{a.blockers[0]}",
                    "keep it, or file the missing trigger as a workgraph feature",
                )
            )
    return out


def check_model_clients(paths: HubPaths, probe: Any = None) -> list[Finding]:
    """Local-model front ends (plan v3 E6): loopback endpoints that answer and
    name only installed models."""
    from workgraph.agents.localmodels import clients as lmc

    try:
        found = lmc.check(paths, probe or lmc.default_probe)
    except ValueError as exc:
        return [Finding("error", "clients", str(exc), "fix ~/.agents/clients.toml")]
    return [
        Finding(level, "models", message, fix)
        for c in found
        for level, message, fix in c.problems
    ]


def check_secret_modes(paths: HubPaths) -> list[Finding]:
    """Secret-holding files more open than their registered mode (D5)."""
    from workgraph.agents import mode_watch

    on = bool(mode_watch.load_config(paths).get("enabled"))
    out = [
        Finding(
            "warn",
            "secrets",
            f"{paths.display(i.path)} ({i.why}) is {i.actual:o}, expected {i.expected:o}",
            (
                "the watch daemon restores it"
                if on
                else f"chmod {i.expected:o} '{i.path}', or workgraph agents doctor --watch-modes on"
            ),
        )
        for i in mode_watch.check(paths)
    ]
    if not mode_watch.config_path(paths).is_file() and mode_watch.registered(paths):
        out.append(
            Finding(
                "info",
                "secrets",
                "secret-file mode watch is not configured",
                "workgraph agents doctor --watch-modes on (or off: notify only)",
            )
        )
    return out


def check_hook_health(paths: HubPaths) -> list[Finding]:
    """Hooks per client and event, with cached run times (D8)."""
    from workgraph.agents.hook_health import findings

    return [
        Finding(level, "hooks", message, fix) for level, message, fix in findings(paths)
    ]


def run_doctor(paths: HubPaths) -> list[Finding]:
    findings: list[Finding] = []
    for check in (
        check_clients,
        check_skills,
        check_mcp,
        check_hooks,
        check_guard_log,
        check_instructions,
        check_lessons,
        check_skill_hygiene,
        check_instruction_paths,
        check_mcp_health,
        check_mcp_risk,
        check_launchers,
        check_secrets,
        check_todo,
        check_version,
        check_lessons_waiting,
        check_path_shadowing,
        check_restarts,
        check_staged,
        check_proposals,
        check_handoff_files,
        check_skill_size,
        check_agent_files,
        check_readonly_proxy,
        check_models,
        check_model_clients,
        check_personal_scripts,
        check_personal_launchagents,
        check_secret_modes,
        check_hook_health,
    ):
        findings.extend(check(paths))
    findings, silenced = apply_silences(findings, load_rules(paths))
    if silenced:
        findings.append(
            Finding(
                "info",
                "doctor",
                f"{silenced} finding(s) silenced by ~/.agents/doctor.json",
            )
        )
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
