# SPDX-License-Identifier: Apache-2.0
"""Prompt triggers as data (ADR-0053).

``~/.agents/hooks.json`` may hold a ``triggers`` section::

    {"triggers": {
       "issue-triage": {
         "pattern": "\\\\b(OPS|INC)-[0-9]+\\\\b",
         "message": "Issue key(s) {matches}: load the triage skill first.",
         "ignore_paths": true,
         "ignore_agent_output": true,
         "case_sensitive": true
       }}}

When any trigger exists, ``agents sync`` installs one managed
``prompt_submit`` hook in every client that has hooks:
``python -m workgraph.agents.trigger --client <name>``. It reads the client's
hook JSON on stdin, looks only at the prompt, and prints the message of every
trigger that matches. No network, no LLM; any error prints nothing and exits
0, so a broken trigger never blocks a prompt.

Before matching, it removes what is not the developer's own words — the
cause of real false positives in the field:

- ``ignore_agent_output``: agent hand-backs and notices clients inject as a
  prompt (``<agent-message>``, ``<task-notification>``, ``<system-reminder>``,
  pasted-content blocks, "[Subagent hand-back]" / system notifications);
- ``ignore_paths``: path-like tokens, URLs and bare file names, so an issue key
  inside ``rca/OPS-12.md`` does not fire.

Repo-scoped reminders (plan v2 follow-up): a trigger may list ``repos``
(folders, ``~`` allowed). It then fires only for prompts given inside one of
them (the hook's ``cwd``, Cursor's ``workspace_roots``, else the process
folder), and ``pattern`` becomes optional: without one it fires on every
prompt the developer types there (never on agent hand-backs or notifications).
``"first": true`` prints it before every other trigger's message. Manage them
with ``workgraph agents trigger add|list|remove`` (human-only in the guard:
a trigger injects text into prompts).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

MAX_MESSAGE = 2000
_AGENT_BLOCKS = (
    "agent-message",
    "task-notification",
    "system-reminder",
    "pasted_content",
)
_FILE_SUFFIXES = r"md|json|ya?ml|txt|log|java|kt|py|ts|tsx|js|go|rb|rs|sql|xml|toml"


def triggers_path(home: Path) -> Path:
    return home / ".agents" / "hooks.json"


def load_triggers(home: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(triggers_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("triggers") if isinstance(data, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for name, spec in (raw or {}).items():
        if not isinstance(spec, dict) or not isinstance(spec.get("message"), str):
            continue
        repos = spec.get("repos")
        scoped = isinstance(repos, list) and any(isinstance(r, str) for r in repos)
        pattern = spec.get("pattern")
        if pattern is None and not scoped:
            continue  # an unscoped trigger needs a pattern
        if pattern is not None:
            if not isinstance(pattern, str):
                continue
            try:
                re.compile(pattern)
            except re.error:
                continue
        out[str(name)] = spec
    return out


def _inside(cwd: Path, repos: list[Any]) -> bool:
    try:
        here = cwd.expanduser().resolve()
    except OSError:
        return False
    for raw in repos:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            root = Path(raw).expanduser().resolve()
        except OSError:
            continue
        if here == root or root in here.parents:
            return True
    return False


def _hub_home() -> Path:
    from workgraph.agents.context import HubPaths

    return HubPaths.default().home


def clean_prompt(prompt: str, *, ignore_paths: bool, ignore_agent_output: bool) -> str:
    text = prompt
    if ignore_agent_output:
        for tag in _AGENT_BLOCKS:
            text = re.sub(rf"<{tag}\b[^>]*>.*?</{tag}>", " ", text, flags=re.S)
        if "[Subagent hand-back]" in text or text.lstrip().startswith(
            "[SYSTEM NOTIFICATION"
        ):
            return ""
    if ignore_paths:
        text = re.sub(r"\S*[/\\]\S*", " ", text)
        text = re.sub(rf"\S+\.({_FILE_SUFFIXES})\b", " ", text, flags=re.I)
    return text


def match_triggers(
    prompt: str,
    triggers: dict[str, dict[str, Any]],
    cwd: Path | None = None,
) -> list[str]:
    """The message of every trigger that matches, ``{matches}`` filled in.

    ``first`` triggers come before the rest; otherwise the file's order.
    """
    first: list[str] = []
    rest: list[str] = []
    for spec in triggers.values():
        repos = spec.get("repos")
        scope = repos if isinstance(repos, list) else []
        if scope and (cwd is None or not _inside(cwd, scope)):
            continue
        text = clean_prompt(
            prompt,
            ignore_paths=bool(spec.get("ignore_paths", True)),
            ignore_agent_output=bool(spec.get("ignore_agent_output", True)),
        )
        pattern = spec.get("pattern")
        if pattern is None:
            if not text.strip():
                continue  # an agent hand-back or notification, not a prompt
            message = spec["message"][:MAX_MESSAGE]
        else:
            flags = 0 if spec.get("case_sensitive", True) else re.I
            found = sorted({m.group(0) for m in re.finditer(pattern, text, flags)})
            if not found:
                continue
            message = spec["message"].replace("{matches}", ", ".join(found))
            message = message[:MAX_MESSAGE]
        (first if spec.get("first") else rest).append(message)
    return first + rest


def prompt_cwd(payload: dict[str, Any]) -> Path:
    """Where the prompt was typed: the hook's ``cwd``, Cursor's first
    ``workspace_roots`` entry, else this process's folder."""
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        return Path(cwd)
    roots = payload.get("workspace_roots")
    if isinstance(roots, list) and roots and isinstance(roots[0], str):
        return Path(roots[0])
    return Path.cwd()


