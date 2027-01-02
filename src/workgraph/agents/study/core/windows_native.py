# SPDX-License-Identifier: Apache-2.0
"""How many windows an app has, asked from macOS itself (CoreGraphics through
``ctypes``: no AppleScript, no permission prompt, no window titles read)."""

from __future__ import annotations

import ctypes
import sys
from typing import Any

MIN_SIDE = 100.0  # a closed Chrome window leaves menu-bar strips and 64 px tiles
_DOUBLE = 13  # kCFNumberDoubleType
_VP = ctypes.c_void_p


def _libs() -> tuple[Any, Any]:
    base = "/System/Library/Frameworks/{0}.framework/{0}"
    cf = ctypes.CDLL(base.format("CoreFoundation"))
    cg = ctypes.CDLL(base.format("CoreGraphics"))
    cg.CGWindowListCopyWindowInfo.restype = _VP
    cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    cg.CGRectMakeWithDictionaryRepresentation.restype = ctypes.c_bool
    cg.CGRectMakeWithDictionaryRepresentation.argtypes = [_VP, _VP]
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetCount.argtypes = [_VP]
    cf.CFArrayGetValueAtIndex.restype = _VP
    cf.CFArrayGetValueAtIndex.argtypes = [_VP, ctypes.c_long]
    cf.CFDictionaryGetValue.restype = _VP
    cf.CFDictionaryGetValue.argtypes = [_VP, _VP]
    cf.CFNumberGetValue.restype = ctypes.c_bool
    cf.CFNumberGetValue.argtypes = [_VP, ctypes.c_long, _VP]
    cf.CFRelease.argtypes = [_VP]
    return cf, cg


def count(pid: int) -> int | None:
    """Normal windows of process ``pid``, minimised and hidden ones too; None
    when macOS gives no answer (then nobody may conclude "closed")."""
    if sys.platform != "darwin":
        return None
    try:
        cf, cg = _libs()
        owner, layer, bounds = (
            _VP.in_dll(cg, name)
            for name in ("kCGWindowOwnerPID", "kCGWindowLayer", "kCGWindowBounds")
        )
        rows = cg.CGWindowListCopyWindowInfo(0, 0)  # every window, all spaces
    except (OSError, ValueError, AttributeError):
        return None
    if not rows:
        return None

    def number(row: Any, key: Any) -> float:
        ref = cf.CFDictionaryGetValue(row, key)
        out = ctypes.c_double(-1)
        if ref:
            cf.CFNumberGetValue(ref, _DOUBLE, ctypes.byref(out))
        return out.value

    n = 0
    try:
        for i in range(cf.CFArrayGetCount(rows)):
            row = cf.CFArrayGetValueAtIndex(rows, i)
            if number(row, owner) != pid or number(row, layer) != 0:
                continue
            ref = cf.CFDictionaryGetValue(row, bounds)
            rect = (ctypes.c_double * 4)()  # x, y, width, height
            if ref and cg.CGRectMakeWithDictionaryRepresentation(ref, rect):
                n += rect[2] >= MIN_SIDE and rect[3] >= MIN_SIDE
    finally:
        cf.CFRelease(rows)
    return n
