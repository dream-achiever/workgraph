# SPDX-License-Identifier: Apache-2.0
"""Post the day's cards the moment the screen locks: an event, not a poll.

On a Mac whose organization locks the wallpaper (``wallpaper.managed_picture``)
the lock screen shows the organization's picture, never a card; it does list
notifications. The old ``study-lock`` job checked every 5 minutes and was
removed (no polling jobs). This listener instead waits, asleep, for the macOS
distributed notification ``com.apple.screenIsLocked`` and then runs
``lockscreen.step`` (quiet hours, pause and once-per-lock rules unchanged).

It uses CoreFoundation through ``ctypes`` (part of Python, nothing to
install, no AppleScript). Its own LaunchAgent (``LABEL``) keeps it running:
``RunAtLoad`` + ``KeepAlive``, installed by ``study lockwatch --install``.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import plistlib
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.state import write_bytes_atomic

LABEL = "com.workgraph.study-lockwatch"
LOCKED = "com.apple.screenIsLocked"
UTF8 = 0x08000100  # kCFStringEncodingUTF8
DELIVER_IMMEDIATELY = 4  # CFNotificationSuspensionBehaviorDeliverImmediately
LaunchCtl = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

_CALLBACK = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_void_p,
)  # fmt: skip


def listen(on_lock: Callable[[], None], name: str = LOCKED) -> None:
    """Block forever, calling ``on_lock`` on every screen lock (macOS only)."""
    lib = ctypes.util.find_library("CoreFoundation")
    if not lib:
        raise OSError("CoreFoundation not found (not macOS?)")
    cf = ctypes.cdll.LoadLibrary(lib)
    cf.CFNotificationCenterGetDistributedCenter.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32,
    ]  # fmt: skip
    cf.CFNotificationCenterAddObserver.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, _CALLBACK, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_long,
    ]  # fmt: skip

    def fired(*_: Any) -> None:
        try:
            on_lock()
        except Exception as exc:  # one bad run must not stop the listener
            report.exception("study", "fired", exc)
            print(f"lockwatch: {type(exc).__name__}: {exc}", flush=True)

    callback = _CALLBACK(fired)  # kept alive by this frame until the loop ends
    center = cf.CFNotificationCenterGetDistributedCenter()
    cfname = cf.CFStringCreateWithCString(None, name.encode(), UTF8)
    cf.CFNotificationCenterAddObserver(
        center, None, callback, cfname, None, DELIVER_IMMEDIATELY
    )
    cf.CFRunLoopRun()


def plist_file(paths: HubPaths) -> Path:
    return paths.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def render_plist(paths: HubPaths, argv: list[str] | None = None) -> bytes:
    from workgraph.agents.schedule.runner import log_dir
    from workgraph.daemon import resolve_workgraph_executable, tool_path_dirs

    logs = log_dir(paths)
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": argv
            or [*resolve_workgraph_executable(), "agents", "study", "lockwatch"],
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 60,
            "StandardOutPath": str(logs / "study-lockwatch.log"),
            "StandardErrorPath": str(logs / "study-lockwatch.log"),
            "WorkingDirectory": str(paths.home),
            "EnvironmentVariables": {
                "PATH": ":".join(tool_path_dirs(paths.home)),
                "WORKGRAPH_HUB_HOME": str(paths.home),
            },
            "ProcessType": "Background",
        }
    )


def _launchctl(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *argv], capture_output=True, text=True, check=False, timeout=30
    )


def install(paths: HubPaths, launchctl: LaunchCtl | None = None) -> Path:
    from workgraph.agents.schedule.runner import log_dir

    run = launchctl or _launchctl
    log_dir(paths).mkdir(parents=True, exist_ok=True)
    dest = plist_file(paths)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(dest, render_plist(paths))
    domain = f"gui/{os.getuid()}"
    run(["bootout", f"{domain}/{LABEL}"])
    done = run(["bootstrap", domain, str(dest)])
    if done.returncode not in (0, 5, 17, 37):  # 5/17/37: already loaded
        raise RuntimeError(f"launchctl bootstrap failed: {done.stderr.strip()}")
    return dest


def uninstall(paths: HubPaths, launchctl: LaunchCtl | None = None) -> bool:
    run = launchctl or _launchctl
    run(["bootout", f"gui/{os.getuid()}/{LABEL}"])
    dest = plist_file(paths)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def installed(paths: HubPaths) -> bool:
    return plist_file(paths).is_file()
