# SPDX-License-Identifier: Apache-2.0
"""Secret-file permission watch (plan v3 D5, ADR-0068).

Some files hold secrets in clear text by design: an editor's settings file
with database connections, a generated MCP profile with resolved ``env_from``
values, a handoff capsule, the human-step queue. Each is registered here with
the mode it must keep (usually ``600``). Editors, extensions and sync tools
rewrite such files and can leave them group- or world-readable.

- :func:`registered` lists the files and their expected modes. Built-in rows
  plus ``files`` in ``~/.agents/mode-watch.json``.
- :func:`check` reports every file whose mode grants more than expected.
- :func:`tick` is what the watch daemon calls. With the watch **on**
  (``agents doctor --watch-modes on``) it restores the mode and logs the
  restore. With it **off** it posts one notification per file and state, and
  the hub review lists the file. It never raises.

Every restore is a line in ``~/.agents/mode-watch/log.jsonl``. File contents
are never read except for the editor settings check, which only decides
whether the file holds a connection secret.
"""

from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.state import append_text, write_text_atomic

TICK_SECONDS = 30.0
SECRET_MODE = 0o600

# Folders whose every regular file holds a secret (relative to home).
SECRET_DIRS: tuple[tuple[str, int, str], ...] = (
    (".local/share/workgraph/mcp-profiles", SECRET_MODE, "generated MCP profile"),
    (".local/state/workgraph/handoff", SECRET_MODE, "handoff capsule"),
)
# Single hub files that hold agent-pasted output or secret references.
SECRET_FILES: tuple[tuple[str, int, str], ...] = (
    (".agents/todo/queue.json", SECRET_MODE, "human-step queue"),
)


@dataclass(frozen=True, slots=True)
class WatchedFile:
    path: Path
    mode: int
    why: str


@dataclass(frozen=True, slots=True)
class ModeIssue:
    path: Path
    actual: int
    expected: int
    why: str

    def to_json(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "actual": f"{self.actual:o}",
            "expected": f"{self.expected:o}",
            "why": self.why,
        }


def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "mode-watch.json"


def state_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "mode-watch"


def log_path(paths: HubPaths) -> Path:
    return state_dir(paths) / "log.jsonl"


def load_config(paths: HubPaths) -> dict[str, Any]:
    path = config_path(paths)
    if not path.is_file():
        return {"enabled": False, "files": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"enabled": False, "files": []}
    if not isinstance(data, dict):
        return {"enabled": False, "files": []}
    data.setdefault("enabled", False)
    data.setdefault("files", [])
    return data


def set_enabled(paths: HubPaths, enabled: bool) -> dict[str, Any]:
    data = load_config(paths)
    data["enabled"] = bool(enabled)
    path = config_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")
    return data


def _editor_files(paths: HubPaths) -> list[WatchedFile]:
    """Editor settings files that hold a connection secret right now."""
    from workgraph.agents.secrets import scan_editor_settings

    seen: dict[Path, WatchedFile] = {}
    try:
        findings = scan_editor_settings(paths.home)
    except (OSError, ValueError):
        return []
    for f in findings:
        if f.key in ("settingsSync.ignoredSettings",):
            continue
        seen.setdefault(
            f.path, WatchedFile(f.path, SECRET_MODE, "editor settings with a secret")
        )
    return list(seen.values())


def registered(paths: HubPaths) -> list[WatchedFile]:
    """Every secret-holding file that exists, with its expected mode."""
    out: list[WatchedFile] = []
    for rel, mode, why in SECRET_DIRS:
        folder = paths.home / rel
        if folder.is_dir():
            out.extend(
                WatchedFile(p, mode, why)
                for p in sorted(folder.rglob("*"))
                if p.is_file() and not p.is_symlink()
            )
    for rel, mode, why in SECRET_FILES:
        path = paths.home / rel
        if path.is_file():
            out.append(WatchedFile(path, mode, why))
    out.extend(_editor_files(paths))
    for row in load_config(paths).get("files") or []:
        if not isinstance(row, dict) or not row.get("path"):
            continue
        path = Path(str(row["path"])).expanduser()
        if not path.is_absolute():
            path = paths.home / path
        try:
            mode = int(str(row.get("mode", "600")), 8)
        except ValueError:
            continue
        if path.is_file():
            out.append(WatchedFile(path, mode, str(row.get("why") or "user-listed")))
    unique: dict[Path, WatchedFile] = {}
    for item in out:
        unique.setdefault(item.path, item)
    return list(unique.values())


def _mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def check(paths: HubPaths) -> list[ModeIssue]:
    """Files whose mode grants a permission the expected mode does not."""
    issues = []
    for item in registered(paths):
        actual = _mode(item.path)
        if actual is not None and actual & ~item.mode:
            issues.append(ModeIssue(item.path, actual, item.mode, item.why))
    return issues


