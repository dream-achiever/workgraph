# SPDX-License-Identifier: Apache-2.0
"""Print every thread's Python stack on ``SIGUSR1`` (platform layer, ADR-0105).

Standard library only: ``workgraph.support`` (the console-script entry that
must load before anything else) and ``python -m workgraph`` both use it, so it
lives below them instead of ``__main__`` importing ``support``.
"""

from __future__ import annotations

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
