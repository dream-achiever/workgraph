# SPDX-License-Identifier: Apache-2.0
"""Failures the code handles on purpose, made visible (ADR-0103).

A ``try``/``except`` that goes on after an error (a hook that must never
block the agent, a best-effort cleanup, an optional reader) used to end in
``pass`` or ``return None``: the failure vanished. :func:`swallow` keeps the
code going and records what happened as a feature-log ``problem`` line
(``workgraph.featurelog``: error type, message with secrets masked, the
workgraph ``file:line`` it came from and a fingerprint). The daily health run
turns those lines into ledger issues of cause ``swallowed``
(``agents/health/feature_events.py``)::

    from workgraph import report

    try:
        data = json.loads(path.read_text())
    except Exception:  # c) keep going: a broken cache only costs a refetch
        report.exception("study-sites", "read the page cache")
        data = {}

``report.exception`` is :func:`swallow` under the name ruff's blind-except rule
(BLE001) accepts as "logged" (``lint.logger-objects`` in ``pyproject.toml``).

The same failure is written at most once per :data:`RATE_SECONDS` per
fingerprint, across processes (a hook runs once per tool call), and the
reporter never raises. This module imports only the platform layer.
"""

from __future__ import annotations

import enum
import http.client
import os
import sys
import time
from pathlib import Path

from workgraph import featurelog

KIND = "swallowed"  # the feature-log kind and the ledger cause
# what a web read raises in normal life (refused, offline, timed out, bad
# bytes): catch these narrowly and record any other error (ADR-0103)
FETCH_ERRORS: tuple[type[Exception], ...] = (
    OSError,  # URLError, HTTPError, timeouts, SSL, connection resets
    http.client.HTTPException,  # IncompleteRead, BadStatusLine
    ValueError,  # bad URL, undecodable or unparsable reply
)
# a web read and its XML parse (xml.etree ParseError is a SyntaxError)
READ_ERRORS: tuple[type[Exception], ...] = (*FETCH_ERRORS, SyntaxError)
# a local model call: the runtime is down (a weekend), refused, or replied badly
MODEL_ERRORS: tuple[type[Exception], ...] = (*FETCH_ERRORS, RuntimeError)
RATE_SECONDS = 600  # one line per fingerprint this often, at most
_last: dict[str, float] = {}  # fingerprint -> monotonic time written (this process)
_held: dict[str, int] = {}  # fingerprint -> lines not written since


class Handled(enum.StrEnum):
    """Why a failure is handled instead of raised (the reason goes to the log)."""

    OPTIONAL_DEPENDENCY = "optional-dependency"  # a tool or module may be missing
    BEST_EFFORT_CLEANUP = "best-effort-cleanup"  # tidying up after the real work
    HOOK_MUST_NOT_BLOCK = "hook-must-not-block"  # an agent hook: never stop the agent
    USER_INPUT = "user-input"  # a file or value the developer wrote is broken
    FALLBACK = "fallback"  # a default keeps the feature working, degraded
    ISOLATE = "isolate"  # one item of a batch failed; the others go on
    LOG_MUST_NOT_RAISE = "log-must-not-raise"  # reporting itself must not fail
    FAIL_CLOSED = "fail-closed"  # a guard that errs refuses the call instead


def _marker(fp: str) -> Path | None:
    try:
        return featurelog.log_dir() / ".swallowed" / fp
    except Exception:  # noqa: BLE001 - the reporter must never raise
        return None


def _allowed(fp: str, now: float, wall: float) -> bool:
    """True when ``fp`` was not written in the last :data:`RATE_SECONDS`, in
    this process (monotonic) or another (a marker file's time)."""
    last = _last.get(fp)
    if last is not None and now - last < RATE_SECONDS:
        return False
    marker = _marker(fp)
    if marker is not None:
        try:
            if wall - marker.stat().st_mtime < RATE_SECONDS:
                _last[fp] = now  # another process wrote it: wait here too
                return False
        except OSError:
            pass  # no marker yet: write the line
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
            os.utime(marker, (wall, wall))  # the same clock that reads it
        except OSError:
            pass  # cannot mark: the in-process limit still holds
    _last[fp] = now
    return True


def swallow(
    feature: str,
    what: str,
    exc: BaseException | None = None,
    *,
    handled: Handled = Handled.FALLBACK,
    expected: tuple[type[BaseException], ...] = (),
    **ctx: object,
) -> None:
    """Record that ``feature`` caught ``exc`` while doing ``what`` and went on.

    ``exc`` defaults to the exception being handled (call it inside the
    ``except`` block). An ``exc`` of an ``expected`` type (a refused fetch on
    a crawl that meets thousands) is normal life and not recorded: only the
    unexpected rest is. Never raises; at most one line per fingerprint per
    :data:`RATE_SECONDS`."""
    try:
        if exc is None:
            exc = sys.exc_info()[1]
        if expected and isinstance(exc, expected):
            return
        if not featurelog.enabled():
            return
        name = type(exc).__name__ if exc is not None else "Error"
        msg = f"{what}: {name}: {exc}" if exc is not None else what
        path = featurelog.current_path() or feature
        fp = featurelog.fingerprint(path, KIND, msg)
        if not _allowed(fp, time.monotonic(), time.time()):
            _held[fp] = _held.get(fp, 0) + 1
            return
        extra: dict[str, object] = {"feature": feature, "handled": str(handled)}
        if held := _held.pop(fp, 0):
            extra["suppressed"] = held
        featurelog.problem(KIND, msg, exc=exc, at_path=path, **extra, **ctx)
    except Exception:  # noqa: BLE001 - the reporter must never raise
        return


# the name ruff's BLE001 knows as logging (pyproject lint.logger-objects)
exception = swallow


def reset() -> None:
    """Forget the in-process rate limit (tests)."""
    _last.clear()
    _held.clear()
