# SPDX-License-Identifier: Apache-2.0
"""A saved "signed in with another account" is checked again: you signed in
with your own account since, so `study site signin` must stop listing it
(the account check used to run once per site and never again)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from test_agents_study_siteindex import DAY, SITE, B, FakeWeb, _site
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_run as run
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as store

ACCOUNT = "learner@example.com"
HOST = "learn.example.org"


def _indexed(paths: HubPaths, saved: str) -> list[dict[str, Any]]:
    _site(paths)
    run.run(
        paths,
        get=FakeWeb(SITE),
        pause=0,
        today=DAY,
        is_signed=lambda h, host: False,
        signin_first=False,
    )
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "account", saved)
    return crawl.candidates(paths)


def _get(body: bytes) -> Any:
    return lambda s: lambda url: body


def _saved(paths: HubPaths) -> Any:
    with store.connect(paths, HOST, create=False) as con:
        return store.get_meta(con, "account")


def test_other_is_checked_again_and_leaves_the_todo_list(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "other")
    yes = lambda h, host: True  # noqa: E731
    assert [r["why"] for r in signin.todo(paths, sites, tmp_path, is_signed=yes)] == [
        "signed in with another account"
    ]
    got = signin.recheck_other(
        paths, sites, ACCOUNT, tmp_path, _get(b"<p>no email here</p>"), is_signed=yes
    )
    assert got == {HOST: "unknown"} and _saved(paths) == "unknown"
    assert signin.todo(paths, sites, tmp_path, is_signed=yes) == []


def test_still_another_account_stays_listed(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "other")
    got = signin.recheck_other(
        paths,
        sites,
        ACCOUNT,
        tmp_path,
        _get(b"<p>someone@else.org</p>"),
        is_signed=lambda h, host: True,
    )
    assert got == {HOST: "other"} and _saved(paths) == "other"


def test_recheck_leaves_match_unsigned_and_no_account_alone(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "match")

    def boom(s: dict[str, Any]) -> Any:
        raise AssertionError("fetched")

    yes = lambda h, host: True  # noqa: E731
    assert (
        signin.recheck_other(paths, sites, ACCOUNT, tmp_path, boom, is_signed=yes) == {}
    )
    with store.connect(paths, HOST) as con:
        store.set_meta(con, "account", "other")
    no = lambda h, host: False  # noqa: E731
    assert (
        signin.recheck_other(paths, sites, ACCOUNT, tmp_path, boom, is_signed=no) == {}
    )
    assert signin.recheck_other(paths, sites, "", tmp_path, boom, is_signed=yes) == {}
    assert _saved(paths) == "other"


def test_index_run_checks_a_saved_other_again(tmp_path: Path, monkeypatch: Any) -> None:
    from workgraph.agents.study import cookies

    paths = HubPaths(tmp_path)
    _indexed(paths, "other")
    pages = dict(SITE)
    pages[f"{B}/"] = SITE[f"{B}/"].replace(
        b"<h1>Learn</h1>", b"<p>learner@example.com</p>"
    )
    monkeypatch.setattr(cookies, "for_host", lambda *a, **k: {"sessionid": "s"})
    monkeypatch.setattr(run, "fetch", FakeWeb(pages))
    run.run(
        paths,
        account=ACCOUNT,
        pause=0,
        today=DAY + dt.timedelta(days=1),
        is_signed=lambda h, host: True,
    )
    assert _saved(paths) == "match"


def test_a_failed_fetch_keeps_other_and_says_so(tmp_path: Path) -> None:
    """The page could not be fetched: nothing changed, so it is not reported
    as "your sign-in is seen now"."""
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "other")

    def down(s: dict[str, Any]) -> Any:
        def get(url: str) -> bytes:
            raise OSError("offline")

        return get

    got = signin.recheck_other(
        paths, sites, ACCOUNT, tmp_path, down, is_signed=lambda h, host: True
    )
    assert got == {HOST: "other"} and _saved(paths) == "other"
