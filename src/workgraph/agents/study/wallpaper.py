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

import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

STORE = (
    Path.home() / "Library/Application Support/com.apple.wallpaper/Store/Index.plist"
)
MANAGED = Path("/Library/Managed Preferences")
Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """A hung osascript (e.g. waiting on the Automation prompt) is a failed
    run with exit 124, never an uncaught ``TimeoutExpired``."""
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=30, check=False
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "timed out after 30 s")


def _osa_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def current(run: Run | None = None) -> list[str]:
    run = run or _run  # looked up per call, so tests can replace the real one
    done = run(
        [
            "/usr/bin/osascript",
            "-ss",
            "-e",
            'tell application "System Events" to get picture of every desktop',
        ]
    )
    if done.returncode != 0:
        return []
    if '"' in done.stdout:  # -ss: {"/a, b.jpg", missing value}; commas in paths
        return [
            re.sub(r"\\(.)", r"\1", m)
            for m in re.findall(r'"((?:[^"\\]|\\.)*)"', done.stdout)
            if m.strip()
        ]
    return [
        p.strip()
        for p in done.stdout.split(",")
        if p.strip() and p.strip() != "missing value"
    ]


def store_pictures(store: Path = STORE) -> list[str]:
    """Image paths named in the wallpaper store (nested plists and bookmarks).

    Newer macOS answers ``missing value`` to System Events for the picture, so
    the store is the reliable source for what is on screen.
    """
    import plistlib
    import re
    from urllib.parse import unquote

    if not store.is_file():
        return []
    found: list[str] = []

    def walk(x: object) -> None:
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, bytes):
            try:
                walk(plistlib.loads(x))
            except Exception:  # not a nested plist: scan the raw bytes
                text = x.decode("latin-1")
                found.extend(
                    unquote(m) for m in re.findall(r"file://([^\x00\"]+)", text)
                )
        elif isinstance(x, str) and x.startswith("file://"):
            found.append(unquote(x[len("file://") :]))

    try:
        walk(plistlib.loads(store.read_bytes()))
    except Exception:
        return []
    return found


def managed_picture(managed: Path = MANAGED, user: str | None = None) -> str:
    """The picture an organization (MDM profile) forces, or "" when none.

    A ``com.apple.desktop`` profile with ``override-picture-path`` wins over
    any picture set here: macOS shows it on the lock screen (and may put it
    back on the desktop), so a card set as wallpaper never reaches the lock
    screen. Profiles are per Mac or per user.
    """
    import getpass
    import plistlib

    user = user or getpass.getuser()
    for f in (
        managed / user / "com.apple.desktop.plist",
        managed / "com.apple.desktop.plist",
    ):
        try:
            data = plistlib.loads(f.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        pic = data.get("override-picture-path") if isinstance(data, dict) else None
        if isinstance(pic, str) and pic:
            return pic
    return ""


def is_ours(cards_root: Path, run: Run | None = None, store: Path = STORE) -> bool:
    run = run or _run
    root = cards_root.resolve()
    pics = current(run) or store_pictures(store)
    return bool(pics) and all(Path(p).resolve().is_relative_to(root) for p in pics)


def backup(backup_file: Path, store: Path = STORE) -> bool:
    if not store.is_file():
        return False
    backup_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(store, backup_file)
    return True


def show(png: Path, run: Run | None = None) -> None:
    run = run or _run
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


def restore(backup_file: Path, store: Path = STORE, run: Run | None = None) -> bool:
    run = run or _run
    if not backup_file.is_file():
        return False
    shutil.copy2(backup_file, store)
    run(
        ["/usr/bin/killall", "WallpaperAgent"]
    )  # launchd starts it again and rereads the store
    return True
