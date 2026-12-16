# SPDX-License-Identifier: Apache-2.0
"""A network outage during the alive check never leaves sites out, and the
hourly heal run undoes verdicts a network error made (2026-12-16: 925 sites
saved as dead while DNS failed)."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_alive as alive

DAY = dt.date(2026, 12, 16)
OK = (200, "", b"<html>hi</html>")


def _site(host: str, bkm: int = 1) -> dict[str, Any]:
    return {"host": host, "url": f"https://{host}/", "bookmarks": bkm, "seeds": []}


def _no_dns(url: str, timeout: float) -> tuple[int, str, bytes]:
    raise ValueError(f"cannot resolve {url.split('/')[2]}")


def _answers(*hosts: str) -> Any:
    def web(url: str, timeout: float) -> tuple[int, str, bytes]:
        host = url.split("/")[2].removeprefix("www.")
        if host in hosts:
            return 200, url, b"<html>hi</html>"
        raise ValueError(f"cannot resolve {host}")

    return web


def _never(*_: Any) -> bool:
    raise AssertionError("internet probe not expected")


def test_bulk_dns_failure_is_an_outage_and_saves_no_verdict(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    old = {f"s{i}.dev": {"state": "ok", "checked": "2026-12-15"} for i in range(6)}
    old["s0.dev"]["failing_since"] = "2026-12-15"  # failed yesterday too
    old["was-dead.dev"] = {"state": "repurposed", "checked": "2026-12-15"}
    alive.save(paths, old)
    sites = [_site(h) for h in old] + [_site("fresh.dev")]
    got = alive.check(paths, sites, _no_dns, today=DAY, archive=False, online=_never)
    saved = alive.load(paths)
    assert saved == old  # nothing judged, nothing saved
    assert got["s0.dev"].state == "ok" and "not judged" in got["s0.dev"].detail
    assert got["fresh.dev"].state == "unjudged"
    assert got["was-dead.dev"].state == "repurposed"


def test_few_dns_failures_ask_the_internet_probe(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    old = {f"s{i}.dev": {"state": "ok", "checked": "2026-12-15"} for i in range(10)}
    alive.save(paths, old)
    sites = [_site(h) for h in old] + [_site("gone.dev")]
    web = _answers(*old)
    got = alive.check(paths, sites, web, today=DAY, archive=False, online=lambda: True)
    assert got["gone.dev"].state == "dead"  # internet works: the site is gone
    assert alive.load(paths)["gone.dev"]["state"] == "dead"
    paths2 = HubPaths(home=tmp_path / "b")
    got = alive.check(
        paths2, [_site("gone.dev")], web, today=DAY, archive=False, online=lambda: False
    )
    assert got["gone.dev"].state == "unjudged" and alive.load(paths2) == {}


def test_other_failures_are_judged_as_before(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)

    def refused(url: str, timeout: float) -> tuple[int, str, bytes]:
        raise OSError("connection refused")

    got = alive.check(
        paths, [_site("a.dev"), _site("b.dev")], refused, today=DAY, online=_never
    )
    assert {got["a.dev"].state, got["b.dev"].state} == {"dead"}


def test_heal_sites_picks_network_dead_then_pending_once_a_day(tmp_path: Path) -> None:
    paths = HubPaths(home=tmp_path)
    alive.save(
        paths,
        {
            "netdead.dev": {"state": "dead", "detail": "cannot resolve netdead.dev"},
            "refused.dev": {"state": "dead", "detail": "connection refused"},
            "pending.dev": {"state": "ok", "failing_since": "2026-12-16"},
            "done.dev": {
                "state": "dead",
                "detail": "cannot resolve x",
                "rechecked": "2026-12-16",
            },
            "kept.dev": {"state": "kept"},
            "fine.dev": {"state": "ok"},
            "parked.dev": {"state": "parked"},
        },
    )  # fmt: skip
    sites = [_site(h) for h in alive.load(paths)] + [_site("big.dev", 9)]
    picked, canaries = alive.heal_sites(paths, sites, DAY)
    assert [s["host"] for s in picked] == ["netdead.dev", "pending.dev"]
    assert [s["host"] for s in canaries] == ["fine.dev"]
    assert alive.heal_sites(paths, sites, DAY, limit=1)[0][0]["host"] == "netdead.dev"
    assert alive.heal_sites(paths, [_site("fine.dev")], DAY) == ([], [])


def test_heal_run_brings_back_a_site_and_marks_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import cli_site_alive

    paths = HubPaths(home=tmp_path)
    alive.save(
        paths,
        {
            "auth0.com": {"state": "dead", "detail": "cannot resolve auth0.com"},
            "nxdomain.dev": {"state": "dead", "detail": "cannot resolve nxdomain.dev"},
            "fine.dev": {"state": "ok"},
        },
    )
    real = alive.check
    web = _answers("auth0.com", "fine.dev")
    day = dt.date.today()  # _heal checks today
    monkeypatch.setattr(
        alive, "check", lambda *a, **k: real(*a, open_=web, today=day, **k)
    )
    args = argparse.Namespace(limit=0, workers=2, dry_run=False)
    sites = [_site("auth0.com"), _site("nxdomain.dev"), _site("fine.dev")]
    assert cli_site_alive._heal(args, paths, sites) == 0
    out = capsys.readouterr().out
    assert "back in the index: 1; still left out: 1" in out and "auth0.com" in out
    saved = alive.load(paths)
    assert saved["auth0.com"]["state"] == "ok"
    assert saved["nxdomain.dev"]["state"] == "dead"
    assert saved["nxdomain.dev"]["rechecked"] == day.isoformat()
    assert alive.heal_sites(paths, sites, day) == ([], [])  # once a day
    assert cli_site_alive._heal(args, paths, sites) == 0
    assert "nothing to re-check" in capsys.readouterr().out


def test_scheduled_run_heals_between_full_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import cli_site_alive
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study import siteindex_crawl as crawl

    paths = HubPaths(home=tmp_path)
    today = dt.date.today().isoformat()
    alive.save(paths, {"a.dev": {"state": "ok", "checked": today}})
    monkeypatch.setattr(crawl, "candidates", lambda *a, **k: [_site("a.dev")])
    monkeypatch.setattr(crawl, "blog_hosts", lambda *a, **k: [])
    called: list[Any] = []
    monkeypatch.setattr(cli_site_alive, "_heal", lambda *a: called.append(a) or 0)
    args = argparse.Namespace(
        keep="", unkeep="", show=False, scheduled=True, host="", limit=0,
        workers=2, dry_run=False,
    )  # fmt: skip
    assert cli_site_alive.run(args, paths, cfgmod.load(paths)) == 0
    assert "last check 0 days ago" in capsys.readouterr().out
    assert called and called[0][2] == [_site("a.dev")]
    # --limit caps the sites re-checked, never the sites a heal picks from
    monkeypatch.setattr(
        crawl, "candidates", lambda *a, **k: [_site("a.dev"), _site("b.dev")]
    )
    args.limit, args.scheduled, args.heal = 1, False, True
    assert cli_site_alive.run(args, paths, cfgmod.load(paths)) == 0
    assert [s["host"] for s in called[-1][2]] == ["a.dev", "b.dev"]


def test_alive_job_runs_hourly_without_a_model() -> None:
    from workgraph.agents.study import siteindex_run

    job = siteindex_run.alive_job()
    assert job.every_minutes == 60 and job.requires == ["network"]
    assert not getattr(job, "models", False)
