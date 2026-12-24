# SPDX-License-Identifier: Apache-2.0
"""All of the day's cards on the lock screen, as notifications to scroll through.

When an organization locks the wallpaper (``wallpaper.managed_picture``) the
lock screen never shows a card picture, but it does list notifications. Each
time the screen is locked (``lockwatch`` hears it, no polling), every card of
the current pack is posted once,
last card first, so the first card is on top of the stack and the developer
scrolls down through the rest. Nothing is posted while the screen is
unlocked, so Notification Center does not fill up during work.

"Locked" comes from ``ioreg``'s console-user record
(``CGSSessionScreenIsLocked``); no extra library is needed.
"""

from __future__ import annotations

import datetime as dt
import json
import plistlib
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import StudyConfig
from workgraph.agents.study.core import wallpaper
from workgraph.agents.study.pack import render, runner

Run = Callable[[list[str]], bytes]
Post = Callable[[list[tuple[str, str]], list[Path]], int]


def _ioreg(argv: list[str]) -> bytes:
    return subprocess.run(argv, capture_output=True, timeout=10, check=False).stdout


@dataclass(frozen=True)
class Lock:
    locked: bool
    since: str = ""  # when this lock began, if macOS says; tells locks apart


def screen_lock(run: Run = _ioreg) -> Lock:
    """Is the console user's screen locked right now? Unlocked if unknown."""
    try:
        root = plistlib.loads(run(["/usr/sbin/ioreg", "-n", "Root", "-d1", "-a"]))
    except (OSError, ValueError, subprocess.SubprocessError):
        return Lock(False)
    users = root.get("IOConsoleUsers") if isinstance(root, dict) else None
    for u in users or []:
        if not isinstance(u, dict) or not u.get("kCGSSessionOnConsoleKey"):
            continue
        if u.get("CGSSessionScreenIsLocked"):
            since = u.get("CGSSessionScreenLockedTime")
            return Lock(True, str(since) if since is not None else "")
        return Lock(False)
    return Lock(False)


def enabled(cfg: StudyConfig) -> bool:
    if cfg.lock_notify == "auto":
        return bool(wallpaper.managed_picture())
    return cfg.lock_notify == "on"


def _pack_texts(pack_dir: Path) -> list[tuple[str, str]]:
    try:
        data = json.loads((pack_dir / "pack.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return render.card_texts(data) if isinstance(data, dict) else []


def step(
    paths: HubPaths,
    cfg: StudyConfig,
    now: dt.datetime,
    lock: Callable[[], Lock] = screen_lock,
    post: Post | None = None,
    force: bool = False,
) -> str:
    """Post every card once per lock; returns what happened (for the log)."""
    if not enabled(cfg) and not force:
        return ""
    state = runner.load_state(paths)
    if state.get("paused") or cfg.in_quiet(now):
        return ""
    cur = lock()
    if not cur.locked and not force:
        if state.pop("lock_posted", None) is not None:
            runner.save_state(paths, state)
        return ""
    pack_dir = runner.latest_pack(paths, cfg.study_day(now))
    if pack_dir is None:
        return ""
    key = f"{pack_dir.name}|{cur.since or 'locked'}"
    if state.get("lock_posted") == key and not force:
        return ""
    texts = _pack_texts(pack_dir)
    if not texts:
        return ""
    n = len(texts)
    items = [(f"{n - i}/{n} {t}", b) for i, (t, b) in enumerate(reversed(texts))]
    send = post or default_post(paths, respect_quiet=not force)
    sent = send(items, runner.open_target(pack_dir))
    state = runner.load_state(paths)
    state["lock_posted"] = key
    runner.save_state(paths, state)
    return f"lock screen: posted {sent}/{len(texts)} cards of {pack_dir.name}"


def default_post(paths: HubPaths, respect_quiet: bool = True) -> Post:
    """Through the notifier app (a click opens the cards); plain banners if not.
    Quiet hours hold the notifications (``notifier.post``) unless the developer
    asked for them (``respect_quiet`` False)."""

    def post(items: list[tuple[str, str]], cards: list[Path]) -> int:
        from workgraph.agents.study import notifier

        try:
            return notifier.post(paths, items, cards, respect_quiet=respect_quiet)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            from workgraph.agents.hub.macos import notify

            sent = 0
            for title, body in items:
                sent += bool(notify(title, body))
                time.sleep(0.4)  # keeps the order: card 1 ends on top
            return sent

    return post


def status_lines(cfg: StudyConfig, managed: str) -> list[str]:
    on = enabled(cfg)
    lines: list[str] = []
    if managed:
        lines.append(
            f"lock screen: your organization's picture ({managed}, set by a "
            "management profile); the card picture is only on the desktop"
        )
    else:
        lines.append("lock screen: shows the card (desktop picture)")
    if on:
        lines.append(
            "  all cards are posted as notifications the moment the screen locks "
            "(outside quiet hours) by `study lockwatch` (start it once: workgraph "
            "agents study lockwatch --install) through the app "
            "~/Applications/Workgraph Study.app; a click "
            "opens all cards in Preview to scroll through. To read them there: "
            "System Settings > Notifications > Workgraph Study: allow, "
            "Show previews: Always"
        )
    elif managed:
        lines.append(
            "  turn on cards as lock-screen notifications: "
            "workgraph agents study config --lock-notify auto"
        )
    return lines


def to_json(cfg: StudyConfig, managed: str, state: dict[str, Any]) -> dict[str, Any]:
    return {
        "managed_picture": managed,
        "notifications": enabled(cfg),
        "posted_for": state.get("lock_posted") or "",
    }
