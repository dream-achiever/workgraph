# SPDX-License-Identifier: Apache-2.0
"""``study site alive``: dead and parked sites leave the index list, moved
ones are indexed under their new host; blocked or login pages stay."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_alive as alive

DAY = dt.date(2026, 11, 28)


class Web:
    """url -> (status, final url, body) or an exception to raise."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> tuple[int, str, bytes]:
        self.calls.append((url, timeout))
        got = self.pages.get(url, OSError("connection refused"))
        if isinstance(got, Exception):
            raise got
        return got


def _site(host: str, bkm: int = 1, seeds: list[str] | None = None) -> dict[str, Any]:
    return {
        "host": host,
        "url": f"https://{host}/",
        "bookmarks": bkm,
        "home": False,
        "priority": 0,
        "seeds": seeds or [],
        "whole": True,
        "budget": 100,
        "score": bkm,
    }


def test_is_move_ignores_www_login_consent_and_country_versions() -> None:
    assert alive.is_move("javatpoint.com", "tpointtech.com")
    assert alive.is_move("blog.crio.do", "crio.do")
    assert not alive.is_move("example.org", "www.example.org")
    assert not alive.is_move("example.org", "en.example.org")
    assert not alive.is_move("x.dev", "accounts.google.com")
    assert not alive.is_move("x.dev", "other.dev", "/login")
    assert not alive.is_move("amazon.com", "amazon.in")
    assert not alive.is_move("bbc.co.uk", "bbc.com")
    assert alive.base("a.b.example.co.uk") == "example.co.uk"


def test_probe_states() -> None:
    web = Web(
        {
            "https://old.dev/": (200, "https://new.dev/", b"<html>hi</html>"),
            "https://blocked.dev/": (403, "https://blocked.dev/", b"forbidden"),
            "https://wall.dev/": (200, "https://wall.dev/login", b"sign in"),
            "https://parked.dev/": (200, "https://parked.dev/", b"Buy this domain"),
            "https://down.dev/": (522, "https://down.dev/", b""),
            "https://meta.dev/": (
                200,
                "https://meta.dev/",
                b'<meta http-equiv="refresh" content="0; url=https://moved.io/">',
            ),
            "http://plain.dev/": (200, "http://plain.dev/", b"old site"),
        }
    )
    st = {h: alive.probe(h, f"https://{h}/", 5, web) for h in (
        "old.dev", "blocked.dev", "wall.dev", "parked.dev", "down.dev",
        "meta.dev", "plain.dev", "gone.dev",
    )}  # fmt: skip
    assert (st["old.dev"].state, st["old.dev"].final) == ("moved", "new.dev")
    assert st["blocked.dev"].state == "ok"  # refuses robots: alive
    assert st["wall.dev"].state == "ok"  # a login is not a move
    assert st["parked.dev"].state == "parked"
    assert st["down.dev"].state == "dead"  # Cloudflare: origin down everywhere
    assert (st["meta.dev"].state, st["meta.dev"].final) == ("moved", "moved.io")
    assert st["plain.dev"].state == "ok"  # http only still counts
    assert st["gone.dev"].state == "dead"
    tried = [u for u, _ in web.calls if "gone.dev" in u]
    assert tried == ["https://gone.dev/", "https://www.gone.dev/", "http://gone.dev/"]


