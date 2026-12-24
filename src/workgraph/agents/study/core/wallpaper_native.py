# SPDX-License-Identifier: Apache-2.0
"""Read and set the desktop picture with the macOS API, no AppleScript.

``NSWorkspace.setDesktopImageURL:forScreen:options:error:`` is the public
AppKit call System Settings itself uses. It needs no Automation permission,
so it also works on a company-managed Mac where AppleScript / Apple Events
are blocked or hang. Called through ``ctypes`` (part of Python): nothing to
install.

Run as its own process (``python -m workgraph.agents.study.wallpaper_native
get|set PATH``) so AppKit never loads into workgraph itself and a crash here
is only a failed run:

- ``get``: one picture path per screen, one per line (none: nothing printed);
- ``set PATH``: the picture on every screen; exit 1 and the reason on stderr.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
from collections.abc import Callable
from typing import Any

APPKIT = "/System/Library/Frameworks/AppKit.framework/AppKit"
VP = ctypes.c_void_p


class _ObjC:
    def __init__(self) -> None:
        lib = ctypes.util.find_library("objc")
        if not lib:
            raise OSError("the Objective-C runtime is missing (not macOS?)")
        self.lib = ctypes.cdll.LoadLibrary(lib)
        ctypes.cdll.LoadLibrary(APPKIT)
        self.lib.objc_getClass.restype = VP
        self.lib.objc_getClass.argtypes = [ctypes.c_char_p]
        self.lib.sel_registerName.restype = VP
        self.lib.sel_registerName.argtypes = [ctypes.c_char_p]
        self.lib.objc_autoreleasePoolPush.restype = VP
        self._send = int(ctypes.cast(self.lib.objc_msgSend, VP).value or 0)

    def cls(self, name: str) -> int:
        found = self.lib.objc_getClass(name.encode())
        if not found:
            raise OSError(f"class {name} not found")
        return int(found)

    def send(
        self,
        restype: Any,
        obj: Any,
        sel: str,
        *args: Any,
        argtypes: tuple[Any, ...] = (),
    ) -> Any:
        """``[obj sel args…]`` with an exact prototype (arm64 needs one)."""
        proto: Any = ctypes.CFUNCTYPE(restype, VP, VP, *argtypes)
        fn: Callable[..., Any] = proto(self._send)
        return fn(obj, self.lib.sel_registerName(sel.encode()), *args)

    def text(self, nsstring: Any) -> str:
        if not nsstring:
            return ""
        raw = self.send(ctypes.c_char_p, nsstring, "UTF8String")
        return raw.decode("utf-8") if raw else ""

    def screens(self) -> list[int]:
        arr = self.send(VP, self.cls("NSScreen"), "screens")
        n = self.send(ctypes.c_ulong, arr, "count") if arr else 0
        return [
            self.send(VP, arr, "objectAtIndex:", i, argtypes=(ctypes.c_ulong,))
            for i in range(n)
        ]


def get(objc: _ObjC) -> list[str]:
    ws = objc.send(VP, objc.cls("NSWorkspace"), "sharedWorkspace")
    out: list[str] = []
    for screen in objc.screens():
        url = objc.send(VP, ws, "desktopImageURLForScreen:", screen, argtypes=(VP,))
        path = objc.text(objc.send(VP, url, "path")) if url else ""
        if path:
            out.append(path)
    return out


def set_all(objc: _ObjC, path: str) -> None:
    """A missing or unreadable file is refused here: macOS would otherwise
    fall back to its default picture."""
    import os

    if not os.path.isfile(path) or not os.access(path, os.R_OK):
        raise OSError(f"no readable picture at {path}")
    ns = objc.send(
        VP,
        objc.cls("NSString"),
        "stringWithUTF8String:",
        path.encode("utf-8"),
        argtypes=(ctypes.c_char_p,),
    )
    url = objc.send(VP, objc.cls("NSURL"), "fileURLWithPath:", ns, argtypes=(VP,))
    ws = objc.send(VP, objc.cls("NSWorkspace"), "sharedWorkspace")
    opts = objc.send(VP, objc.cls("NSDictionary"), "dictionary")
    screens = objc.screens()
    if not screens:
        raise OSError("no screen (no one logged in at the Mac?)")
    for screen in screens:
        err = VP()
        ok = objc.send(
            ctypes.c_bool,
            ws,
            "setDesktopImageURL:forScreen:options:error:",
            url,
            screen,
            opts,
            ctypes.byref(err),
            argtypes=(VP, VP, VP, ctypes.POINTER(VP)),
        )
        if not ok:
            why = objc.text(objc.send(VP, err, "localizedDescription")) if err else ""
            raise OSError(why or "macOS refused the picture")


def main(argv: list[str]) -> int:
    if (
        not argv
        or argv[0] not in {"get", "set"}
        or (argv[0] == "set") != (len(argv) == 2)
    ):
        print("usage: wallpaper_native get | set PATH", file=sys.stderr)
        return 2
    try:
        objc = _ObjC()
        objc.lib.objc_autoreleasePoolPush()
        if argv[0] == "get":
            for p in get(objc):
                print(p)
        else:
            set_all(objc, argv[1])
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
