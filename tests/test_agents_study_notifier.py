# SPDX-License-Identifier: Apache-2.0
"""The study notifier app: own sender, a click opens the study page (ADR-0077)."""

from __future__ import annotations

import datetime as dt
import json
import plistlib
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.study import notifier

EVENING = dt.datetime(2026, 11, 25, 20, 0)  # a Wednesday, after quiet hours
WORK = dt.datetime(2026, 11, 25, 14, 30)  # a Wednesday, inside 11:00-18:00


class FakeMac:
    """osacompile writes a minimal bundle; open drains the queue like the app."""

    def __init__(self, paths: HubPaths) -> None:
        self.paths = paths
        self.calls: list[list[str]] = []
        self.posted: list[str] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "/usr/bin/osacompile":
            app = Path(argv[2])
            (app / "Contents").mkdir(parents=True, exist_ok=True)
            (app / "Contents" / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleName": "x"})
            )
        if argv[0] == "/usr/bin/open":
            q = notifier.queue_file(self.paths)
            self.posted += q.read_text(encoding="utf-8").splitlines()
            q.unlink()
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def test_app_built_once_with_bundle_id_and_hidden(paths: HubPaths) -> None:
    mac = FakeMac(paths)
    app = notifier.ensure_app(paths, mac)
    assert app == paths.home / "Applications" / "Workgraph Study.app"
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == notifier.BUNDLE_ID
    assert info["LSUIElement"] is True
    assert [c[0] for c in mac.calls] == [
        "/usr/bin/osacompile",
        "/usr/bin/codesign",
        notifier.LSREGISTER,
    ]
    assert info["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["workgraph-study"]
    notifier.ensure_app(paths, mac)
    assert len(mac.calls) == 3  # stamp matches: not rebuilt
    src = (notifier._dir(paths) / "notifier.applescript").read_text(encoding="utf-8")
    assert str(notifier.queue_file(paths)) in src
    assert "on reopen" in src and "/usr/bin/open -a Preview" in src
    assert "on open location" in src and "agents study rate-url" in src
    assert f"WORKGRAPH_HUB_HOME='{paths.home}'" in src


def test_rebuilt_when_version_changes(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = FakeMac(paths)
    notifier.ensure_app(paths, mac)
    monkeypatch.setattr(notifier, "APP_VERSION", "99")
    notifier.ensure_app(paths, mac)
    assert sum(c[0] == "/usr/bin/osacompile" for c in mac.calls) == 2


def test_post_queues_in_order_and_sets_click_target(paths: HubPaths) -> None:
    mac = FakeMac(paths)
    cards = [paths.home / "pack" / "cards" / f"card-0{i}.png" for i in (1, 2)]
    items = [("2/2 Q\tone", "line\nbreak"), ("1/2 Concept", "summary")]
    assert notifier.post(paths, items, cards, run=mac, now=EVENING) == 2
    assert mac.posted == ["2/2 Q one\tline break", "1/2 Concept\tsummary"]
    assert notifier.target_file(paths).read_text(encoding="utf-8").split() == [
        str(c) for c in cards
    ]
    assert mac.calls[-1][:3] == ["/usr/bin/open", "-g", "-W"]


def test_post_errors_and_no_ops(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert notifier.post(paths, [], None, run=FakeMac(paths)) == 0

    def failing(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "boom")

    with pytest.raises(RuntimeError, match="osacompile failed"):
        notifier.ensure_app(paths, failing)
    mac = FakeMac(paths)
    notifier.ensure_app(paths, mac)

    def open_fails(argv: list[str]) -> subprocess.CompletedProcess[str]:
        rc = 1 if argv[0] == "/usr/bin/open" else 0
        return subprocess.CompletedProcess(argv, rc, "", "denied")

    with pytest.raises(RuntimeError, match="could not start"):
        notifier.post(paths, [("a", "b")], None, run=open_fails, now=EVENING)
    monkeypatch.setattr(notifier.sys, "platform", "linux")
    assert notifier.post(paths, [("a", "b")], None, run=mac) == 0


def _quiet_cfg(paths: HubPaths, days: list[str] | None = None) -> None:
    from workgraph.agents.study import config as cfgmod

    cfg = cfgmod.StudyConfig()
    if days is not None:
        cfg.quiet_days = days
    cfgmod.save(paths, cfg)


def test_quiet_hours_hold_then_post_after(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    _quiet_cfg(paths)
    mac = FakeMac(paths)
    leads = ("Job leads: 3 new (1 AI)", "Top: Engineer")
    assert notifier.post(paths, [leads], run=mac, now=WORK) == 0
    assert (
        notifier.post(paths, [("Job leads: 4 new (2 AI)", "Top: B")], run=mac, now=WORK)
        == 0
    )
    assert notifier.post(paths, [("Career", "debrief")], run=mac, now=WORK) == 0
    assert mac.posted == [] and not any(c[0] == "/usr/bin/open" for c in mac.calls)
    held = json.loads(notifier.held_file(paths).read_text(encoding="utf-8"))
    # the newer leads note replaced the older one
    assert [x[0] for x in held["items"]] == ["Job leads: 4 new (2 AI)", "Career"]
    assert notifier.flush_held(paths, now=WORK, run=mac) == 0  # still quiet
    assert notifier.flush_held(paths, now=EVENING, run=mac) == 2
    assert mac.posted == ["Job leads: 4 new (2 AI)\tTop: B", "Career\tdebrief"]
    assert not notifier.held_file(paths).exists()
    assert notifier.flush_held(paths, now=EVENING, run=mac) == 0


def test_held_items_go_out_first_with_the_next_post(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    _quiet_cfg(paths)
    mac = FakeMac(paths)
    notifier.post(paths, [("Study needs you", "x")], run=mac, now=WORK)
    assert notifier.held_count(paths) == 1
    n = notifier.post(paths, [("Concept of the day: CAP", "5 q")], run=mac, now=EVENING)
    assert n == 2
    assert mac.posted == ["Study needs you\tx", "Concept of the day: CAP\t5 q"]
    assert notifier.held_count(paths) == 0


def test_quiet_days_weekend_and_override(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    _quiet_cfg(paths)
    mac = FakeMac(paths)
    saturday = dt.datetime(2026, 11, 28, 14, 30)
    assert notifier.post(paths, [("a", "b")], run=mac, now=saturday) == 1
    assert (
        notifier.post(paths, [("c", "d")], run=mac, now=WORK, respect_quiet=False) == 1
    )
    _quiet_cfg(paths, ["mon", "tue", "wed", "thu", "fri", "sat", "sun"])
    assert notifier.post(paths, [("e", "f")], run=mac, now=saturday) == 0


def test_broken_config_still_keeps_quiet(paths: HubPaths) -> None:
    from workgraph.agents.study import config as cfgmod

    cfgmod.config_path(paths).parent.mkdir(parents=True, exist_ok=True)
    cfgmod.config_path(paths).write_text("{not json", encoding="utf-8")
    assert notifier.in_quiet(paths, WORK) and not notifier.in_quiet(paths, EVENING)
