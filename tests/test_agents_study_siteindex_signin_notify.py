# SPDX-License-Identifier: Apache-2.0
"""The sign-in reminder names every waiting site and a click opens sign-in pages.

Since the sign-in job stopped opening a visible study Chrome (it hid the
person's own Chrome profiles), the only prompt left was a log line and a
reminder that counted the sign-in queue alone. Now the daily reminder also
counts the sites the job could not sign in to, and clicking it runs
``study site signin --open 3`` through the notifier app's link handler.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import cli_site, notifier, notifier_swift, siteindex_run
from workgraph.agents.study import siteindex_signin_queue as squeue

DAY = dt.date(2026, 12, 13)
EVENING = dt.datetime(2026, 11, 25, 20, 0)  # a Wednesday, after quiet hours
WORK = dt.datetime(2026, 11, 25, 14, 30)  # a Wednesday, inside 11:00-18:00


# ------------------------------------------------------------------ reminder
def test_reminder_counts_the_sites_the_signin_job_left_waiting(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    posted: list[Any] = []
    n = siteindex_run.remind(
        paths,
        DAY,
        post=lambda items: posted.extend(items) or 1,
        waiting=["a.dev", "b.dev", "a.dev", "c.dev", "d.dev", "e.dev"],
    )
    assert n == 5  # duplicates counted once
    title, body = posted[0]
    assert title == "5 sites wait for your sign-in"
    assert body.startswith("a.dev, b.dev, c.dev, d.dev ...")
    assert body.endswith("(click to open the first 3 sign-in pages)")
    # still once a day
    again = siteindex_run.remind(
        paths, DAY, post=lambda items: posted.extend(items) or 1, waiting=["a.dev"]
    )
    assert again == 1 and len(posted) == 1


def test_no_waiting_site_means_no_reminder(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    posted: list[Any] = []

    def post(items: list[Any]) -> int:
        posted.extend(items)
        return 1

    assert siteindex_run.remind(paths, DAY, post=post, waiting=[]) == 0
    assert siteindex_run.remind(paths, DAY, post=post) == 0
    assert posted == []


def test_default_reminder_carries_the_open_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    seen: dict[str, Any] = {}

    def fake_post(p: HubPaths, items: list[tuple[str, str]], **kw: Any) -> int:
        seen["items"], seen["kw"] = items, kw
        return 1

    monkeypatch.setattr(notifier, "post", fake_post)
    assert siteindex_run.remind(paths, DAY, waiting=["x.dev"]) == 1
    assert seen["kw"] == {"click": squeue.OPEN_LINK}
    assert seen["items"][0][0] == "1 site waits for your sign-in"


def test_job_hands_the_signin_steps_waiting_sites_to_the_reminder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = HubPaths(tmp_path)
    monkeypatch.setattr(siteindex_run, "run", lambda *a, **k: {"sites": {}})
    monkeypatch.setattr(siteindex_run, "review_step", lambda *a, **k: {})
    cfg = argparse.Namespace(
        site_pages_per_day=0,
        site_sources_auto=False,
        site_doctor=False,
        site_signin_advice=False,
    )
    posted: list[Any] = []
    out = siteindex_run.job(
        paths,
        True,
        today=DAY,
        post=lambda items: posted.extend(items) or 1,
        cfg=cfg,
        signin_step=lambda *a, **k: {"waiting": ["github.com", "medium.com"]},
    )
    assert out["remind"] == 2
    assert posted[0][0] == "2 sites wait for your sign-in"


# ------------------------------------------------------------------ notifier
class FakeMac:
    def __init__(self, paths: HubPaths) -> None:
        self.paths = paths
        self.posted: list[str] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "/usr/bin/open":
            q = notifier.queue_file(self.paths)
            self.posted += q.read_text(encoding="utf-8").splitlines()
            q.unlink()
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def mac_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def test_a_click_link_rides_as_the_third_column(mac_paths: HubPaths) -> None:
    mac = FakeMac(mac_paths)
    notifier.post(mac_paths, [("Plain", "x")], run=mac, now=EVENING)
    notifier.post(
        mac_paths, [("Sites", "y")], run=mac, now=EVENING, click=squeue.OPEN_LINK
    )
    assert mac.posted == ["Plain\tx", f"Sites\ty\t{squeue.OPEN_LINK}"]


def test_a_foreign_link_is_never_queued(mac_paths: HubPaths) -> None:
    mac = FakeMac(mac_paths)
    notifier.post(
        mac_paths, [("A", "b")], run=mac, now=EVENING, click="https://evil.test/"
    )
    assert mac.posted == ["A\tb"]


def test_quiet_hours_keep_the_click_link(mac_paths: HubPaths) -> None:
    from workgraph.agents.study import config as cfgmod

    cfgmod.save(mac_paths, cfgmod.StudyConfig())
    mac = FakeMac(mac_paths)
    notifier.post(mac_paths, [("Career", "debrief")], run=mac, now=WORK)
    notifier.post(
        mac_paths, [("Sites", "y")], run=mac, now=WORK, click=squeue.OPEN_LINK
    )
    held = json.loads(notifier.held_file(mac_paths).read_text(encoding="utf-8"))
    assert held["items"] == [["Career", "debrief"], ["Sites", "y", squeue.OPEN_LINK]]
    assert notifier.flush_held(mac_paths, now=EVENING, run=mac) == 2
    assert mac.posted == ["Career\tdebrief", f"Sites\ty\t{squeue.OPEN_LINK}"]


def test_an_old_held_file_still_loads(mac_paths: HubPaths) -> None:
    f = notifier.held_file(mac_paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"items": [["Old", "two fields"]], "target": []}))
    mac = FakeMac(mac_paths)
    assert notifier.flush_held(mac_paths, now=EVENING, run=mac) == 1
    assert mac.posted == ["Old\ttwo fields"]


def test_app_runs_a_banners_own_link_on_click() -> None:
    src = notifier_swift.SOURCE
    assert 'content.userInfo = ["link": link]' in src
    assert 'userInfo["link"]' in src and "rate(link)" in src
    assert "Sign-in pages opened" in src
    assert notifier.APP_VERSION == "5"  # the app is rebuilt with the new source


# ------------------------------------------------------------------ the click
def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_the_click_opens_the_first_signin_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import siteindex_autosignin as auto
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_signin as si
    from workgraph.agents.study import siteindex_signin_close as sclose

    rows = [
        {"host": h, "url": f"https://{h}/login", "value": 1.0, "why": "", "walls": 1}
        for h in ("a.dev", "b.dev", "c.dev", "d.dev")
    ]
    monkeypatch.setattr(crawl, "candidates", lambda p: [])
    monkeypatch.setattr(si, "todo", lambda *a, **k: list(rows))
    monkeypatch.setattr(si, "waiting", lambda p: ["a.dev"])
    opened: list[str] = []
    monkeypatch.setattr(
        auto, "open_for_signin", lambda p, url, **k: opened.append(url) or "study"
    )
    monkeypatch.setattr(sclose, "start", lambda p: None)
    paths = HubPaths(tmp_path)
    assert _cli(paths, "rate-url", squeue.OPEN_LINK) == 0
    assert opened == [
        "https://a.dev/login",
        "https://b.dev/login",
        "https://c.dev/login",
    ]
    assert capsys.readouterr().out.strip() == (
        "3 opened: a.dev, b.dev, c.dev. Sign in there."
    )


def test_nothing_waiting_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_signin as si

    monkeypatch.setattr(crawl, "candidates", lambda p: [])
    monkeypatch.setattr(si, "todo", lambda *a, **k: [])
    monkeypatch.setattr(si, "waiting", lambda p: [])
    cfg = study_cli.cfgmod.StudyConfig()
    assert cli_site.open_from_link(HubPaths(tmp_path), cfg, 3) == 0
    assert "signed in to every site" in capsys.readouterr().out


@pytest.mark.parametrize(
    "link",
    [
        "workgraph-study://signin/open/9",
        "workgraph-study://signin/open?n=50",
        "workgraph-study://signin/other",
    ],
)
def test_only_the_exact_open_link_is_accepted(
    tmp_path: Path, link: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(HubPaths(tmp_path), "rate-url", link) == 1
    assert "not a study rating link" in capsys.readouterr().err
