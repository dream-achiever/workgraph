# SPDX-License-Identifier: Apache-2.0
"""workgraph never runs AppleScript: it hangs or is blocked on company-managed
Macs. Banners come from the native notifier app, wallpaper from AppKit."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from workgraph.agents.study import notifier, wallpaper_native

SRC = Path(__file__).resolve().parents[1] / "src" / "workgraph"
# guard.py only names osascript in a pattern of commands it inspects
ALLOWED = {SRC / "agents" / "guard.py"}
CALL = re.compile(r"""["'](/usr/bin/)?(osascript|osacompile)["']""")


def test_no_source_file_starts_applescript() -> None:
    hits = [
        f"{p.relative_to(SRC)}:{n}"
        for p in SRC.rglob("*.py")
        if p not in ALLOWED
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if CALL.search(line)
    ]
    assert hits == []


@pytest.mark.parametrize("argv", [[], ["paint"], ["set"], ["get", "x"]])
def test_wallpaper_helper_rejects_bad_arguments(argv: list[str]) -> None:
    assert wallpaper_native.main(argv) == 2


def test_wallpaper_helper_refuses_a_missing_picture(tmp_path: Path) -> None:
    """macOS would show its default picture for a missing file."""

    class NoCalls:
        def send(self, *a: object, **k: object) -> object:
            pytest.fail("macOS must not be called for a missing file")

    with pytest.raises(OSError, match="no readable picture"):
        wallpaper_native.set_all(NoCalls(), str(tmp_path / "gone.png"))  # type: ignore[arg-type]


def test_brief_notify_posts_through_the_notifier_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    from workgraph.agents.brief import macos

    fresh = importlib.reload(macos)  # conftest stubs notify; get the real one
    seen: list[tuple[object, ...]] = []
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    monkeypatch.setattr(fresh.sys, "platform", "darwin")
    monkeypatch.setattr(
        notifier, "post", lambda paths, items, **k: seen.append((paths, items, k)) or 1
    )
    assert fresh.notify("Brief", "x" * 500) is True
    _paths, items, kw = seen[0]
    assert items == [("Brief", "x" * 240)] and kw == {"respect_quiet": False}

    def broken(*a: object, **k: object) -> int:
        raise RuntimeError("swiftc failed")

    monkeypatch.setattr(notifier, "post", broken)
    assert fresh.notify("Brief", "y") is False


def test_sync_banner_failure_never_fails_the_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import sync
    from workgraph.agents.context import HubPaths, SyncContext

    def run(argv: list[str], **k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")

    ctx = SyncContext(paths=HubPaths(tmp_path), run=run)

    def broken(*a: object, **k: object) -> int:
        raise RuntimeError("no app")

    monkeypatch.setattr(notifier, "post", broken)
    sync._notify(ctx, "cursor: mcp.json")  # no error
