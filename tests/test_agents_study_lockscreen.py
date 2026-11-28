# SPDX-License-Identifier: Apache-2.0
"""Cards reach the lock screen when an organization locks the wallpaper (ADR-0077)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import plistlib
from collections.abc import Callable
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import cli as study_cli
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import lockscreen, render, runner, wallpaper

PACK = {
    "concept": "Design an ATM",
    "title": "Design an ATM",
    "one_liner": "A thin client over the bank core.",
    "questions": [
        {"q": "Main components?", "level": "basic", "tldr": "UI, client, core"},
        {"q": "PIN security?", "level": "mid"},
    ],
    "notes_review": [{"file": "a.md", "heading": "h", "problem": "p", "fix": "f"}],
    "reviews": [{"from_title": "Consistent hashing", "q": {"q": "Why vnodes?"}}],
}


def _profile(root: Path, data: dict[str, object], user: str | None = None) -> None:
    d = root / user if user else root
    d.mkdir(parents=True, exist_ok=True)
    (d / "com.apple.desktop.plist").write_bytes(plistlib.dumps(data))


def test_managed_picture_machine_user_and_none(tmp_path: Path) -> None:
    assert wallpaper.managed_picture(tmp_path / "none", user="me") == ""
    _profile(tmp_path, {"locked": True, "override-picture-path": "/L/WP.jpg"})
    assert wallpaper.managed_picture(tmp_path, user="me") == "/L/WP.jpg"
    _profile(tmp_path, {"override-picture-path": "/U/mine.jpg"}, user="me")
    assert wallpaper.managed_picture(tmp_path, user="me") == "/U/mine.jpg"


def test_managed_picture_ignores_bad_and_unrelated(tmp_path: Path) -> None:
    (tmp_path / "com.apple.desktop.plist").write_bytes(b"not a plist")
    assert wallpaper.managed_picture(tmp_path, user="me") == ""
    _profile(tmp_path, {"locked": True})
    assert wallpaper.managed_picture(tmp_path, user="me") == ""


def test_card_texts_match_card_order() -> None:
    texts = render.card_texts(PACK)
    assert len(texts) == len(render.cards(PACK, "2026-11-20"))
    assert texts[0] == ("Concept of the day: Design an ATM", PACK["one_liner"])
    assert texts[1][0] == "Design an ATM · Q1/2"
    assert texts[1][1] == "Main components?\n→ UI, client, core"
    assert texts[2][1] == "PIN security?"
    assert "your notes" in texts[3][0]
    assert texts[4][0] == "Spaced review: Consistent hashing"
    assert texts[4][1].startswith("Why vnodes?")


def test_lock_notify_config_roundtrip(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    paths.agents_dir.mkdir(parents=True)
    assert cfgmod.load(paths).lock_notify == "auto"
    cfg = cfgmod.StudyConfig(lock_notify="on")
    cfgmod.save(paths, cfg)
    assert cfgmod.load(paths).lock_notify == "on"
    with pytest.raises(ValueError, match="lock_notify"):
        cfgmod.StudyConfig(lock_notify="sometimes").validate()


@pytest.mark.parametrize(
    ("mode", "managed", "on"),
    [
        ("auto", "/L/WP.jpg", True),
        ("auto", "", False),
        ("on", "", True),
        ("off", "/L/WP.jpg", False),
    ],
)
def test_enabled(
    mode: str, managed: str, on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: managed)
    assert lockscreen.enabled(cfgmod.StudyConfig(lock_notify=mode)) is on


def _ioreg(users: list[dict[str, object]]) -> Callable[[list[str]], bytes]:
    return lambda argv: plistlib.dumps({"IOConsoleUsers": users})


def test_screen_lock_from_ioreg() -> None:
    on: dict[str, object] = {"kCGSSessionOnConsoleKey": True}
    other: dict[str, object] = {
        "kCGSSessionOnConsoleKey": False,
        "CGSSessionScreenIsLocked": True,
    }
    assert lockscreen.screen_lock(_ioreg([other, on])) == lockscreen.Lock(False)
    locked = {**on, "CGSSessionScreenIsLocked": True, "CGSSessionScreenLockedTime": 7}
    assert lockscreen.screen_lock(_ioreg([locked])) == lockscreen.Lock(True, "7")
    assert lockscreen.screen_lock(
        _ioreg([{**on, "CGSSessionScreenIsLocked": True}])
    ) == lockscreen.Lock(True, "")
    assert lockscreen.screen_lock(lambda argv: b"garbage") == lockscreen.Lock(False)
    assert lockscreen.screen_lock(_ioreg([])) == lockscreen.Lock(False)


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    pack = runner.packs_dir(hub) / "2026-11-20-design-an-atm"
    (pack / "cards").mkdir(parents=True)
    (pack / "pack.json").write_text(json.dumps(PACK), encoding="utf-8")
    for i in range(1, 6):
        (pack / "cards" / f"card-{i:02d}.png").write_bytes(b"png")
    return hub


NOW = dt.datetime(2026, 11, 20, 20, 0)
ON = cfgmod.StudyConfig(quiet_days=[], lock_notify="on")


def _step(
    paths: HubPaths,
    lock: lockscreen.Lock,
    sent: list[tuple[str, str]],
    cfg: cfgmod.StudyConfig = ON,
    force: bool = False,
) -> str:
    targets: list[list[Path]] = []

    def post(items: list[tuple[str, str]], cards: list[Path]) -> int:
        sent.extend(items)
        targets.append(cards)
        return len(items)

    out = lockscreen.step(paths, cfg, NOW, lock=lambda: lock, post=post, force=force)
    for cards in targets:  # a click opens every card image, in order
        assert [c.name for c in cards] == [f"card-0{i}.png" for i in range(1, 6)]
    return out


def test_all_cards_posted_once_per_lock_card_one_last(paths: HubPaths) -> None:
    sent: list[tuple[str, str]] = []
    assert _step(paths, lockscreen.Lock(False), sent) == ""
    assert sent == []
    msg = _step(paths, lockscreen.Lock(True, "100"), sent)
    assert msg == "lock screen: posted 5/5 cards of 2026-11-20-design-an-atm"
    assert [t.split(" ")[0] for t, _ in sent] == ["5/5", "4/5", "3/5", "2/5", "1/5"]
    assert sent[-1] == ("1/5 Concept of the day: Design an ATM", PACK["one_liner"])
    assert _step(paths, lockscreen.Lock(True, "100"), sent) == ""  # same lock
    assert len(sent) == 5
    _step(paths, lockscreen.Lock(True, "200"), sent)  # a new lock
    assert len(sent) == 10


def test_unlock_resets_when_lock_time_unknown(paths: HubPaths) -> None:
    sent: list[tuple[str, str]] = []
    _step(paths, lockscreen.Lock(True), sent)
    _step(paths, lockscreen.Lock(True), sent)
    assert len(sent) == 5
    _step(paths, lockscreen.Lock(False), sent)
    assert "lock_posted" not in runner.load_state(paths)
    _step(paths, lockscreen.Lock(True), sent)
    assert len(sent) == 10


def test_nothing_when_off_quiet_paused_or_no_pack(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str]] = []
    locked = lockscreen.Lock(True, "1")
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: "")
    assert _step(paths, locked, sent, cfg=cfgmod.StudyConfig(quiet_days=[])) == ""
    quiet = cfgmod.StudyConfig(lock_notify="on", quiet_from="00:00", quiet_to="23:59")
    assert _step(paths, locked, sent, cfg=quiet) == ""
    runner.save_state(paths, {"paused": True})
    assert _step(paths, locked, sent) == ""
    empty = HubPaths(tmp_path / "empty")
    assert _step(empty, locked, sent) == ""
    assert sent == []


def test_force_posts_even_unlocked_and_off(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: "")
    sent: list[tuple[str, str]] = []
    off = cfgmod.StudyConfig(quiet_days=[], lock_notify="off")
    assert "posted 5/5" in _step(paths, lockscreen.Lock(False), sent, off, True)


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    return study_cli.cmd_study(parser.parse_args(["study", *argv]), paths)


def test_cli_lockscreen_and_schedule(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[bool] = []

    def fake_step(*a: object, force: bool = False, **k: object) -> str:
        calls.append(force)
        return "lock screen: posted 5/5 cards of x" if force else ""

    monkeypatch.setattr(lockscreen, "step", fake_step)
    assert _cli(paths, "lockscreen") == 0
    assert _cli(paths, "lockscreen", "--now") == 0
    assert calls == [False, True]
    assert "posted 5/5" in capsys.readouterr().out
    monkeypatch.setattr(lockscreen, "step", lambda *a, **k: "")
    assert _cli(paths, "lockscreen", "--now") == 0
    assert "nothing to post" in capsys.readouterr().out
    from workgraph.agents.schedule.model import load_jobs

    assert _cli(paths, "schedule", "install") == 0
    from workgraph.agents.schedule.model import save_jobs

    save_jobs(paths, {**load_jobs(paths), "study-lock": study_cli.lock_job()})
    assert _cli(paths, "schedule", "install") == 0  # the old 5-minute job goes
    assert "study-lock" not in load_jobs(paths)
    assert "removed job study-lock" in capsys.readouterr().out
    assert _cli(paths, "schedule", "print") == 0
    assert "study-lock" not in capsys.readouterr().out


def test_tick_never_posts_every_card(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One notification a day: a scheduled tick posts no per-card notes."""
    monkeypatch.setattr(
        runner, "tick", lambda *a, **k: runner.TickResult("kept", "card 1/5")
    )
    posted: list[int] = []
    monkeypatch.setattr(lockscreen, "step", lambda *a, **k: posted.append(1) or "x")
    study_cli._show(paths, ON, NOW, force_next=False)
    assert "kept: card 1/5" in capsys.readouterr().out and posted == []