def test_check_retries_failures_slower_and_saves(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    flaky = {"n": 0}

    def web(url: str, timeout: float) -> tuple[int, str, bytes]:
        if "slow.dev" in url:
            flaky["n"] += 1
            if timeout < alive.SECOND_TIMEOUT_S:
                raise OSError("timed out")
            return 200, url, b"ok"
        raise OSError("refused")

    got = alive.check(paths, [_site("slow.dev"), _site("dead.dev")], web, today=DAY)
    assert got["slow.dev"].state == "ok"  # answered on the second, slower try
    assert got["dead.dev"].state == "dead"
    saved = alive.load(paths)
    assert saved["dead.dev"]["state"] == "dead" and saved["dead.dev"]["checked"]


def test_apply_drops_gone_renames_moved_and_merges(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(
        paths,
        {
            "dead.dev": {"state": "dead"},
            "parked.dev": {"state": "parked"},
            "old.dev": {"state": "moved", "final": "new.dev"},
            "kept.dev": {"state": "kept"},
        },
    )
    sites = [
        _site("old.dev", 5, ["https://old.dev/a"]),
        _site("new.dev", 2, ["https://new.dev/b"]),
        _site("dead.dev", 9),
        _site("parked.dev", 1),
        _site("kept.dev", 1),
    ]
    out = alive.apply(paths, sites)
    hosts = [s["host"] for s in out]
    assert hosts == ["new.dev", "kept.dev"]
    new = out[0]
    assert new["bookmarks"] == 7 and new["moved_from"] == "old.dev"
    assert new["seeds"] == ["https://old.dev/a", "https://new.dev/b"]  # kept as is


def test_keep_wins_over_a_later_check(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.keep(paths, "www.Mine.dev")
    alive.check(paths, [_site("mine.dev")], Web({}), today=DAY)
    assert alive.load(paths)["mine.dev"]["state"] == "kept"
    alive.keep(paths, "mine.dev", on=False)
    assert "mine.dev" not in alive.load(paths)


def test_dry_run_saves_nothing(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.check(paths, [_site("x.dev")], Web({}), dry_run=True)
    assert alive.load(paths) == {}


def test_moves_to_a_dealer_or_spam_are_parked() -> None:
    web = Web(
        {
            "https://lapsed.dev/": (200, "https://www.hugedomains.com/x", b"sale"),
            "https://hijack.dev/": (
                200,
                "https://m.bet777.xyz/",
                b"slot gacor maxwin situs judi",
            ),
        }
    )
    assert alive.probe("lapsed.dev", "https://lapsed.dev/", 5, web).state == "parked"
    assert alive.probe("hijack.dev", "https://hijack.dev/", 5, web).state == "parked"


def test_a_move_counts_only_when_your_pages_moved_too() -> None:
    web = Web(
        {
            "https://oldname.dev/": (200, "https://newname.dev/", b"welcome"),
            "https://oldname.dev/guide/x": (200, "https://newname.dev/guide/x", b"g"),
            "https://soldoff.dev/": (200, "https://smokehouse.com/", b"bbq ribs"),
            "https://soldoff.dev/java/y": (200, "https://smokehouse.com/", b"bbq"),
            "https://tutorials.dev/": (200, "https://academy.io/", b"tutorials moved"),
            "https://mytutorials.dev/": (200, "https://shoes.io/", b"buy shoes"),
        }
    )
    ok = alive.probe("oldname.dev", "https://oldname.dev/", 5, web,
                     ["https://oldname.dev/guide/x"])  # fmt: skip
    assert (ok.state, ok.final) == ("moved", "newname.dev")
    sold = alive.probe("soldoff.dev", "https://soldoff.dev/", 5, web,
                       ["https://soldoff.dev/java/y"])  # fmt: skip
    assert (sold.state, sold.final) == ("repurposed", "")
    # a home-page bookmark: the new site must name the old one
    named = alive.probe("mytutorials.dev", "https://mytutorials.dev/", 5, web)
    assert named.state == "repurposed"
    web.pages["https://mytutorials.dev/"] = (200, "https://t.io/", b"mytutorials")
    assert (
        alive.probe("mytutorials.dev", "https://mytutorials.dev/", 5, web).state
        == "moved"
    )


def test_repurposed_sites_are_left_out(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(paths, {"soldoff.dev": {"state": "repurposed"}})
    assert (
        alive.apply(paths, [_site("soldoff.dev"), _site("x.dev")])[0]["host"] == "x.dev"
    )


def test_broken_certificate_is_left_out_as_insecure() -> None:
    # lecloud.net, tutorials.jenkov.com: no page can be read safely
    web = Web({"https://old.dev/": OSError("[SSL: CERTIFICATE_VERIFY_FAILED] expired")})
    got = alive.probe("old.dev", "https://old.dev/", 5, web)
    assert got.state == "insecure" and got.state in alive.GONE


def test_home_404_is_notfound_unless_a_bookmarked_page_answers() -> None:
    # yangshun.github.io: home 404, the bookmarked handbook moved away
    web = Web(
        {
            "https://gone.github.io/": (404, "https://gone.github.io/", b"404"),
            "https://gone.github.io/handbook/": (404, "", b"404"),
            "https://user.github.io/": (404, "https://user.github.io/", b"404"),
            "https://user.github.io/project/": (200, "", b"<html>ok</html>"),
        }
    )
    gone = alive.probe(
        "gone.github.io", "https://gone.github.io/", 5, web,
        ["https://gone.github.io/handbook/"],
    )  # fmt: skip
    assert gone.state == "notfound" and gone.state in alive.GONE
    kept = alive.probe(
        "user.github.io", "https://user.github.io/", 5, web,
        ["https://user.github.io/project/"],
    )  # fmt: skip
    assert kept.state == "ok"


def test_blocklisted_host_is_malicious_and_never_visited(tmp_path: Path) -> None:
    web = Web({"https://good.dev/": (200, "https://good.dev/", b"<html>hi</html>")})
    got = alive.check(
        HubPaths(home=tmp_path),
        [_site("evil.example.com"), _site("good.dev")],
        open_=web,
        today=DAY,
        bad={"example.com"},
    )
    assert got["evil.example.com"].state == "malicious"
    assert got["good.dev"].state == "ok"
    assert all("evil" not in u for u, _ in web.calls)


CDX = "https://web.archive.org/cdx/search/cdx?url=gone.dev%2F&output=json"
CDX += "&fl=timestamp,statuscode&limit=-8"
SNAP = "https://web.archive.org/web/20250226id_/https://gone.dev/"


def test_a_gone_site_renamed_before_it_went_is_found_in_the_archive() -> None:
    web = Web(
        {
            CDX: (
                200,
                CDX,
                b'[["timestamp","statuscode"],["2025","200"],["20250226","301"]]',
            ),
            SNAP: (
                200,
                "https://web.archive.org/web/20250226id_/https://www.renamed.dev/",
                b"",
            ),
            "https://renamed.dev/": (200, "https://renamed.dev/", b"welcome"),
            "https://renamed.dev/java/intro": (
                200,
                "https://renamed.dev/java/intro",
                b"j",
            ),
        }
    )
    got = alive.archived_move(
        "gone.dev",
        ["https://www.gone.dev/java/intro"],
        web,
        locate=lambda u, t: web(u, t)[1],
    )
    assert got is not None and (got.state, got.final) == ("moved", "renamed.dev")
    # last seen serving pages: no new name
    web.pages[CDX] = (200, CDX, b'[["timestamp","statuscode"],["2025","200"]]')
    assert alive.archived_move("gone.dev", [], web) is None


def test_scheduled_run_does_nothing_offline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from workgraph.agents.study import cli_site_alive
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(home=tmp_path)
    cfg = cfgmod.load(paths)
    cfg.refs_online = False
    args = argparse.Namespace(
        keep="", unkeep="", show=False, scheduled=True, host="", limit=0,
        workers=2, dry_run=False,
    )  # fmt: skip
    assert cli_site_alive.run(args, paths, cfg) == 0
    assert capsys.readouterr().out == "" and alive.load(paths) == {}


def test_a_working_site_is_left_out_only_after_two_bad_checks(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(
        paths,
        {
            "flaky.dev": {"state": "ok", "checked": "2026-11-27"},
            "renamed.dev": {"state": "moved", "final": "new.dev"},
        },
    )
    sites = [_site("flaky.dev"), _site("renamed.dev"), _site("fresh.dev")]
    got = alive.check(paths, sites, Web({}), today=DAY)
    saved = alive.load(paths)
    # first bad day: still indexed, the failure is remembered
    assert got["flaky.dev"].state == "ok" and "failed once" in got["flaky.dev"].detail
    assert saved["flaky.dev"]["state"] == "ok"
    assert saved["flaky.dev"]["failing_since"] == DAY.isoformat()
    assert saved["flaky.dev"]["failing"] == "dead"
    assert (saved["renamed.dev"]["state"], saved["renamed.dev"]["final"]) == (
        "moved", "new.dev",
    )  # fmt: skip
    assert saved["fresh.dev"]["state"] == "dead"  # never worked: out at once
    # a second run the same day does not count as a second check
    alive.check(paths, sites, Web({}), today=DAY)
    assert alive.load(paths)["flaky.dev"]["state"] == "ok"
    # the next day it fails again: left out
    nxt = DAY + dt.timedelta(days=1)
    alive.check(paths, sites, Web({}), today=nxt)
    saved = alive.load(paths)
    assert saved["flaky.dev"]["state"] == "dead"
    assert saved["renamed.dev"]["state"] == "dead"
    assert "failing_since" not in saved["flaky.dev"]


def test_a_site_that_answers_again_forgets_its_bad_day(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(paths, {"back.dev": {"state": "ok", "checked": "2026-11-27"}})
    alive.check(paths, [_site("back.dev")], Web({}), today=DAY)
    assert alive.load(paths)["back.dev"]["failing_since"] == DAY.isoformat()
    web = Web({"https://back.dev/": (200, "https://back.dev/", b"<html>hi</html>")})
    nxt = DAY + dt.timedelta(days=1)
    alive.check(paths, [_site("back.dev")], web, today=nxt)
    saved = alive.load(paths)["back.dev"]
    assert saved["state"] == "ok" and "failing_since" not in saved
    # a new bad day later starts the count again
    alive.check(paths, [_site("back.dev")], Web({}), today=nxt + dt.timedelta(days=1))
    assert alive.load(paths)["back.dev"]["state"] == "ok"


def test_malicious_counts_at_once_even_for_a_working_site(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(paths, {"evil.dev": {"state": "ok", "checked": "2026-11-27"}})
    alive.check(paths, [_site("evil.dev")], Web({}), today=DAY, bad={"evil.dev"})
    assert alive.load(paths)["evil.dev"]["state"] == "malicious"


def test_scheduled_run_waits_a_day_between_checks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from workgraph.agents.study import cli_site_alive
    from workgraph.agents.study import config as cfgmod

    paths = HubPaths(home=tmp_path)
    today = dt.date.today()
    alive.save(paths, {"a.dev": {"state": "ok", "checked": today.isoformat()}})
    assert alive.days_since_check(paths) == 0
    cfg = cfgmod.load(paths)
    args = argparse.Namespace(
        keep="", unkeep="", show=False, scheduled=True, host="", limit=0,
        workers=2, dry_run=False,
    )  # fmt: skip
    assert cli_site_alive.run(args, paths, cfg) == 0
    assert "last check 0 days ago" in capsys.readouterr().out
    from workgraph.agents.study import siteindex_run

    assert siteindex_run.ALIVE_EVERY_DAYS == 1  # yesterday's check is due again
    old = (today - dt.timedelta(days=1)).isoformat()
    alive.save(paths, {"a.dev": {"state": "ok", "checked": old}})
    assert alive.days_since_check(paths) == 1