# ---- managing triggers (``workgraph agents trigger``) -------------------------
def _load_registry(home: Path) -> dict[str, Any]:
    path = triggers_path(home)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return data


def _save_registry(home: Path, data: dict[str, Any]) -> None:
    from workgraph.agents.context import HubPaths, SyncContext

    path = triggers_path(home)
    SyncContext(HubPaths(home)).write_text(path, json.dumps(data, indent=2) + "\n")


def add_trigger(
    home: Path,
    name: str,
    message: str,
    *,
    pattern: str | None = None,
    repos: list[str] | None = None,
    first: bool = False,
    case_sensitive: bool = True,
) -> dict[str, Any]:
    """Add or replace one trigger in ``~/.agents/hooks.json``."""
    from workgraph.agents.secrets import looks_secret

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ValueError("trigger names may use letters, digits, '.', '_' and '-'")
    message = message.strip()
    if not message or len(message) > MAX_MESSAGE:
        raise ValueError(f"message must be 1-{MAX_MESSAGE} characters")
    if looks_secret(message):
        raise ValueError("message looks like it contains a secret")
    if pattern is not None:
        re.compile(pattern)
    if pattern is None and not repos:
        raise ValueError("give --pattern, --repo, or both")
    spec: dict[str, Any] = {"message": message}
    if pattern is not None:
        spec["pattern"] = pattern
        spec["case_sensitive"] = case_sensitive
    if repos:
        spec["repos"] = list(repos)
    if first:
        spec["first"] = True
    data = _load_registry(home)
    triggers = data.setdefault("triggers", {})
    if not isinstance(triggers, dict):
        raise ValueError("hooks.json: 'triggers' must be an object")
    triggers[name] = spec
    _save_registry(home, data)
    return spec


def remove_trigger(home: Path, name: str) -> bool:
    data = _load_registry(home)
    triggers = data.get("triggers")
    if not isinstance(triggers, dict) or name not in triggers:
        return False
    del triggers[name]
    _save_registry(home, data)
    return True


def add_trigger_parser(asub: Any) -> None:
    trig = asub.add_parser(
        "trigger", help="Prompt triggers and repo reminders (developer only)"
    )
    tsub = trig.add_subparsers(dest="trigger_command", required=True)
    tadd = tsub.add_parser("add", help="Add or replace a trigger")
    tadd.add_argument("name")
    tadd.add_argument("--message", required=True, help="Text shown to the agent")
    tadd.add_argument("--pattern", default=None, help="Regex on the prompt")
    tadd.add_argument(
        "--repo",
        action="append",
        default=[],
        help="Only inside this folder (repeatable); without --pattern: every prompt",
    )
    tadd.add_argument("--first", action="store_true", help="Show before other triggers")
    tadd.add_argument("--case-insensitive", action="store_true")
    tsub.add_parser("list", help="Triggers in ~/.agents/hooks.json")
    trm = tsub.add_parser("remove", help="Remove a trigger")
    trm.add_argument("name")


def cmd_trigger(args: Any, paths: Any) -> int:
    from workgraph.agents.resync import run_sync

    home = paths.home
    sub = args.trigger_command
    if sub == "list":
        triggers = load_triggers(home)
        if not triggers:
            print("no triggers")
        for name, spec in triggers.items():
            scope = ", ".join(spec.get("repos") or []) or "everywhere"
            when = f"/{spec['pattern']}/" if spec.get("pattern") else "every prompt"
            flag = " first" if spec.get("first") else ""
            print(f"{name}{flag}: {when} in {scope}")
            print(f"    {spec['message']}")
        return 0
    if sub == "add":
        add_trigger(
            home,
            args.name,
            args.message,
            pattern=args.pattern,
            repos=[str(Path(r).expanduser().resolve()) for r in args.repo],
            first=args.first,
            case_sensitive=not args.case_insensitive,
        )
        print(f"trigger {args.name} saved")
    elif not remove_trigger(home, args.name):
        print(f"no trigger {args.name}")
        return 1
    else:
        print(f"trigger {args.name} removed")
    report = run_sync(paths, projects=False)  # installs or drops the prompt hook
    for change in report.changes:
        print(f"  {change}")
    return 0


# Clients that read only JSON from a prompt hook (VS Code agent hooks): the
# messages go out as hookSpecificOutput.additionalContext, not plain text.
JSON_CONTEXT_CLIENTS = {"vscode"}


def _client(argv: list[str] | None) -> str:
    args = list(argv or [])
    if "--client" in args and args.index("--client") + 1 < len(args):
        return args[args.index("--client") + 1]
    return ""


def main(argv: list[str] | None = None) -> int:
    client = _client(argv)
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        prompt = payload.get("prompt") or payload.get("user_prompt") or ""
        if isinstance(prompt, str) and prompt:
            triggers = load_triggers(_hub_home())
            messages = match_triggers(prompt, triggers, prompt_cwd(payload))
            if messages and client in JSON_CONTEXT_CLIENTS:
                context = "\n".join(messages)
                out = {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": context,
                    }
                }
                print(json.dumps(out))
            else:
                for message in messages:
                    print(message)
    except Exception:  # c) a prompt hook must never block the prompt: record it
        from workgraph import report

        report.exception(
            "trigger-hook",
            "match prompt triggers",
            handled=report.Handled.HOOK_MUST_NOT_BLOCK,
        )
        return 0
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