def test_status_explains_managed_lock_screen(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: "/L/WP.jpg")

    def no_models(*_: object) -> None:
        raise RuntimeError("no runtime in tests")

    monkeypatch.setattr(study_cli, "_models", no_models)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    study_cli.add_study_parser(sub)
    assert study_cli.cmd_study(parser.parse_args(["study", "status"]), paths) == 0
    out = capsys.readouterr().out
    assert "lock screen: your organization's picture (/L/WP.jpg" in out
    assert "Show previews: Always" in out
    cfgmod.save(paths, cfgmod.StudyConfig(lock_notify="off"))
    assert study_cli.cmd_study(parser.parse_args(["study", "status"]), paths) == 0
    assert "--lock-notify auto" in capsys.readouterr().out
    assert (
        study_cli.cmd_study(
            parser.parse_args(["study", "config", "--lock-notify", "on"]), paths
        )
        == 0
    )
    assert cfgmod.load(paths).lock_notify == "on"
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: "")
    assert study_cli.cmd_study(parser.parse_args(["study", "status"]), paths) == 0
    out = capsys.readouterr().out
    assert "shows the card (desktop picture)" in out
    assert "the moment the screen locks" in out and "lockwatch --install" in out


def test_default_post_uses_app_then_falls_back(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.brief import macos
    from workgraph.agents.study import notifier

    got: list[object] = []
    monkeypatch.setattr(
        notifier, "post", lambda p, items, page, **kw: got.append(page) or len(items)
    )
    post = lockscreen.default_post(paths)
    assert post([("a", "b")], [Path("/x/card-01.png")]) == 1
    assert got == [[Path("/x/card-01.png")]]

    def broken(*a: object, **kw: object) -> int:
        raise RuntimeError("osacompile failed")

    monkeypatch.setattr(notifier, "post", broken)
    monkeypatch.setattr(lockscreen.time, "sleep", lambda s: None)
    banners: list[str] = []
    monkeypatch.setattr(macos, "notify", lambda t, m: banners.append(t) or True)
    assert post([("a", "b"), ("c", "d")], []) == 2
    assert banners == ["a", "c"]


@pytest.mark.parametrize("name", ["page.css", "card.css", "diagram.css", "reader.css"])
def test_stylesheets_are_balanced(name: str) -> None:
    """An unclosed @media block silently dropped every page style in light mode."""
    from workgraph.agents.study import render as r

    css = (r.HERE / name).read_text(encoding="utf-8")
    depth = 0
    for ch in css:
        depth += {"{": 1, "}": -1}.get(ch, 0)
        assert depth >= 0, name
    assert depth == 0, name


def test_open_shows_cards_in_preview_or_page(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess

    runs: list[list[str]] = []
    monkeypatch.setattr(study_cli.sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: runs.append(argv) or None)
    assert _cli(paths, "open", "--day", "2026-11-20") == 0
    assert runs[-1][:3] == ["/usr/bin/open", "-a", "Preview"]
    assert [Path(a).name for a in runs[-1][3:]] == [
        f"card-0{i}.png" for i in range(1, 6)
    ]
    assert "5 cards" in capsys.readouterr().out
    assert _cli(paths, "open", "--day", "2026-11-20", "--page") == 0
    assert runs[-1][-1].endswith("index.html")
    pdf = runner.packs_dir(paths) / "2026-11-20-design-an-atm" / "study.pdf"
    pdf.write_bytes(b"%PDF")
    assert _cli(paths, "open", "--day", "2026-11-20") == 0
    assert runs[-1] == ["/usr/bin/open", "-a", "Preview", str(pdf)]
