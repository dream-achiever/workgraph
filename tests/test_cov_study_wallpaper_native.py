# SPDX-License-Identifier: Apache-2.0
"""The AppKit wallpaper helper, with the Objective-C runtime faked: no real
AppKit call, no wallpaper change, no AppleScript."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.study import wallpaper_native as wn


class FakeObjC:
    """Answers each selector like AppKit would, from plain Python data."""

    def __init__(self, screens: int = 2, refuse: str = "", paths: Any = None):
        self.n = screens
        self.refuse = refuse
        self.paths = paths if paths is not None else ["/a.png", ""]
        self.calls: list[str] = []
        self.lib = type("L", (), {"objc_autoreleasePoolPush": lambda self: 1})()

    def cls(self, name: str) -> str:
        return f"class:{name}"

    def screens(self) -> list[int]:
        return list(range(1, self.n + 1))

    def text(self, value: Any) -> str:
        return str(value or "")

    def send(self, restype: Any, obj: Any, sel: str, *args: Any, **kw: Any) -> Any:
        self.calls.append(sel)
        if sel == "desktopImageURLForScreen:":
            path = self.paths[args[0] - 1]
            return f"url:{path}" if path else None
        if sel == "path":
            return str(obj).removeprefix("url:")
        if sel == "setDesktopImageURL:forScreen:options:error:":
            if self.refuse:
                if self.refuse != "silent":
                    ctypes.cast(args[3], ctypes.POINTER(wn.VP)).contents.value = 7
                return False
            return True
        if sel == "localizedDescription":
            return self.refuse
        return f"{sel}-result"


def test_get_lists_each_screen_with_a_picture() -> None:
    assert wn.get(FakeObjC()) == ["/a.png"]  # type: ignore[arg-type]


def test_set_all_sets_every_screen(tmp_path: Path) -> None:
    pic = tmp_path / "card.png"
    pic.write_bytes(b"png")
    objc = FakeObjC()
    wn.set_all(objc, str(pic))  # type: ignore[arg-type]
    assert objc.calls.count("setDesktopImageURL:forScreen:options:error:") == 2
    assert objc.calls[:2] == ["stringWithUTF8String:", "fileURLWithPath:"]


def test_set_all_errors(tmp_path: Path) -> None:
    pic = tmp_path / "card.png"
    pic.write_bytes(b"png")
    with pytest.raises(OSError, match="no screen"):
        wn.set_all(FakeObjC(screens=0), str(pic))  # type: ignore[arg-type]
    with pytest.raises(OSError, match="disk is locked"):
        wn.set_all(FakeObjC(refuse="disk is locked"), str(pic))  # type: ignore[arg-type]
    with pytest.raises(OSError, match="macOS refused the picture"):
        wn.set_all(FakeObjC(refuse="silent"), str(pic))  # type: ignore[arg-type]


def test_main_get_set_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(wn, "_ObjC", lambda: FakeObjC(paths=["/x.png", "/y.png"]))
    assert wn.main(["get"]) == 0
    assert capsys.readouterr().out.splitlines() == ["/x.png", "/y.png"]
    pic = tmp_path / "card.png"
    pic.write_bytes(b"png")
    assert wn.main(["set", str(pic)]) == 0
    assert wn.main(["set", str(tmp_path / "gone.png")]) == 1
    assert "no readable picture" in capsys.readouterr().err

    def no_runtime() -> Any:
        raise OSError("the Objective-C runtime is missing (not macOS?)")

    monkeypatch.setattr(wn, "_ObjC", no_runtime)
    assert wn.main(["get"]) == 1
    assert "runtime is missing" in capsys.readouterr().err


# ------------------------------------------------- the ctypes wrapper itself

MSG = ctypes.CFUNCTYPE(wn.VP, wn.VP, wn.VP)


class FakeLib:
    """The libobjc symbols as plain functions (ctypes sets attributes on them)."""

    def __init__(self) -> None:
        self.classes = {b"NSScreen": 11, b"NSWorkspace": 12}
        self.sent: list[tuple[int | None, int | None]] = []

        def msg(obj: int | None, sel: int | None) -> int:
            self.sent.append((obj, sel))
            return 99

        def get_class(name: bytes) -> int:
            return self.classes.get(name, 0)

        def register(name: bytes) -> int:
            return 500 + len(name)

        def pool() -> int:
            return 1

        self._cb = MSG(msg)  # kept alive for the test
        self.objc_msgSend = self._cb
        self.objc_getClass = get_class
        self.sel_registerName = register
        self.objc_autoreleasePoolPush = pool


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> FakeLib:
    lib = FakeLib()
    loaded: list[str] = []

    def load(name: str) -> Any:
        loaded.append(name)
        return lib

    monkeypatch.setattr(wn.ctypes.util, "find_library", lambda n: "/usr/lib/objc")
    monkeypatch.setattr(wn.ctypes.cdll, "LoadLibrary", load)
    lib.loaded = loaded  # type: ignore[attr-defined]
    return lib


def test_objc_init_cls_and_send(runtime: FakeLib) -> None:
    objc = wn._ObjC()
    assert runtime.loaded == ["/usr/lib/objc", wn.APPKIT]  # type: ignore[attr-defined]
    assert objc.cls("NSScreen") == 11
    with pytest.raises(OSError, match="class NSNope not found"):
        objc.cls("NSNope")
    assert objc.send(wn.VP, 5, "count") == 99
    assert runtime.sent == [(5, 500 + len(b"count"))]


def test_objc_missing_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wn.ctypes.util, "find_library", lambda n: None)
    with pytest.raises(OSError, match="Objective-C runtime is missing"):
        wn._ObjC()


def test_objc_text_and_screens(runtime: FakeLib) -> None:
    objc = wn._ObjC()
    replies: dict[str, Any] = {
        "UTF8String": b"/pic.png",
        "screens": 7,
        "count": 2,
        "objectAtIndex:": None,
    }
    seen: list[tuple[str, tuple[Any, ...]]] = []

    def send(restype: Any, obj: Any, sel: str, *args: Any, **kw: Any) -> Any:
        seen.append((sel, args))
        value = replies[sel]
        return f"screen{args[0]}" if sel == "objectAtIndex:" else value

    objc.send = send  # type: ignore[method-assign]
    assert objc.text(None) == ""
    assert objc.text(3) == "/pic.png"
    replies["UTF8String"] = None
    assert objc.text(3) == ""
    assert objc.screens() == ["screen0", "screen1"]
    replies["screens"] = None
    assert objc.screens() == []