def _log(paths: HubPaths, record: dict[str, Any]) -> None:
    try:
        path = log_path(paths)
        path.parent.mkdir(parents=True, exist_ok=True)
        append_text(path, json.dumps(record) + "\n")
    except OSError:
        pass


def restore(paths: HubPaths, issues: list[ModeIssue]) -> list[ModeIssue]:
    """chmod each file back to its expected mode; return the ones restored."""
    done = []
    for issue in issues:
        try:
            os.chmod(issue.path, issue.expected)
        except OSError as exc:
            _log(paths, {**_stamp(), "action": "failed", **issue.to_json(),
                         "error": str(exc)})  # fmt: skip
            continue
        _log(paths, {**_stamp(), "action": "restored", **issue.to_json()})
        done.append(issue)
    return done


def _stamp() -> dict[str, str]:
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _notified_path(paths: HubPaths) -> Path:
    return state_dir(paths) / "notified.json"


def _default_notify(title: str, message: str) -> bool:
    from workgraph.agents.brief.macos import notify

    return notify(title, message)


def tick(
    paths: HubPaths, *, notify: Callable[[str, str], bool] | None = None
) -> dict[str, Any]:
    """One daemon pass. Never raises; returns what it did (for logs and tests)."""
    try:
        if not config_path(paths).is_file():
            # The developer has not chosen on/off yet: doctor and the hub
            # review still report the files; the daemon stays silent.
            return {"issues": 0, "restored": 0, "notified": 0, "configured": False}
        issues = check(paths)
        if not issues:
            _notified_path(paths).unlink(missing_ok=True)
            return {"issues": 0, "restored": 0, "notified": 0}
        if load_config(paths).get("enabled"):
            restored = restore(paths, issues)
            return {"issues": len(issues), "restored": len(restored), "notified": 0}
        # Off: tell the developer once per (file, mode) and leave the file alone.
        state_file = _notified_path(paths)
        try:
            seen = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        sent = 0
        send = notify or _default_notify
        for issue in issues:
            key = f"{issue.path}:{issue.actual:o}"
            if key in seen:
                continue
            send(
                "workgraph: secret file too open",
                f"{issue.path.name} is {issue.actual:o}, expected {issue.expected:o}. "
                "Fix: workgraph agents doctor --watch-modes on",
            )
            seen[key] = time.strftime("%Y-%m-%dT%H:%M:%S")
            _log(paths, {**_stamp(), "action": "notified", **issue.to_json()})
            sent += 1
        state_file.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(state_file, json.dumps(seen, indent=2) + "\n")
        return {"issues": len(issues), "restored": 0, "notified": sent}
    except Exception as exc:  # the daemon must never stop on this
        _report.exception("mode-watch", "tick", exc)
        return {"error": str(exc)}


class DaemonTicker:
    """Throttle :func:`tick` to once per :data:`TICK_SECONDS` in a busy loop."""

    def __init__(self, paths: HubPaths | None = None, every: float = TICK_SECONDS):
        self._paths = paths
        self._every = every
        self._last: float | None = None

    def __call__(self, now: float | None = None) -> dict[str, Any] | None:
        now = time.monotonic() if now is None else now
        if self._last is not None and now - self._last < self._every:
            return None
        self._last = now
        try:
            paths = self._paths or HubPaths.default()
        except Exception:  # c) no hub: nothing to watch this time, recorded
            from workgraph import report

            report.exception(
                "mode-watch", "find the hub", handled=report.Handled.FALLBACK
            )
            return None
        return tick(paths)


def review_lines(paths: HubPaths) -> list[str]:
    on = load_config(paths).get("enabled")
    fix = (
        "the daemon restores it on its next tick"
        if on
        else "`chmod {mode} '{path}'` or `workgraph agents doctor --watch-modes on`"
    )
    return [
        f"{paths.display(i.path)} ({i.why}) is {i.actual:o}, expected "
        f"{i.expected:o} -> " + fix.format(mode=f"{i.expected:o}", path=i.path)
        for i in check(paths)
    ]


def status(paths: HubPaths) -> dict[str, Any]:
    files = registered(paths)
    issues = check(paths)
    restores = 0
    if log_path(paths).is_file():
        restores = sum(
            1
            for line in log_path(paths).read_text(encoding="utf-8").splitlines()
            if '"restored"' in line
        )
    return {
        "enabled": bool(load_config(paths).get("enabled")),
        "watched": len(files),
        "too_open": [i.to_json() for i in issues],
        "restores_logged": restores,
        "config": str(config_path(paths)),
        "log": str(log_path(paths)),
    }
