# SPDX-License-Identifier: Apache-2.0
"""Failures of the week to 2026-12-29, second round: a browser tab that never
opened stored as a short page, a moved job board filed as an error, and wrong
reasons for sites with nothing found."""

from __future__ import annotations

import datetime as dt
import json
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.career.leads import boards, runner
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.context import HubPaths
from workgraph.agents.health import providers
from workgraph.agents.study.browser.bookmarks_readers import ReadError
from workgraph.agents.study.siteindex import autosignin, query, render, seed, store
from workgraph.agents.study.siteindex.extract import extract

DAY = dt.date(2026, 12, 29)


# ------------------------------------------------------------- render
class BlankTab(autosignin.Cdp):
    """A tab that stays on about:blank."""

    def __init__(self) -> None:
        super().__init__(1)
        self.closed = 0

    def alive(self) -> bool:
        return True

    def browser_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"targetId": "T1"}

    def call(self, tab: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if params["expression"] == render.READY_JS:
            return {"result": {"value": json.dumps(["complete", "about:blank", 0])}}
        if params["expression"] == render.HTML_JS:
            return {"result": {"value": "<html><head></head><body></body></html>"}}
        return {"result": {"value": ""}}

    def close(self, tab: str) -> None:
        self.closed += 1


def _renderer(tmp_path: Path, tab: BlankTab) -> render.Renderer:
    now = [0.0]

    def sleep(s: float) -> None:
        now[0] += s

    return render.Renderer(
        HubPaths(tmp_path), drv=tab, sleep=sleep, clock=lambda: now[0]
    )


def test_a_tab_that_never_opens_is_an_error_not_an_empty_page(tmp_path: Path) -> None:
    tab = BlankTab()
    with pytest.raises(OSError, match="never opened"):
        _renderer(tmp_path, tab).render("https://a.example.org/learn/x")
    assert tab.closed == 1


def test_the_plain_download_is_kept_when_the_tab_never_opens(tmp_path: Path) -> None:
    shell = b'<html><body><div id="root"></div><p>Teaser text.</p></body></html>'
    assert render.needs_render(shell)
    r = _renderer(tmp_path, BlankTab())
    get = r.wrap({"host": "a.example.org"}, lambda _u: shell)
    assert get("https://a.example.org/learn/x") == shell


# -------------------------------------------------------- moved boards
MOVED_ROW = {
    "state": "moved",
    "code": "404",
    "first_missing": "2026-12-20",
    "checked": "2026-12-22",
    "missing_runs": 3,
    "days": ["2026-12-20", "2026-12-21", "2026-12-22"],
}


def _http(code: int) -> Any:
    def fetch(url: str) -> bytes:
        raise urllib.error.HTTPError(url, code, "Bad Gateway", Message(), None)

    return fetch


def _run(tmp_path: Path, code: int, monkeypatch: pytest.MonkeyPatch) -> Any:
    paths = HubPaths(tmp_path)
    cfg = lcfg.load(paths)
    from workgraph.agents.career.leads import sources

    src = sources._company("lever:x", builtin=False)
    monkeypatch.setattr(sources, "enabled", lambda *_a, **_k: [src])
    boards.path(paths).parent.mkdir(parents=True, exist_ok=True)
    boards.save(paths, {"lever:x": dict(MOVED_ROW)})
    now = dt.datetime(2026, 12, 29, 9, 0).astimezone()
    res = runner.run(paths, cfg, fetch=_http(code), now=now, alive=None)
    return paths, res


def test_a_moved_board_stays_moved_when_its_weekly_check_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph import featurelog

    filed: list[Any] = []
    monkeypatch.setattr(featurelog, "problem", lambda *a, **k: filed.append(a))
    paths, res = _run(tmp_path, 502, monkeypatch)
    assert res.status["lever:x"].startswith("moved: HTTP 404 since 2026-12-20")
    assert "HTTP Error 502" in res.status["lever:x"]
    assert filed == []
    row = boards.load(paths)["lever:x"]
    assert row == MOVED_ROW and boards.due(row, DAY)  # asked again next run


def test_a_moved_board_still_gone_waits_another_week(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = _run(tmp_path, 404, monkeypatch)
    row = boards.load(paths)["lever:x"]
    assert row["state"] == "moved" and row["checked"] == "2026-12-29"


def test_a_board_that_is_not_moved_keeps_its_error() -> None:
    status = {"lever:y": "error: HTTPError: HTTP Error 502: Bad Gateway"}
    want = dict(status)
    boards.keep_moved({"lever:y": {"last_ok": "2026-12-28"}}, status)
    assert status == want


# ------------------------------------------------------- nothing found
def _found(paths: HubPaths) -> dict[str, tuple[str, str]]:
    return {r["host"]: (r["kind"], r["why"]) for r in query.nothing_found(paths)}


def _read(con: Any) -> None:
    store.set_meta(con, "last_run", {"day": "2026-12-28"})


def test_nothing_found_reasons_name_what_the_site_did(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "refuses.example.org") as con:
        store.mark(con, "https://refuses.example.org/a", "blocked", "2026-12-28")
        _read(con)
    with store.connect(paths, "guess.example.org") as con:
        store.mark(con, "https://guess.example.org/a", "short", "2026-12-28")
        for p in ("topics", "tutorial", "tutorials"):
            store.mark(con, f"https://guess.example.org/{p}", "blocked", "2026-12-28")
        _read(con)
    with store.connect(paths, "left.example.org") as con:
        store.mark(con, "https://other.example.com/post", "offscope", "2026-12-28")
        store.mark(con, "https://left.example.org/", "gone", "2026-12-28")
        _read(con)
    assert _found(paths) == {
        "refuses.example.org": ("blocked", "all 1 page refused by the site"),
        "guess.example.org": ("notext", "all 1 page with no text to read"),
        "left.example.org": ("gone", "all 1 page gone"),
    }
    types = {f.text.split(": ")[1]: f.type for f in _issues(paths)}
    assert types == {
        "refused by the site": "environment",
        "with no text to read": "environment",
        "gone": "environment",
    }
    rows = {r["host"]: r["empty_kind"] for r in query.status(paths)}
    assert rows == {h: k for h, (k, _) in _found(paths).items()}


def _issues(paths: HubPaths) -> list[Any]:
    return providers.sites_nothing_found(paths, DAY)


def test_a_site_no_run_has_read_is_not_nothing_found(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    with store.connect(paths, "new.example.org") as con:
        store.set_meta(con, "host", "new.example.org")
    with store.connect(paths, "bare.example.org") as con:
        _read(con)  # crawled, and no address came out of it
    assert _found(paths) == {"bare.example.org": ("none", query.NO_URLS)}
    rows = {r["host"]: r["empty_why"] for r in query.status(paths)}
    assert rows["new.example.org"] == query.NOT_READ


# ------------------------------------------------------ moved elsewhere
STUB = (
    '<html><head><title>CAP FAQ</title><link rel="canonical" href="{}"></head>'
    "<body><p>Now hosted here.</p>{}</body></html>"
)


@pytest.mark.parametrize(
    ("home", "body", "moved"),
    [
        ("http://www.new.example.com/cap", "", True),
        ("https://old.example.org/cap-faq", "", False),  # itself
        ("https://old.example.org/other", "", False),  # same site
        ("http://www.new.example.com/cap", "<p>" + "words " * 80 + "</p>", False),
        ("http://www.new.example.com/cap", '<div id="root"></div>', False),  # shell
    ],
)
def test_a_stub_that_names_another_site_has_moved(
    home: str, body: str, moved: bool
) -> None:
    url, raw = "https://old.example.org/cap-faq", STUB.format(home, body)
    if not moved:
        seed.forwarded(url, raw, extract(url, raw))
        return
    with pytest.raises(ReadError) as err:
        seed.forwarded(url, raw, extract(url, raw))
    assert err.value.reason == "gone" and "new.example.com" in str(err.value)
