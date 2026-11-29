"""The study Chrome never stays open after a background run.

While it runs, macOS sends a Dock click on "Google Chrome" to it, so the
person cannot reach their own Chrome profiles."""

from __future__ import annotations

from typing import Any

from workgraph.agents.study import siteindex_autosignin as auto


class FakeCdp:
    def __init__(self, up: bool, tabs: list[str] | None = None) -> None:
        self.up = up
        self.tabs = tabs if tabs is not None else ["about:blank"]
        self.calls: list[str] = []

    def alive(self) -> bool:
        return self.up

    def pages(self) -> list[tuple[str, str]]:
        return [(str(i), u) for i, u in enumerate(self.tabs)]

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(method)
        if method == "Browser.close":
            self.up = False
            raise OSError("websocket closed by browser")  # what Chrome does
        return {}


def test_quit_if_idle_closes_a_blank_browser() -> None:
    cdp = FakeCdp(up=True)
    assert auto.quit_if_idle(cdp) is True  # type: ignore[arg-type]
    assert cdp.calls == ["Browser.close"]


def test_quit_if_idle_keeps_a_browser_with_a_real_page() -> None:
    cdp = FakeCdp(up=True, tabs=["about:blank", "https://accounts.google.com/"])
    assert auto.quit_if_idle(cdp) is False  # type: ignore[arg-type]
    assert cdp.calls == []


def test_quit_if_idle_does_nothing_when_not_running() -> None:
    cdp = FakeCdp(up=False)
    assert auto.quit_if_idle(cdp) is False  # type: ignore[arg-type]
    assert cdp.calls == []


def test_closed_after_closes_a_browser_the_block_started() -> None:
    cdp = FakeCdp(up=False)
    with auto.closed_after(cdp):  # type: ignore[arg-type]
        cdp.up = True  # the run started it
    assert cdp.calls == ["Browser.close"]


def test_closed_after_closes_even_when_the_run_fails() -> None:
    cdp = FakeCdp(up=False)
    try:
        with auto.closed_after(cdp):  # type: ignore[arg-type]
            cdp.up = True
            raise RuntimeError("crawl failed")
    except RuntimeError:
        pass
    assert cdp.calls == ["Browser.close"]


def test_closed_after_leaves_a_browser_that_was_already_open() -> None:
    cdp = FakeCdp(up=True)
    with auto.closed_after(cdp):  # type: ignore[arg-type]
        pass
    assert cdp.calls == []
