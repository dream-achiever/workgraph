# SPDX-License-Identifier: Apache-2.0
"""career presence X kit: paste kit, header, sign-in-free live check,
self-repair (reader outage, deleted files, long bio), score trend."""

from __future__ import annotations

import datetime as dt
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from test_agents_career_presence import FakeGh, _export, _run
from test_agents_career_presence import _offline_icons as _offline_icons
from test_agents_career_presence import paths as paths
from workgraph.agents.career import cli_presence
from workgraph.agents.career.presence import repair, settings
from workgraph.agents.career.presence.model import Profile
from workgraph.agents.career.presence.xprofile import header, kit, live, run
from workgraph.agents.context import HubPaths

NOW = dt.datetime(2026, 12, 9, 9, 0)  # a Wednesday


def _prof(**kw: Any) -> Profile:
    base = dict(
        name="Asha Rao",
        headline="AI Engineer at Acme · agents, MCP · ex-Java",
        pitch="I build agent systems.",
        location="Pune, Maharashtra, India",
        title="AI Engineer (L2)",
        company="Acme",
        building="Hub",
        activity={"weeks": [("2026-11-30", 12)]},
        journey=[("Nov 2026", "Shipped the hub")],
    )
    base.update(kw)
    return Profile(**base)  # type: ignore[arg-type]


def _user(**kw: Any) -> bytes:
    u = {
        "screen_name": "asha", "name": "Asha Rao", "description": "",
        "location": "Mumbai", "website": None, "banner_url": "",
        "avatar_url": "https://pbs/x.jpg", "tweets": 3, "followers": 9,
        "protected": False,
    }  # fmt: skip
    u.update(kw)
    return json.dumps({"code": 200, "user": u}).encode()


def _png(argv: list[str]) -> int:
    shot = next(a for a in argv if a.startswith("--screenshot="))
    Path(shot.split("=", 1)[1]).write_bytes(b"png")
    return 0


@pytest.fixture(autouse=True)
def _chrome(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "chrome"
    exe.write_text("")
    monkeypatch.setattr(header, "CHROME", (str(exe),))
    monkeypatch.setattr(header, "_run", _png)


# ------------------------------------------------------------------ kit


def test_bio_drops_whole_clauses_to_fit() -> None:
    text = "AI Engineer at Acme · " + "agents " * 30 + "· ex-Java"
    assert kit.shorten(text, 160) == "AI Engineer at Acme"
    assert len(kit.shorten("word " * 60, 160)) <= 160


def test_kit_fields_fit_x_limits_and_post_keeps_link() -> None:
    k = kit.build(_prof(pitch="long " * 80), "asha", {}, NOW.date())
    assert k.location == "Pune, Maharashtra, India"
    assert k.website == "https://github.com/asha"
    assert kit.post_len(k.pinned) <= kit.POST_MAX
    assert k.pinned.startswith("Hi, I'm Asha.") and k.pinned.endswith("/asha")
    assert "Building: Hub." in k.pinned and "long long" not in k.pinned
    assert k.weekly.startswith("Week of 30 Nov: 12 commits.")
    assert "Shipped the hub" in k.weekly


def test_long_custom_bio_is_shortened_and_noted() -> None:
    k = kit.build(_prof(), "asha", {"x_bio": "x " * 120}, NOW.date())
    assert len(k.bio) <= 160 and "shortened" in k.notes[0]


def test_no_weekly_post_without_last_week_work() -> None:
    k = kit.build(_prof(activity={}), "asha", {}, NOW.date())
    assert k.weekly == ""


# ------------------------------------------------------------- live


def test_reader_request_carries_no_cookie_or_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[urllib.request.Request] = []

    class Resp:
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self) -> bytes:
            return _user()

    def fake(req: urllib.request.Request, timeout: int) -> Resp:
        seen.append(req)
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    live._get("https://reader/asha")
    headers = {k.lower() for k in seen[0].headers}
    assert headers == {"user-agent"}  # no cookie, no authorization
    assert seen[0].get_method() == "GET"


def test_outage_keeps_last_reading_then_reports_after_days() -> None:
    health: dict[str, Any] = {}
    ok = live.read("asha", "https://r/{handle}", health, NOW, lambda u: _user())
    assert ok.fresh and ok.live and ok.live["location"] == "Mumbai"

    def down(url: str) -> bytes:
        raise OSError("timed out")

    r = live.read("asha", "https://r/{handle}", health, NOW, down)
    assert not r.fresh and r.live == ok.live and r.problem == ""
    later = NOW + dt.timedelta(days=3)
    assert "unreachable since" in live.read("asha", "u", health, later, down).problem
    live.read("asha", "https://r/{handle}", health, later, lambda u: _user())
    assert "x_down_since" not in health


