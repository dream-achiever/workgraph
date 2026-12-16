# SPDX-License-Identifier: Apache-2.0
"""`study site signin` kept listing sites you had signed in to (2026-12-16).

- teamblind.com keeps its session cookie on ``www.teamblind.com`` only; the
  check read the bare host, so your sign-in was never seen.
- devopsledger.com shows its owner's ``@devopsledger.com`` email on every
  page; the account check read it as "signed in with another account".
- eugeneyan.com offers no sign-in; one talk page sends you to another
  company's login, and that single "wall" listed the site forever."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from test_agents_study_cookies import chrome, store
from test_agents_study_siteindex_account_recheck import ACCOUNT, HOST, _indexed
from workgraph.agents.context import HubPaths
from workgraph.agents.study import cookies
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_store as sistore

REAL_COOKIE_NAMES = signin.cookie_names  # conftest stubs it for every test
NOW_US = int(time.time() * 1_000_000) + cookies.EPOCH_DELTA_US
LATER_US = NOW_US + 3_600 * 1_000_000


@pytest.fixture
def real_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signin, "cookie_names", REAL_COOKIE_NAMES)


def _cookies(home: Path, rows: list[tuple[str, str]]) -> None:
    db = chrome(home) / "Default" / "Cookies"
    store(db, [(h, n, b"", "v", LATER_US, NOW_US) for h, n in rows], 0)


# --------------------------------------------------- www-only session cookie


def test_cookie_set_for_www_only_is_seen_for_the_bare_host(
    tmp_path: Path, real_names: None
) -> None:
    _cookies(tmp_path, [("www.teamblind.com", "bl_session_v2")])
    assert "bl_session_v2" in signin.cookie_names(tmp_path, "teamblind.com")
    assert signin.signed_in(tmp_path, "teamblind.com")
    assert signin.signed_in(tmp_path, "www.teamblind.com")  # as before


def test_domain_and_bare_cookies_still_seen_once(
    tmp_path: Path, real_names: None
) -> None:
    _cookies(tmp_path, [(".ex.com", "sessionid"), ("ex.com", "_ga")])
    assert signin.cookie_names(tmp_path, "ex.com") == ["_ga", "sessionid"]
    assert signin.cookie_names(tmp_path, "www.ex.com") == ["_ga", "sessionid"]


def test_other_hosts_cookies_do_not_count(tmp_path: Path, real_names: None) -> None:
    _cookies(tmp_path, [("www.notteamblind.com", "sessionid")])
    assert signin.cookie_names(tmp_path, "teamblind.com") == []
    assert not signin.signed_in(tmp_path, "teamblind.com")


def test_expired_www_cookie_does_not_count(tmp_path: Path, real_names: None) -> None:
    db = chrome(tmp_path) / "Default" / "Cookies"
    store(db, [("www.teamblind.com", "bl_session_v2", b"", "v", 1, NOW_US)], 0)
    assert not signin.signed_in(tmp_path, "teamblind.com")


def test_firewall_bot_token_is_not_a_sign_in(tmp_path: Path, real_names: None) -> None:
    """Reading ``www.`` cookies too brings in ``aws-waf-token``, set signed
    out: alone it must not read as signed in."""
    _cookies(tmp_path, [("www.teamblind.com", "aws-waf-token")])
    assert not signin.signed_in(tmp_path, "teamblind.com")
    _cookies(tmp_path / "b", [("www.teamblind.com", "aws-waf-token"),
                              ("www.teamblind.com", "bl_session_v2")])  # fmt: skip
    assert signin.signed_in(tmp_path / "b", "teamblind.com")


def test_session_names_still_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    for names, want in (
        (["sessionid"], True),
        (["auth_token"], True),
        (["csrftoken", "_ga"], False),
        (["aws-waf-token"], False),
        (["AWSWAF"], False),
    ):
        monkeypatch.setattr(signin, "cookie_names", lambda *a, n=names, **k: n)
        assert signin.signed_in(Path("/x"), "ex.com") is want, names


def test_todo_leaves_out_a_site_signed_in_on_www(
    tmp_path: Path, real_names: None
) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "")
    assert [r["host"] for r in signin.todo(paths, sites, tmp_path)] == [HOST]
    _cookies(tmp_path, [(f"www.{HOST}", "app_session")])
    assert signin.todo(paths, sites, tmp_path) == []


# ------------------------------------------------- the site's own email address


def test_site_own_email_is_not_another_account() -> None:
    page = "<p>Questions? branko@devopsledger.com</p>"
    assert signin.account_check(page, ACCOUNT, "devopsledger.com") == "unknown"
    assert signin.account_check(page, ACCOUNT, "www.devopsledger.com") == "unknown"
    # without a host: the old answer, for callers that pass none
    assert signin.account_check(page, ACCOUNT) == "other"


def test_site_email_on_a_parent_or_sub_domain_is_the_site_too() -> None:
    assert signin.account_check("<p>a@ex.com</p>", ACCOUNT, "blog.ex.com") == "unknown"
    assert signin.account_check("<p>a@mail.ex.com</p>", ACCOUNT, "ex.com") == "unknown"


def test_a_real_other_account_is_still_seen() -> None:
    page = "<p>branko@devopsledger.com</p><p>Signed in as someone@else.org</p>"
    assert signin.account_check(page, ACCOUNT, "devopsledger.com") == "other"
    # a look-alike domain is not the site
    assert (
        signin.account_check(
            "<p>x@notdevopsledger.com</p>", ACCOUNT, "devopsledger.com"
        )
        == "other"
    )


def test_your_account_still_matches_next_to_the_site_email() -> None:
    page = f"<p>branko@devopsledger.com</p><p>{ACCOUNT}</p>"
    assert signin.account_check(page, ACCOUNT, "devopsledger.com") == "match"


def test_recheck_clears_other_caused_by_the_site_email(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "other")
    yes = lambda h, host: True  # noqa: E731
    page = f"<p>contact owner@{HOST}</p>".encode()
    got = signin.recheck_other(
        paths, sites, ACCOUNT, tmp_path, lambda s: lambda url: page, is_signed=yes
    )
    assert got == {HOST: "unknown"}
    assert signin.todo(paths, sites, tmp_path, is_signed=yes) == []


# ------------------------------------- a site with no sign-in and a stray wall


def _walls(paths: HubPaths, n: int, login: bool | None) -> None:
    with sistore.connect(paths, HOST) as con:
        con.execute("UPDATE pages SET status='ok' WHERE status IN ('signin','premium')")
        for i in range(n):
            con.execute(
                "INSERT OR REPLACE INTO pages(url, status) VALUES (?, 'signin')",
                (f"https://{HOST}/locked{i}",),
            )
        meta = {"state": "public"} | ({} if login is None else {"login": login})
        sistore.set_meta(con, "signin", meta)


@pytest.mark.parametrize(
    ("walls", "login", "listed"),
    [
        (1, False, False),  # eugeneyan.com: no sign-in, one stray wall
        (2, False, False),
        (3, False, True),  # the gate's bar: sign-in may unlock pages
        (1, True, True),  # the site offers sign-in: listed as before
        (1, None, True),  # not checked yet: listed as before
        (0, True, True),
        (0, False, False),  # huyenchip.com rule, unchanged
    ],
)
def test_no_sign_in_site_listed_only_at_the_wall_bar(
    tmp_path: Path, walls: int, login: bool | None, listed: bool
) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "")
    _walls(paths, walls, login)
    no = lambda h, host: False  # noqa: E731
    got = [r["host"] for r in signin.todo(paths, sites, tmp_path, is_signed=no)]
    assert got == ([HOST] if listed else [])
    assert signin.WALL_MIN == 3


def test_no_sign_in_site_signed_in_with_another_account_stays_listed(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    sites = _indexed(paths, "other")
    _walls(paths, 1, False)
    yes = lambda h, host: True  # noqa: E731
    got = signin.todo(paths, sites, tmp_path, is_signed=yes)
    assert [r["why"] for r in got] == ["signed in with another account"]
