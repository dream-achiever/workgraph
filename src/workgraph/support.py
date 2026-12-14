# SPDX-License-Identifier: Apache-2.0
"""Supported-platform check for the ``workgraph`` console script.

workgraph supports macOS only for now (see docs/architecture/PRODUCT_PLAN.md,
item E9). This module imports nothing from workgraph, so the check runs before
any macOS/Unix-only module (``fcntl``, ``launchctl`` helpers) is imported:

- Windows: exit 2 with one clear message instead of an ``ImportError`` part-way
  through a command.
- Linux and other Unix systems: one warning on stderr, then carry on. The
  foreground commands and the test suite work there, and CI runs on Linux.
- ``WORKGRAPH_ALLOW_UNSUPPORTED_OS=1`` skips the check (and the warning).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

SUPPORTED = "darwin"
OVERRIDE_ENV = "WORKGRAPH_ALLOW_UNSUPPORTED_OS"
EXIT_UNSUPPORTED = 2


def platform_problem(
    platform: str | None = None, env: Mapping[str, str] | None = None
) -> tuple[int | None, str | None]:
    """``(exit_code, message)``: exit code None means continue.

    The message is None on macOS or when the override is set.
    """
    environ = os.environ if env is None else env
    if environ.get(OVERRIDE_ENV) == "1":
        return None, None
    value = (platform or sys.platform).lower()
    if value.startswith(SUPPORTED):
        return None, None
    if value.startswith(("win", "cygwin", "msys")):
        return EXIT_UNSUPPORTED, (
            "workgraph supports macOS only for now; Windows is not supported "
            f"(set {OVERRIDE_ENV}=1 to try anyway)."
        )
    return None, (
        f"warning: workgraph supports macOS only for now; on {value} the "
        "LaunchAgent daemon, agent-hub autosync and notifications are "
        f"unavailable (set {OVERRIDE_ENV}=1 to hide this warning)."
    )


STACK_SIGNAL = "SIGUSR1"  # `kill -USR1 PID`: the process prints where it is


def dump_stack_on_signal() -> bool:
    """``SIGUSR1`` makes this process print every thread's Python stack to
    stderr and carry on. A job stopped at its time limit, or a pack writer
    stopped as stuck, is sent it first, so its log names the line it hung
    on instead of only "wrote nothing for 103 min" (2026-12-14). False
    where the signal does not exist (Windows)."""
    import faulthandler
    import signal

    sig = getattr(signal, STACK_SIGNAL, None)
    if sig is None:
        return False
    try:
        faulthandler.register(sig, all_threads=True)
    except (RuntimeError, ValueError, OSError):  # no usable stderr
        return False
    return True


def console_main() -> int:
    """Entry point of the ``workgraph`` script: check, then run the CLI."""
    dump_stack_on_signal()
    code, message = platform_problem()
    if message:
        print(message, file=sys.stderr)
    if code is not None:
        return code
    from workgraph.__main__ import main

    return main()
