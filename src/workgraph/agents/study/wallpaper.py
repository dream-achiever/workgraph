# SPDX-License-Identifier: Apache-2.0
"""Show a card as the desktop picture (also the lock screen); restore the developer's.

macOS has no public API for a lock-screen-only image; since macOS 14 the lock
screen shows the desktop picture, so the card is set on every desktop through
System Events. Before the first card the wallpaper store
(``~/Library/Application Support/com.apple.wallpaper/Store/Index.plist``) is
copied, and ``restore`` copies it back and restarts ``WallpaperAgent``. That
brings back any picture, including system and dynamic ones that AppleScript
cannot name. A picture the developer chose while cards were off is backed up
again, so their latest choice is the one restored.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

STORE = (
    Path.home() / "Library/Application Support/com.apple.wallpaper/Store/Index.plist"
)
Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)


def _osa_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def current(run: Run = _run) -> list[str]:
    done = run(
        [
            "/usr/bin/osascript",
            "-e",
            'tell application "System Events" to get picture of every desktop',
        ]
    )
    if done.returncode != 0:
        return []
    return [
        p.strip()
        for p in done.stdout.split(",")
        if p.strip() and p.strip() != "missing value"
    ]


def is_ours(cards_root: Path, run: Run = _run) -> bool:
    root = str(cards_root.resolve())
    pics = current(run)
    return bool(pics) and all(str(Path(p).resolve()).startswith(root) for p in pics)


def backup(backup_file: Path, store: Path = STORE) -> bool:
    if not store.is_file():
        return False
    backup_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(store, backup_file)
    return True


def show(png: Path, run: Run = _run) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("cards as wallpaper need macOS")
    script = (
        'tell application "System Events" to tell every desktop to '
        f"set picture to {_osa_string(str(png.resolve()))}"
    )
    done = run(["/usr/bin/osascript", "-e", script])
    if done.returncode != 0:
        err = (done.stderr or "").strip()
        hint = ""
        if "-1743" in err or "not allowed" in err.lower():
            hint = (
                " (allow it in System Settings > Privacy & Security > Automation: "
                "let the app running workgraph control System Events)"
            )
        raise RuntimeError(f"could not set the desktop picture: {err[:200]}{hint}")


def restore(backup_file: Path, store: Path = STORE, run: Run = _run) -> bool:
    if not backup_file.is_file():
        return False
    shutil.copy2(backup_file, store)
    run(
        ["/usr/bin/killall", "WallpaperAgent"]
    )  # launchd starts it again and rereads the store
    return True
