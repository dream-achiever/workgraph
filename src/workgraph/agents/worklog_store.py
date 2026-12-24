# SPDX-License-Identifier: Apache-2.0
"""Work-item storage: the item files and their lock, ids and stamps, claims, and
the rendered list of open items each save writes.

Split out of :mod:`workgraph.agents.worklog` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import datetime as dt
import errno
import fcntl
import json
import os
import re
import subprocess
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import looks_secret
from workgraph.state import read_json, write_text_atomic

CLAIM_HOURS = 2


MAX_TITLE = 200


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


_PROJECT_RE = re.compile(r"[^A-Za-z0-9_.-]")


# The hub folder is one fixed project; older names written by hand or by the
# folder name are aliases of it (product plan v3 D1.4).
HUB_PROJECT = "hub"


HUB_ALIASES = frozenset({"agents", ".agents", "agent-hub"})


def worklog_root(paths: HubPaths) -> Path:
    """The folder that holds one sub-folder per project."""
    return paths.agents_dir / "worklog"


def _now(now: dt.datetime | None) -> dt.datetime:
    moment = now or clock.local()
    return moment.astimezone() if moment.tzinfo is None else moment


def _stamp(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _parse(stamp: str) -> dt.datetime | None:
    if not stamp:
        return None
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return moment.astimezone() if moment.tzinfo is None else moment


def agent_name(env: Mapping[str, str] | None = None) -> str:
    """Who is calling: $WORKGRAPH_AGENT, $HANDOFF_AGENT, else guessed from env."""
    env = os.environ if env is None else env
    for key in ("WORKGRAPH_AGENT", "HANDOFF_AGENT"):
        if env.get(key):
            return _clean("agent name", env[key], 60)
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    for prefix, name in (
        ("CURSOR_", "cursor"),
        ("CODEX_", "codex"),
        ("GEMINI_", "gemini"),
    ):
        if any(k.startswith(prefix) for k in env):
            return name
    if env.get("COPILOT_AGENT") or env.get("GITHUB_COPILOT"):
        return "copilot"
    if any("JUNIE" in k for k in env):
        return "junie"
    if any(k.startswith("KIRO") for k in env):
        return "kiro"
    return "unknown"


def _git(cwd: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def safe_project(name: str) -> str:
    """A project name that is safe to use as a folder name."""
    cleaned = _PROJECT_RE.sub("-", name.strip()).strip(".")
    if not cleaned:
        raise ValueError("project name is empty")
    return cleaned


def _alias(name: str) -> str:
    return HUB_PROJECT if name.lower() in HUB_ALIASES else name


def _inside(folder: Path, root: Path) -> bool:
    try:
        folder.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _clean(label: str, text: str, limit: int, *, required: bool = True) -> str:
    text = " ".join(str(text).split())
    if not text:
        if required:
            raise ValueError(f"{label} is empty")
        return ""
    if len(text) > limit:
        raise ValueError(f"{label} is over {limit} characters")
    if _CONTROL_RE.search(text):
        raise ValueError(f"{label} has control characters")
    if looks_secret(text):
        raise ValueError(
            f"{label} looks like it contains a secret; refer to where it is "
            "kept (an env var, the Keychain, a secret name) instead"
        )
    return text


def _check_id(iid: str) -> str:
    if not _ID_RE.match(iid):
        raise ValueError(f"{iid!r} is not a work item id")
    return iid


@contextmanager
def _locked(paths: HubPaths) -> Generator[None]:
    """One lock for the whole log, the same file the old script locks."""
    root = worklog_root(paths)
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write(path: Path, text: str) -> None:
    write_text_atomic(path, text, mode=0o600)


def _load(path: Path) -> dict[str, Any]:
    data = read_json(path, default=None)  # broken: set aside and reported
    if data is None and not path.exists():
        raise FileNotFoundError(errno.ENOENT, "no such work item", str(path))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    for key in ("done", "next", "gaps", "files", "notes", "history"):
        if not isinstance(data.get(key), list):
            data[key] = []
    data.setdefault("status", "open")
    data.setdefault("title", path.stem)
    data.setdefault("id", path.stem)
    return data


def _find(paths: HubPaths, iid: str) -> Path:
    _check_id(iid)
    root = worklog_root(paths)
    hits = sorted(root.glob(f"*/{iid}.json")) if root.is_dir() else []
    if not hits:
        raise ValueError(f"no work item {iid}")
    return hits[0]


def _save(path: Path, item: dict[str, Any], moment: dt.datetime) -> None:
    item["updated"] = _stamp(moment)
    _write(path, json.dumps(item, indent=2) + "\n")
    render_open(path.parent, moment)


def _text(entry: object) -> str:
    return str(entry.get("text", "")) if isinstance(entry, dict) else str(entry)


def claim_expiry(item: Mapping[str, Any]) -> dt.datetime | None:
    """When the current claim ends: ``claimed_at`` + 2 h, else ``claim_expires``."""
    claimed = _parse(str(item.get("claimed_at") or ""))
    if claimed is not None:
        return claimed + dt.timedelta(hours=CLAIM_HOURS)
    return _parse(str(item.get("claim_expires") or ""))


def claim_live(item: Mapping[str, Any], now: dt.datetime | None = None) -> bool:
    """True while someone holds a claim on the item that has not expired."""
    if not item.get("owner") or item.get("status") == "done":
        return False
    expiry = claim_expiry(item)
    return expiry is not None and expiry > _now(now)


def _set_claim(item: dict[str, Any], owner: str, moment: dt.datetime) -> None:
    item["owner"] = owner
    item["claimed_at"] = _stamp(moment)
    # Kept for the old handoff script, which only reads claim_expires.
    item["claim_expires"] = _stamp(moment + dt.timedelta(hours=CLAIM_HOURS))


def _clear_claim(item: dict[str, Any]) -> None:
    item["claimed_at"] = ""
    item["claim_expires"] = ""


def _overlaps(a: str, b: str) -> bool:
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def trim_title(title: str, limit: int = MAX_TITLE) -> tuple[str, str]:
    """``(short title, full text or "")``: cut at a word boundary under ``limit``.

    The full text is returned so the caller can keep it as the first next step.
    """
    text = " ".join(str(title).split())
    if len(text) <= limit:
        return text, ""
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") or text[: limit - 1]
    return cut + "…", text


def _pending(item: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        n for n in item.get("next", []) if isinstance(n, dict) and not n.get("done")
    ]


def to_markdown(
    item: Mapping[str, Any], *, full: bool = True, now: dt.datetime | None = None
) -> str:
    """One item as markdown, in the same layout the old script used."""
    ticket = f" ticket {item['ticket']}" if item.get("ticket") else ""
    lines = [
        f"### {item.get('title')} `{item.get('id')}` [{item.get('status')}]{ticket}"
    ]
    owner = item.get("owner") or "nobody"
    if claim_live(item, now):
        expiry = claim_expiry(item)
        claim = f" (claimed until {expiry.strftime('%H:%M') if expiry else '?'})"
    else:
        claim = " (claim expired: free to take)"
    lines.append(
        f"- owner: {owner}{claim}; branch `{item.get('branch') or '-'}`; "
        f"updated {str(item.get('updated', '?'))[:16]}"
    )
    if item.get("status") == "blocked" and item.get("blocked_reason"):
        lines.append(f"- blocked: {item['blocked_reason']}")
    pending = _pending(item)
    if pending:
        lines.append("- next:")
        lines += [f"  {i}. {n.get('text', '')}" for i, n in enumerate(pending, 1)]
    if item.get("gaps"):
        lines.append("- gaps / unsure:")
        lines += [f"  - {g.get('text', '')} ({g.get('by', '?')})" for g in item["gaps"]]
    if full:
        if item.get("done"):
            lines.append("- done:")
            lines += [
                f"  - {d.get('text', '')} ({d.get('by', '?')}, {str(d.get('at', ''))[:16]})"  # noqa: E501
                for d in item["done"]
            ]
        if item.get("files"):
            lines.append("- files: " + ", ".join(f"`{f}`" for f in item["files"]))
        if item.get("notes"):
            lines.append("- notes:")
            lines += [
                f"  - {n.get('text', '')} ({n.get('by', '?')})" for n in item["notes"]
            ]
    return "\n".join(lines)


def render_open(folder: Path, now: dt.datetime | None = None) -> None:
    """Rewrite ``OPEN.md`` in one project folder from its item files."""
    items = []
    for file in sorted(folder.glob("*.json")):
        try:
            item = _load(file)
        except (OSError, ValueError):
            continue
        if item.get("status") != "done":
            items.append(item)
    items.sort(key=lambda i: str(i.get("created") or ""))
    body = [
        f"# Open work in {folder.name}",
        "",
        "Generated by `workgraph agents work`. Continue with `workgraph agents work "
        "claim <id>`; record progress with `workgraph agents work log`.",
        "",
    ]
    body += [to_markdown(i, full=False, now=now) + "\n" for i in items] or [
        "Nothing open.",
        "",
    ]
    _write(folder / "OPEN.md", "\n".join(body))