def test_reader_for_another_account_is_refused() -> None:
    with pytest.raises(ValueError):
        live.parse(_user(screen_name="mallory"), "asha")


def test_new_post_is_dated_for_the_activity_check() -> None:
    health: dict[str, Any] = {}
    live.read("asha", "u", health, NOW, lambda u: _user(tweets=3))
    later = NOW + dt.timedelta(days=2)
    live.read("asha", "u", health, later, lambda u: _user(tweets=4))
    assert health["x_live"]["posted_at"] == "2026-12-11"


def test_drift_and_score() -> None:
    k = kit.build(_prof(), "asha", {}, NOW.date())
    got = live.parse(_user(), "asha")
    d = live.drift(k, got)
    assert "Bio: empty on X" in d and "Location: X has 'Mumbai'" in d
    assert "Header image: none on X" in d and "Website: none on X" in d
    total, failing = live.score(k, got, NOW.date())
    assert total == 25 and "posted in 30 days" in failing  # name, photo, public
    match = live.parse(
        _user(description=k.bio, location=k.location, banner_url="b",
              website={"url": k.website}),
        "asha",
    )  # fmt: skip
    assert live.drift(k, match) == []


# -------------------------------------------------------------- run


def _setup(paths: HubPaths) -> None:
    settings.set_value(paths, "x_handle", "https://x.com/asha/")


def test_no_handle_no_x_step(paths: HubPaths) -> None:
    assert run.run(paths, _prof(), "asha", NOW, lambda u: _user()) is None


def test_run_writes_kit_and_header_and_redraws_deleted_png(paths: HubPaths) -> None:
    _setup(paths)
    x = run.run(paths, _prof(), "asha", NOW, lambda u: _user())
    assert x is not None and x.handle == "asha" and x.score == 25
    folder = settings.presence_dir(paths)
    text = (folder / "x-kit.md").read_text()
    assert "x.com/settings/profile" in text and "Bio: empty on X" in text
    assert (folder / "x-header.png").read_bytes() == b"png"
    assert "<svg" in (folder / "x-header.svg").read_text()
    (folder / "x-header.png").unlink()
    run.run(paths, _prof(), "asha", NOW, lambda u: _user())
    assert (folder / "x-header.png").is_file()  # self-repair


def test_x_score_drop_becomes_an_idea(paths: HubPaths) -> None:
    _setup(paths)
    good = _user(description="AI Engineer at Acme · agents, MCP · ex-Java")
    run.run(paths, _prof(), "asha", NOW, lambda u: good)
    x = run.run(paths, _prof(), "asha", NOW + dt.timedelta(days=1),
                lambda u: _user())  # fmt: skip
    assert x is not None and any(s.startswith("X score fell") for s in x.suggestions)
    assert len(repair.load(paths)["x_score_history"]) == 2


def test_no_png_tool_is_a_problem_not_a_crash(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(paths)
    monkeypatch.setattr(header, "CHROME", ())
    monkeypatch.setattr(header.shutil, "which", lambda _n: None)
    x = run.run(paths, _prof(), "asha", NOW, lambda u: _user())
    assert x is not None and "x-header.png" in x.problems[0]


# -------------------------------------------------------------- cli


def test_daily_run_tells_x_drift_once_and_x_never_breaks_github(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(paths)
    _export(tmp_path / "dl")
    sent: list[str] = []
    monkeypatch.setattr(cli_presence, "_notify", lambda p, c, t: sent.append(t))
    monkeypatch.setattr(live, "_get", lambda u: _user())
    for _ in range(2):
        assert _run(paths, FakeGh(), auto=True) == 0
    assert len([s for s in sent if s.startswith("X profile: paste")]) == 1

    def boom(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(run, "run", boom)
    assert _run(paths, FakeGh(), auto=True) == 0


def test_x_step_runs_while_signed_out_of_github(
    paths: HubPaths,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _setup(paths)
    _export(tmp_path / "dl")
    monkeypatch.setattr(live, "_get", lambda u: _user())
    assert _run(paths, FakeGh(signed_in=False), presence_command="x") == 2
    assert "X @asha: score" in capsys.readouterr().out
