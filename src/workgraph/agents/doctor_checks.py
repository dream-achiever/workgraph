# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (one-line Finding(...) entries read better unwrapped)
"""Doctor findings and the runtime checks: hooks, local models, launchers, MCP
servers and their health and risk, and the guard log.

Split out of :mod:`workgraph.agents.doctor` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import report as _report
from workgraph.agents.client_table import load_clients
from workgraph.agents.clientset import load_enabled
from workgraph.agents.context import HubPaths
from workgraph.agents.hooks import GUARD_MODULE, _commands, hook_clients
from workgraph.agents.hub import feature_hooks
from workgraph.agents.mcp_clients import _expand, load_registry

GUARD_WINDOW_DAYS = 7


@dataclass(frozen=True)
class Finding:
    level: str  # error | warn | info
    area: str
    message: str
    fix: str = ""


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
    try:
        enabled = load_enabled(paths)
    except (ValueError, OSError) as exc:
        out.append(
            Finding(
                "error",
                "hub",
                f"hub.json unreadable: {exc}",
                "fix it or run `workgraph agents init`",
            )
        )
        enabled = None
    for client in hook_clients(paths):
        path = client.path(paths)
        if not path.parent.is_dir():
            continue
        if enabled is not None and client.name not in enabled:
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
        has_tool_hook = "pre_tool" in client.events
        if (
            not policy_off
            and has_tool_hook
            and not any(GUARD_MODULE in c for c in commands)
        ):
            out.append(
                Finding(
                    "error",
                    "guard",
                    f"{client.name}: production guard is not installed",
                    "workgraph agents sync",
                )
            )
    for definition in load_clients(paths).values():
        # A client that runs MCP tools but has no verified tool-call hook
        # (Codex: prompt hook only, so still no guard).
        guarded = definition.hooks is not None and "pre_tool" in definition.hooks.events
        if guarded or definition.mcp is None:
            continue
        name = definition.name
        if enabled is not None and name not in enabled:
            continue
        if definition.is_installed(paths):
            out.append(
                Finding(
                    "warn",
                    "guard",
                    f"{name}: installed but has no guard (no verified tool-call hook)",
                    "relies on the AGENTS.md safety rules; avoid prod access from it",
                )
            )
    return out


def _guard_built() -> float:
    """When the guard code that runs now was written (install or edit time)."""
    from workgraph.agents import guard

    try:
        return Path(guard.__file__).stat().st_mtime
    except OSError:
        return 0.0


def check_guard_log(paths: HubPaths) -> list[Finding]:
    out: list[Finding] = []
    folder = paths.agents_dir / "guard"
    cutoff = time.time() - GUARD_WINDOW_DAYS * 86400
    errors = folder / "errors.log"
    if errors.is_file() and errors.stat().st_mtime > cutoff:
        last = errors.read_text(errors="replace").strip().splitlines()[-1][:160]
        try:  # lines start "YYYY-MM-DD HH:MM:SS"
            when = time.mktime(time.strptime(last[:19], "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            when = errors.stat().st_mtime
        if when > _guard_built():
            out.append(
                Finding(
                    "error",
                    "guard",
                    f"guard failed open recently: {last}",
                    f"see {paths.display(errors)}",
                )
            )
        else:  # the guard code running now is newer than the error
            out.append(
                Finding(
                    "info",
                    "guard",
                    f"guard failed open before the current build: {last}",
                    "an error again after this build is reported as an error",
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


def check_mcp_health(paths: HubPaths) -> list[Finding]:
    """Last ``agents mcp test`` result per registered stdio server (ADR-0050)."""
    from workgraph.agents.mcp_probe import (
        FAILED,
        UNREACHABLE,
        entry_sha,
        load_health,
    )

    try:
        servers = load_registry(paths).servers
    except (ValueError, OSError):
        return []
    health = load_health(paths)
    out: list[Finding] = []
    untested = []
    for name, entry in sorted(servers.items()):
        if "command" not in entry:
            continue
        record = health.get(name)
        if record is None:
            untested.append(name)
            continue
        when = record.get("checked_at", "?")
        if record.get("entry_sha") != entry_sha(entry):
            out.append(
                Finding(
                    "info",
                    "mcp",
                    f"{name}: changed since its last test ({when})",
                    f"workgraph agents mcp test {name}",
                )
            )
        elif record.get("status") == FAILED:
            out.append(
                Finding(
                    "warn",
                    "mcp",
                    f"{name}: last test failed ({when}): {record.get('error', '')}",
                    f"workgraph agents mcp test {name}",
                )
            )
        elif record.get("status") == UNREACHABLE:
            out.append(
                Finding(
                    "info",
                    "mcp",
                    f"{name}: unreachable at last test ({when}): "
                    f"{record.get('error', '')}",
                    "connect the network it needs, then test again",
                )
            )
        elif record.get("flaky"):
            out.append(
                Finding("info", "mcp", f"{name}: answered only on retry ({when})")
            )
    if untested:
        out.append(
            Finding(
                "info",
                "mcp",
                f"{len(untested)} stdio server(s) never tested: "
                f"{', '.join(untested[:8])}{' ...' if len(untested) > 8 else ''}",
                "workgraph agents mcp test",
            )
        )
    return out


def check_mcp_risk(paths: HubPaths) -> list[Finding]:
    from workgraph.agents.mcp_admin import client_scope, is_production, risk

    try:
        servers = load_registry(paths).servers
    except (ValueError, OSError):
        return []
    out: list[Finding] = []
    for name, entry in sorted(servers.items()):
        block = risk(entry)
        if not block:
            continue
        if block.get("access") == "read-write" and is_production(entry):
            out.append(
                Finding(
                    "error",
                    "mcp",
                    f"{name}: read-write access to a production environment",
                    "use read-only credentials or remove the server",
                )
            )
        elif block.get("enforced_by") == "label-only" and client_scope(entry) == "all":
            out.append(
                Finding(
                    "warn",
                    "mcp",
                    f"{name}: read-only only by label, exported to clients "
                    "without a guard",
                    'set "clients": "guarded-only" in its workgraph block',
                )
            )
    return out


def _script_shell(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            first = handle.readline(200).decode("utf-8", "replace")
    except OSError:
        return None
    if not first.startswith("#!"):
        return None
    words = first[2:].split()
    shell = (
        Path(words[-1] if words and words[0].endswith("env") else words[0]).name
        if words
        else ""
    )
    return shell if shell in {"sh", "bash", "zsh"} else None


def check_launchers(paths: HubPaths) -> list[Finding]:
    """Shell launchers the registry runs: syntax, and mode if they fetch secrets."""
    try:
        servers = load_registry(paths).servers
    except (ValueError, OSError):
        return []
    out: list[Finding] = []
    seen: set[Path] = set()
    for name, entry in sorted(servers.items()):
        command = entry.get("command")
        if not isinstance(command, str):
            continue
        path = Path(_expand(command, paths.home))
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        shell = _script_shell(path)
        if shell is None:
            continue
        exe = shutil.which(shell) or next(
            (c for c in (f"/bin/{shell}", f"/usr/bin/{shell}") if Path(c).exists()),
            None,
        )
        if exe:
            import subprocess

            done = subprocess.run(
                [exe, "-n", str(path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if done.returncode != 0:
                first = (done.stderr or "").strip().splitlines()[:1]
                out.append(
                    Finding(
                        "error",
                        "mcp",
                        f"{name}: launcher {paths.display(path)} has a syntax "
                        f"error: {first[0] if first else done.returncode}",
                        "fix the script",
                    )
                )
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(
            r"(?i)secret|security find-|keychain|password|get-secret", text
        ) and (path.stat().st_mode & 0o077):
            out.append(
                Finding(
                    "warn",
                    "mcp",
                    f"{name}: launcher {paths.display(path)} handles secrets and is "
                    "readable by others",
                    f"chmod 700 {paths.display(path)}",
                )
            )
    return out


def _models_status(paths: HubPaths) -> dict[str, Any]:
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.localmodels.manage import status

    return status(paths, make_runtime(paths))


def _models_in_use(
    paths: HubPaths, models: list[dict[str, Any]]
) -> dict[str, list[str]]:
    """Model name -> features that pick it outside the router (study, evolve).

    Both pick their own writer/reviewer/embedder (any size), so a model over the
    router's budget can still be the study writer; uninstalling it would break
    the daily cards. Unreadable configs count as "uses nothing"."""
    from workgraph.agents.hub import evolve_config as evolve_cfg
    from workgraph.agents.hub import study_config as study_cfg

    pick = feature_hooks.load("study.models").pick

    installed = [
        {"name": m["name"], "size": int(float(m.get("gb") or 0) * 1e9)} for m in models
    ]
    out: dict[str, list[str]] = {}
    for feature, load in (("study", study_cfg.load), ("evolve", evolve_cfg.load)):
        try:
            roles = pick(installed, load(paths).models)
        except Exception:  # c) no chat model, broken config: nothing in use
            from workgraph import report

            report.exception(
                "doctor", f"pick {feature} models", handled=report.Handled.ISOLATE
            )
            continue
        for role in ("writer", "reviewer", "embedder"):
            name = getattr(roles, role)
            if name:
                out.setdefault(name, []).append(f"{feature} {role}")
    return out


def check_models(
    paths: HubPaths, status_fn: Any = None, in_use_fn: Any = None
) -> list[Finding]:
    """Local models (ADR-0061): runtime reachable, nothing installed that the
    router must skip (over budget, licence not accepted), every delegable task
    kind routed. Battery-off and disabled kinds are choices, not problems.
    A model the router skips but study/evolve use is info, never "uninstall"."""
    try:
        st = (status_fn or _models_status)(paths)
    except Exception as exc:  # a broken settings file is a finding
        _report.exception("doctor", "check_models", exc)
        return [
            Finding("warn", "models", f"local model status failed: {exc}",
                    "workgraph agents models status")
        ]  # fmt: skip
    rt = st.get("runtime") or {}
    if not rt.get("reachable"):
        return [
            Finding("info", "models",
                    f"no local model runtime at {rt.get('url')} (optional; nothing is delegated)",
                    "ollama serve  # or set WORKGRAPH_MODELS_URL")
        ]  # fmt: skip
    out = []
    models = st.get("models") or []
    skipped = [m for m in models if not m.get("allowed")]
    in_use = (in_use_fn or _models_in_use)(paths, models) if skipped else {}
    for m in skipped:
        users = in_use.get(m["name"])
        if users:
            out.append(
                Finding("info", "models",
                        f"{m['name']} ({m['gb']} GB) is over the {st.get('budget_gb')} GB "
                        f"delegate budget, so the router skips it; used by {', '.join(users)}",
                        "keep it; to free RAM pin smaller models in ~/.agents/study/config.json "
                        "and ~/.agents/evolve/config.json (models.writer) first")
            )  # fmt: skip
            continue
        out.append(
            Finding("warn", "models",
                    f"{m['name']} ({m['gb']} GB, {m['licence']}) is over the "
                    f"{st.get('budget_gb')} GB budget or its licence is not accepted; "
                    "nothing uses it (router, study, evolve)",
                    f"workgraph agents models uninstall {m['name']}  # or edit "
                    "max_model_gb / accept_licences in ~/.agents/models.json")
        )  # fmt: skip
    unrouted = sorted(
        kind
        for kind, r in (st.get("routes") or {}).items()
        if r.get("delegable")
        and not r.get("model")
        and not any(w in r.get("reason", "") for w in ("disabled", "battery"))
    )
    if unrouted:
        out.append(
            Finding("warn", "models",
                    f"no allowed local model for task kind(s): {', '.join(unrouted)}",
                    "workgraph agents models status  # then: workgraph agents models install <name>")
        )  # fmt: skip
    return out
