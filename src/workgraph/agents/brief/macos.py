# SPDX-License-Identifier: Apache-2.0
"""Is someone at the Mac, and tell them: HID idle time and a notification.

launchd runs a missed calendar slot right after wake, including a dark wake
(Power Nap) with the lid shut. The brief should appear when the user opens
the laptop, so a scheduled run waits until keyboard/mouse/trackpad input is
recent (``HIDIdleTime`` from ``ioreg``) or gives up and tries at the next run.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from collections.abc import Callable

_IDLE_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def idle_seconds() -> float | None:
    """Seconds since the last user input; ``None`` when unknown (not macOS)."""
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(
            ["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = _IDLE_RE.search(out)
    return int(m.group(1)) / 1e9 if m else None


def wait_for_user(
    idle_limit_s: float,
    wait_s: float,
    *,
    idle: Callable[[], float | None] = idle_seconds,
    sleep: Callable[[float], None] = time.sleep,
    poll_s: float = 20,
) -> bool:
    """True once input is newer than ``idle_limit_s``; False after ``wait_s``.

    Unknown idle time (not macOS) counts as present, so the job still runs.
    """
    waited = 0.0
    while True:
        seconds = idle()
        if seconds is None or seconds <= idle_limit_s:
            return True
        if waited >= wait_s:
            return False
        sleep(poll_s)
        waited += poll_s


def notify(title: str, message: str) -> bool:
    """A Notification Center banner (macOS); False when it could not be shown.

    Posted by the workgraph notifier app (``study.notifier``), never by
    AppleScript, which hangs or is blocked on company-managed Macs. Not held
    by quiet hours, as before."""
    if sys.platform != "darwin":
        return False
    from workgraph.agents.context import HubPaths
    from workgraph.agents.study import notifier

    try:
        sent = notifier.post(
            HubPaths.default(), [(title, message[:240])], respect_quiet=False
        )
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False
    return sent > 0
