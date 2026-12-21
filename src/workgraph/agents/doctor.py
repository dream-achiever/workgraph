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

import json
import time
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from workgraph.agents.assets import MARK_START as MARK_START
from workgraph.agents.assets import skill_links as skill_links
from workgraph.agents.capabilities import CAP_START as CAP_START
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
from workgraph.agents.doctor_skills import _BACKTICK_PATH_RE as _BACKTICK_PATH_RE
from workgraph.agents.doctor_skills import _STRAY_RE as _STRAY_RE
from workgraph.agents.doctor_skills import _VERSION_FILE_RE as _VERSION_FILE_RE
from workgraph.agents.doctor_skills import (
    DEFAULT_DESCRIPTION_MAX as DEFAULT_DESCRIPTION_MAX,
)
from workgraph.agents.doctor_skills import (
    MAX_INSTRUCTIONS_BYTES as MAX_INSTRUCTIONS_BYTES,
)
from workgraph.agents.doctor_skills import (
    SKILL_DUPLICATE_RATIO as SKILL_DUPLICATE_RATIO,
)
from workgraph.agents.doctor_skills import _front_matter as _front_matter
from workgraph.agents.doctor_skills import _launcher_dirs as _launcher_dirs
from workgraph.agents.doctor_skills import check_agent_files as check_agent_files
from workgraph.agents.doctor_skills import (
    check_instruction_paths as check_instruction_paths,
)
from workgraph.agents.doctor_skills import check_instructions as check_instructions
from workgraph.agents.doctor_skills import check_path_shadowing as check_path_shadowing
from workgraph.agents.doctor_skills import check_skill_hygiene as check_skill_hygiene
from workgraph.agents.doctor_skills import check_skill_size as check_skill_size
from workgraph.agents.doctor_skills import check_skills as check_skills
from workgraph.agents.doctor_skills import description_limit as description_limit
from workgraph.agents.doctor_skills import load_rules as load_rules
from workgraph.agents.hooks import GUARD_MODULE as GUARD_MODULE
from workgraph.agents.hooks import hook_clients as hook_clients
from workgraph.agents.lessons import LESSONS_START as LESSONS_START
from workgraph.agents.lessons import READY_COUNT, list_lessons
from workgraph.agents.lint import INSTALLER_NAMES as INSTALLER_NAMES
from workgraph.agents.mcp_clients import load_registry
from workgraph.agents.todo import list_items
from workgraph.state import write_text_atomic

HUB_SCHEMA = 1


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
