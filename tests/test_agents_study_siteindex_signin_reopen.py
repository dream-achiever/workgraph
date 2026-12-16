# SPDX-License-Identifier: Apache-2.0
"""``study site signin --open N`` opens only sites with a reason to sign in
(a sign-in wall, another account, or waiting for you). A site opened in the
last 14 days opens after the ones not opened lately, but still opens: it is
on the list only because you are still not signed in there."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_autosignin as auto
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_signin as si


def _row(host: str, walls: int = 0, account: str = "") -> dict[str, Any]:
    return {
        "host": host,
        "url": f"https://{host}/",
        "signed": False,
        "walls": walls,
        "courses": 5,
        "bookmarks": 0,
        "account": account,
        "value": 10 + walls,
        "why": "x",
    }


ROWS = [
    _row("wall.example", walls=3),
    _row("other.example", account="other"),
    _row("public.example"),  # a course site with no wall: needs no sign-in
]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(si, "waiting", lambda paths: ["wait.example"])
    monkeypatch.setattr(
        si, "todo", lambda *a, **k: [_row("wait.example"), *[dict(r) for r in ROWS]]
    )
    monkeypatch.setattr(crawl, "candidates", lambda paths: [])

    def fake_open(paths: HubPaths, url: str, **kw: Any) -> str:
        seen.append(url.split("/")[2])
        return "everyday"

    monkeypatch.setattr(auto, "open_for_signin", fake_open)
    return seen


def _cli(argv: list[str], paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> str:
    from workgraph.agents.study import cli
    from workgraph.agents.study import config as cfgmod

    parser = cli.argparse.ArgumentParser()
    cli.cli_site.add_parsers(parser.add_subparsers(dest="study_command"))
    args = parser.parse_args(argv)
    assert cli.cli_site.HANDLERS["site"](args, paths, cfgmod.load(paths)) == 0
    return capsys.readouterr().out


def test_open_skips_sites_without_a_wall(
    tmp_path: Path, opened: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    out = _cli(["site", "signin", "--open", "50"], HubPaths(tmp_path), capsys)
    assert opened == ["wait.example", "wall.example", "other.example"]
    assert "No page behind a sign-in seen (1" in out and "public.example" in out


def test_open_puts_recently_opened_sites_last(
    tmp_path: Path, opened: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    _cli(["site", "signin", "--open", "2"], paths, capsys)
    assert opened == ["wait.example", "wall.example"]
    out = _cli(["site", "signin", "--open", "1"], paths, capsys)
    assert opened[2:] == ["other.example"]  # the next one, not the same two
    assert "after these" in out and "--reopen" in out
    assert "(opened " in out  # the list shows when each was opened
    _cli(["site", "signin", "--open", "1", "--reopen"], paths, capsys)
    assert opened[3:] == ["wait.example"]


def test_open_still_opens_sites_that_need_signin_when_all_were_opened(
    tmp_path: Path, opened: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Every site needing sign-in was opened today and you did not sign in:
    `--open 3` opens them again instead of nothing."""
    paths = HubPaths(tmp_path)
    _cli(["site", "signin", "--open", "50"], paths, capsys)
    out = _cli(["site", "signin", "--open", "3"], paths, capsys)
    assert opened[3:] == ["wait.example", "wall.example", "other.example"]
    assert "still not signed in, opened again (3)" in out
    assert "public.example" not in opened  # no wall: still left alone


def test_listing_without_open_changes_nothing(
    tmp_path: Path, opened: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    paths = HubPaths(tmp_path)
    out = _cli(["site", "signin"], paths, capsys)
    assert opened == [] and si.opened(paths) == {}
    assert "wall.example" in out and "not opened again" not in out


def test_opened_recently_expires_and_ignores_bad_dates(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    si.mark_opened(paths, ["a.example"], "2026-12-01")
    si.mark_opened(paths, ["b.example"], "2026-11-01")
    si.opened_path(paths).write_text(
        si.opened_path(paths).read_text().replace("}", ', "c.example": "x"}')
    )
    assert si.opened_recently(paths, "2026-12-13") == {"a.example": "2026-12-01"}
    assert si.opened_recently(paths, "2026-12-16") == {}


@pytest.fixture
def only_public(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every site with a wall is signed in: only no-wall sites are left."""
    seen: list[str] = []
    monkeypatch.setattr(si, "waiting", lambda paths: [])
    monkeypatch.setattr(si, "todo", lambda *a, **k: [_row("public.example")])
    monkeypatch.setattr(crawl, "candidates", lambda paths: [])
    monkeypatch.setattr(
        auto, "open_for_signin", lambda p, url, **kw: seen.append(url) or "everyday"
    )
    return seen


def test_only_sites_without_a_wall_left_says_you_are_done(
    tmp_path: Path, only_public: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """You signed in everywhere it matters (2026-12-16): the list no longer
    starts with "Sign in to these", and --open opens nothing."""
    out = _cli(["site", "signin", "--open", "50"], HubPaths(tmp_path), capsys)
    assert "you are signed in to every site where it matters" in out
    assert "Sign in to these" not in out
    assert "No page behind a sign-in seen (1" in out and "public.example" in out
    assert only_public == []


def test_a_site_with_a_wall_still_gets_the_header(
    tmp_path: Path, opened: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    out = _cli(["site", "signin"], HubPaths(tmp_path), capsys)
    assert "Sign in to these" in out
    assert "signed in to every site" not in out


def test_a_waiting_site_past_the_limit_still_gets_the_header(
    tmp_path: Path, only_public: list[str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(si, "waiting", lambda paths: ["cut.example"])
    out = _cli(["site", "signin"], HubPaths(tmp_path), capsys)
    assert "Sign in to these" in out
    assert "signed in to every site" not in out


def test_reminder_click_says_done_when_only_public_sites_are_left(
    tmp_path: Path, only_public: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import cli_site
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(tmp_path)
    assert cli_site.open_from_link(paths, cfgmod.load(paths), 3) == 0
    assert capsys.readouterr().out.strip() == (
        "you are signed in to every site where it matters"
    )
