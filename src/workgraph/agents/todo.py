# SPDX-License-Identifier: Apache-2.0
"""Human action queue: steps only the developer can do (ADR-0049).

Agents keep reaching steps they must not or cannot do: a credential step the
client's safety system blocks, finishing MFA or a VPN login, typing a password
into an IDE dialog, approving a hub change. Those steps used to live in chat
replies and handoff notes, and got lost.

- ``workgraph agents todo add --title T --command C [--why W] [--after ID]``
  records one step (agents and humans can add). The same title and command
  merge into one item.
- ``list`` shows open items, oldest first; ``done ID`` / ``drop ID`` close
  one. The guard treats ``done``/``drop`` as human-only, so an agent cannot
  close its own item.
- ``agents doctor`` and the capability map report how many are open. They
  never copy the agent-written text into instruction files: like unpromoted
  lessons (ADR-0044), it would be an injection channel into every agent.

Text is checked: control characters and secret-looking values are refused,
so the queue never stores a password. Commands may contain shell syntax
(that is what they are) but must refer to secrets, not include them.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import looks_secret

MAX_TITLE = 200
MAX_TEXT = 500
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
STATUSES = ("open", "done", "dropped")


def queue_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "todo" / "queue.json"


def _clean(label: str, text: str, limit: int, *, required: bool = True) -> str:
    text = " ".join(text.split())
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


def _load(paths: HubPaths) -> dict[str, Any]:
    path = queue_path(paths)
    if not path.is_file():
        return {"items": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError(f"{path}: expected {{'items': {{...}}}}")
    return data


@contextmanager
def _locked(paths: HubPaths) -> Generator[dict[str, Any]]:
    path = queue_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(paths)
        yield data
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(path)


def item_id(title: str, command: str) -> str:
    key = f"{' '.join(title.lower().split())}\n{' '.join(command.split())}"
    return hashlib.sha1(key.encode()).hexdigest()[:8]


def add_item(
    paths: HubPaths,
    title: str,
    command: str = "",
    why: str = "",
    after: str = "",
) -> tuple[str, bool]:
    """Record a step; return ``(id, created)``. Re-adding reopens nothing."""
    title = _clean("title", title, MAX_TITLE)
    command = _clean("command", command, MAX_TEXT, required=False)
    why = _clean("why", why, MAX_TEXT, required=False)
    with _locked(paths) as data:
        items = data["items"]
        if after and after not in items:
            raise ValueError(f"--after {after}: no such item")
        iid = item_id(title, command)
        if iid in items:
            return iid, False
        items[iid] = {
            "title": title,
            "command": command,
            "why": why,
            "after": after,
            "status": "open",
            "created": time.strftime("%Y-%m-%d %H:%M"),
            "closed": "",
        }
        return iid, True


def close_item(paths: HubPaths, iid: str, status: str) -> None:
    if status not in ("done", "dropped"):
        raise ValueError(f"status must be done or dropped, not {status!r}")
    with _locked(paths) as data:
        item = data["items"].get(iid)
        if item is None:
            raise ValueError(f"no item {iid}")
        item["status"] = status
        item["closed"] = time.strftime("%Y-%m-%d %H:%M")


def list_items(
    paths: HubPaths, *, include_closed: bool = False
) -> list[tuple[str, dict[str, Any]]]:
    items = _load(paths)["items"]
    rows = [
        (iid, item)
        for iid, item in items.items()
        if include_closed or item.get("status") == "open"
    ]
    return sorted(rows, key=lambda r: str(r[1].get("created", "")))


def open_count(paths: HubPaths) -> int:
    try:
        return len(list_items(paths))
    except (ValueError, OSError):
        return 0


def blocked_by(paths: HubPaths, iid: str) -> str | None:
    """The open item ``iid`` waits for, if any."""
    items = _load(paths)["items"]
    after = items.get(iid, {}).get("after") or ""
    if after and items.get(after, {}).get("status") == "open":
        return str(after)
    return None
