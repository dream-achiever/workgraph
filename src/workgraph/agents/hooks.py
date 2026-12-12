# SPDX-License-Identifier: Apache-2.0
"""One hook registry pushed to every agent that supports hooks (ADR-0043).

``~/.agents/hooks.json`` holds client-neutral hooks::

    {"hooks": {"name": {"event": "prompt_submit", "command": "...",
                         "matcher": "*", "timeout": 5, "clients": ["claude"]}}}

``event`` is one of :data:`EVENTS`; each client gets its own event name and
entry shape. Sync is additive only: a command already present under the
client's event is never touched, and hooks other tools wrote (git-ai,
codegraph, gstack) are never removed or reordered.

Clients without a verified hook file format (Kiro, Copilot CLI) are not
written. VS Code (Copilot agent hooks) and Junie were verified for ADR-0068;
Codex only for its prompt event (``~/.codex/hooks.json``, so no guard there).
``clients.toml`` records each format and its source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.client_table import ClientDef, builtin_clients, load_clients
from workgraph.agents.context import HubPaths, SyncContext

EVENTS = (
    "prompt_submit",
    "pre_tool",
    "post_tool",
    "stop",
    "session_start",
    "pre_compact",
)
Entry = dict[str, Any]


@dataclass(frozen=True, slots=True)
class HookClient:
    name: str
    relpath: str
    style: str  # "nested": {matcher, hooks:[{type,command}]}; "flat": {command}
    events: dict[str, str]

    def path(self, paths: HubPaths) -> Path:
        return paths.home / self.relpath


def _hook_client(client: ClientDef) -> HookClient:
    assert client.hooks is not None
    h = client.hooks
    return HookClient(client.name, h.path, h.style, dict(h.events))


def hook_clients(paths: HubPaths) -> tuple[HookClient, ...]:
    """Clients with a verified hook format: built-in plus user table (ADR-0048)."""
    return tuple(_hook_client(c) for c in load_clients(paths).values() if c.hooks)


# Built-in hook clients only (no user additions).
HOOK_CLIENTS: tuple[HookClient, ...] = tuple(
    _hook_client(c) for c in builtin_clients().values() if c.hooks
)


def hooks_registry_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "hooks.json"


GUARD_MODULE = "workgraph.agents.guard"
TRIGGER_MODULE = "workgraph.agents.trigger"
SESSION_MODULE = "workgraph.agents.review"
HANDOFF_MODULE = "workgraph.agents.handoff.hook"
# handoff hook event -> hub event (ADR-0064)
HANDOFF_EVENTS = {
    "prompt": "prompt_submit",
    "precompact": "pre_compact",
    "session-start": "session_start",
}
# A hand-rolled handoff hook already in a client's settings: keep it, add none.
LEGACY_HANDOFF = "context-handoff hook"


def guard_command(home: Path | None = None, module: str = GUARD_MODULE) -> str:
    """Command that runs the production-safety guard (ADR-0045).

    Prefers the interpreter of the ``uv tool`` install of workgraph: that path
    is stable across updates and reinstalls, and a checkout's ``.venv`` is not
    (a deleted ``.venv`` would make the hook fail, and a failing hook allows
    the call). Falls back to however ``workgraph`` resolves. Either way it runs
    the module directly, which starts faster than the full CLI.
    """
    import sys

    from workgraph.daemon import resolve_workgraph_executable

    tool_python = (home or Path.home()) / ".local/share/uv/tools/workgraph/bin/python"
    if tool_python.exists():
        python = str(tool_python)
    else:
        exe = resolve_workgraph_executable()
        sibling = Path(exe[0]).parent / "python"
        python = (
            exe[0]
            if len(exe) > 1
            else (str(sibling) if sibling.exists() else sys.executable)
        )
    quoted = f"'{python}'" if " " in python else python
    return f"{quoted} -m {module} --client {{client}}"


def builtin_hooks(ctx: SyncContext) -> dict[str, Entry]:
    """Hooks workgraph itself keeps in place. ``guard.json`` can turn them off."""
    from workgraph.agents.trigger import load_triggers

    hooks: dict[str, Entry] = {}
    policy_path = ctx.paths.agents_dir / "guard.json"
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        policy = policy if isinstance(policy, dict) else {}
    except (OSError, ValueError):
        policy = {}
    session_clients = [
        c.name for c in hook_clients(ctx.paths) if "session_start" in c.events
    ]
    if session_clients and policy.get("session_hook", True) is not False:
        # B2: open human steps, lessons and unfinished work at session start.
        hooks["workgraph-session"] = {
            "event": "session_start",
            "command": guard_command(ctx.paths.home, SESSION_MODULE),
            "timeout": 10,
            "managed": SESSION_MODULE,
            "clients": session_clients,
        }
    if load_triggers(ctx.paths.home):
        hooks["workgraph-triggers"] = {
            "event": "prompt_submit",
            "command": guard_command(ctx.paths.home, TRIGGER_MODULE),
            "timeout": 10,
            "managed": TRIGGER_MODULE,
            "clients": [c.name for c in hook_clients(ctx.paths)],
        }
    hooks.update(handoff_hooks(ctx))
    if policy.get("enabled") is False:
        return hooks
    return {
        **hooks,
        "workgraph-guard": {
            "event": "pre_tool",
            "command": guard_command(ctx.paths.home),
            "matcher": "*",
            "timeout": 10,
            "managed": GUARD_MODULE,
            "clients": [c.name for c in hook_clients(ctx.paths)],
        },
    }


def handoff_hooks(ctx: SyncContext) -> dict[str, Entry]:
    """Chat-handoff hooks (E1) for clients that have a transcript reader.

    Off when ``~/.agents/handoff.json`` says ``"hooks": false``. Clients with
    no reader or no matching event get only the managed rule.
    """
    from workgraph.agents.handoff import config as handoff_config
    from workgraph.agents.handoff.transcript import reader_for

    if not handoff_config.load(ctx.paths.home).get("hooks", True):
        return {}
    out: dict[str, Entry] = {}
    clients = [c for c in hook_clients(ctx.paths) if reader_for(c.name)]
    for event, hub_event in HANDOFF_EVENTS.items():
        names = [c.name for c in clients if hub_event in c.events]
        if not names:
            continue
        out[f"workgraph-handoff-{event}"] = {
            "event": hub_event,
            "command": f"{guard_command(ctx.paths.home, HANDOFF_MODULE)} {event}",
            "timeout": 10,
            "managed": f"-m {HANDOFF_MODULE} ",
            "skip_if": f"{LEGACY_HANDOFF} {event}",
            "clients": names,
        }
    return out


def load_hooks(ctx: SyncContext) -> dict[str, Entry]:
    """Registry hooks plus built-ins, by name. Bad entries are warned about."""
    return {**builtin_hooks(ctx), **_load_registry(ctx)}


def _load_registry(ctx: SyncContext) -> dict[str, Entry]:
    path = hooks_registry_path(ctx.paths)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8")).get("hooks", {})
    except (ValueError, AttributeError) as exc:
        ctx.warn(f"skip {ctx.paths.display(path)}: {exc}")
        return {}
    good: dict[str, Entry] = {}
    for name, hook in raw.items() if isinstance(raw, dict) else []:
        if (
            isinstance(hook, dict)
            and hook.get("event") in EVENTS
            and isinstance(hook.get("command"), str)
            and hook["command"].strip()
        ):
            good[name] = hook
        else:
            ctx.warn(f"hooks.json: '{name}' needs event in {EVENTS} and a command")
    return good


def _entry(client: HookClient, hook: Entry) -> Entry:
    if client.style == "flat":
        return {"command": hook["command"]}
    inner: Entry = {"type": "command", "command": hook["command"]}
    if hook.get("timeout"):
        inner["timeout"] = hook["timeout"]
    entry: Entry = {"hooks": [inner]}
    if hook["event"] not in ("prompt_submit", "session_start", "pre_compact"):
        entry["matcher"] = hook.get("matcher", "*")
    return entry


def _commands(group: Any) -> list[str]:
    if not isinstance(group, dict):
        return []
    out = [group["command"]] if isinstance(group.get("command"), str) else []
    for inner in group.get("hooks", []):
        if isinstance(inner, dict) and isinstance(inner.get("command"), str):
            out.append(inner["command"])
    return out


def _section(data: Entry, client: HookClient) -> Entry | None:
    """The dict holding event lists: ``data['hooks']``, or the top level for a
    Cursor file that already keeps events there."""
    if isinstance(data.get("hooks"), dict):
        return data["hooks"]  # type: ignore[no-any-return]
    if client.style == "flat" and any(e in data for e in client.events.values()):
        return data
    section: Entry = {}
    data["hooks"] = section
    if client.style == "flat":
        data.setdefault("version", 1)
    return section


def sync_hook_client(
    ctx: SyncContext, hooks: dict[str, Entry], client: HookClient
) -> None:
    path = client.path(ctx.paths)
    shown = ctx.paths.display(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        ctx.warn(f"skip {shown}: {exc} (JSONC? edit by hand)")
        return
    if not isinstance(data, dict):
        ctx.warn(f"skip {shown}: not a JSON object")
        return
    added: list[str] = []
    replaced: list[str] = []
    section: Entry | None = None
    for name, hook in hooks.items():
        allowed = hook.get("clients")
        if allowed is not None and client.name not in allowed:
            continue
        command = hook["command"].replace("{client}", client.name)
        event = client.events.get(hook["event"])
        if event is None:
            continue  # this client has no such event (e.g. session_start)
        existing = (section if section is not None else data.get("hooks", data)).get(
            event, []
        )
        if any(command in _commands(g) for g in existing):
            continue
        legacy = hook.get("skip_if")
        if legacy and any(legacy in c for g in existing for c in _commands(g)):
            continue  # a hand-rolled hook already does this job
        if section is None:
            section = _section(data, client)
        assert section is not None
        marker = hook.get("managed")
        if marker:
            # A reinstall can move the executable: drop our own stale entry
            # instead of leaving two guards (or a dead one) behind.
            kept = [
                g
                for g in section.get(event, [])
                if not any(marker in c and c != command for c in _commands(g))
            ]
            if len(kept) != len(section.get(event, [])):
                section[event] = kept
                replaced.append(name)
        section.setdefault(event, []).append(
            _entry(client, {**hook, "command": command})
        )
        added.append(name)
    if added and ctx.write_text(path, json.dumps(data, indent=2) + "\n"):
        ctx.change(f"hooks {client.name}: +{', '.join(added)}")
    state = ("+" + ", ".join(added)) if added else "up to date"
    if replaced:
        state += f" (replaced stale {', '.join(replaced)})"
    ctx.log(f"{'hooks':10} {shown}: {state}")


def sync_hooks(ctx: SyncContext) -> None:
    from workgraph.agents import hook_prune

    hooks = load_hooks(ctx)
    # hooks the developer listed to keep gone (hook_prune; none by default)
    patterns, plugins = hook_prune.load_removals(hooks_registry_path(ctx.paths))
    if not hooks and not (patterns or plugins):
        return
    for client in hook_clients(ctx.paths):
        # Only touch clients that are installed (their config dir exists)
        # and that the developer lets the hub manage (hub.json, plan E7).
        if client.path(ctx.paths).parent.is_dir() and ctx.manages(client.name):
            for path in hook_prune.hook_files(client.path(ctx.paths)):
                hook_prune.prune_file(
                    ctx,
                    path,
                    patterns,
                    plugins if client.name == "claude" else [],
                    label=client.name,
                )
            if hooks:
                sync_hook_client(ctx, hooks, client)
