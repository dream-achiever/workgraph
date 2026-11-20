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
from workgraph.agents.study import render, runner, wallpaper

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
def test_lock_notify_on(
    mode: str, managed: str, on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: managed)
    assert study_cli.lock_notify_on(cfgmod.StudyConfig(lock_notify=mode)) is on


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    pack = runner.packs_dir(hub) / "2026-11-20-design-an-atm"
    (pack / "cards").mkdir(parents=True)
    (pack / "pack.json").write_text(json.dumps(PACK), encoding="utf-8")
    for i in range(1, 6):
        (pack / "cards" / f"card-{i:02d}.png").write_bytes(b"png")
    return hub


def test_tick_sends_shown_card_as_notification_when_managed(
    paths: HubPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: "/L/WP.jpg")
    sent: list[tuple[str, str]] = []
    from workgraph.agents.brief import macos

    monkeypatch.setattr(macos, "notify", _recorder(sent))
    cfg = cfgmod.StudyConfig(quiet_days=[])
    monkeypatch.setattr(runner, "tick", _tick_with(cfg, []))
    study_cli._show(paths, cfg, runner_now(), force_next=False)
    # new pack: card 1 only once (the "concept of the day" banner is not doubled)
    assert sent == [("Concept of the day: Design an ATM", PACK["one_liner"])]
    assert "card sent as a notification" in capsys.readouterr().out
    study_cli._show(paths, cfg, runner_now(), force_next=True)
    assert sent[-1][0] == "Design an ATM · Q1/2"


def test_tick_without_managed_picture_sends_only_new_pack_banner(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wallpaper, "managed_picture", lambda: "")
    sent: list[tuple[str, str]] = []
    from workgraph.agents.brief import macos

    monkeypatch.setattr(macos, "notify", _recorder(sent))
    cfg = cfgmod.StudyConfig(quiet_days=[])
    monkeypatch.setattr(runner, "tick", _tick_with(cfg, []))
    study_cli._show(paths, cfg, runner_now(), force_next=False)
    study_cli._show(paths, cfg, runner_now(), force_next=True)
    assert len(sent) == 1 and "interview questions" in sent[0][1]


def _recorder(sent: list[tuple[str, str]]) -> Callable[[str, str], bool]:
    def notify(title: str, message: str) -> bool:
        sent.append((title, message))
        return True

    return notify


def runner_now() -> dt.datetime:
    return dt.datetime(2026, 11, 20, 20, 0)


def _tick_with(
    cfg: cfgmod.StudyConfig, shown: list[str]
) -> Callable[..., runner.TickResult]:
    real = runner.tick

    def tick(
        paths: HubPaths,
        cfg_: cfgmod.StudyConfig,
        now: dt.datetime,
        force_next: bool = False,
    ) -> runner.TickResult:
        return real(
            paths,
            cfg_,
            runner_now(),
            show=lambda png: shown.append(png.name),
            is_ours=lambda root: True,
            force_next=force_next,
        )

    return tick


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
    assert "also sent as notifications" in capsys.readouterr().out
