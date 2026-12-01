# SPDX-License-Identifier: Apache-2.0
"""An exactly pinned ``uv tool`` install is reinstalled at its latest release
by ``workgraph update`` instead of staying on the pin forever."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from workgraph import uv_tool_pin

PINNED_OUT = (
    "Nothing to upgrade\n\nhint: `graphifyy` is pinned to `0.9.103` (installed "
    "with an exact version pin); reinstall with `uv tool install graphifyy@latest`"
)
OLD_PYTHON = (
    "cause: Because the current Python version (3.10.20) does not satisfy "
    "Python>=3.11.5,<3.15 and graphifyy==0.9.124 depends on Python>=3.11.5,<3.15, "
    "we can conclude that graphifyy==0.9.124 cannot be used."
)


def done(
    code: int = 0, out: str = "", err: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, out, err)


def receipt(tool_dir: Path, extras: str = '["sql"]') -> None:
    d = tool_dir / "graphifyy"
    d.mkdir(parents=True)
    (d / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "graphifyy", extras = '
        f'{extras}, specifier = "==0.9.103" }}]\n',
        encoding="utf-8",
    )


def test_pin_detected_only_from_the_uv_hint() -> None:
    assert uv_tool_pin.is_pinned(PINNED_OUT)
    assert not uv_tool_pin.is_pinned("Nothing to upgrade")
    assert not uv_tool_pin.is_pinned("Updated graphifyy v0.9.103 -> v0.9.124")


def test_unpin_keeps_extras_and_retries_with_the_python_uv_names(
    tmp_path: Path,
) -> None:
    receipt(tmp_path)
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv == ["uv", "tool", "dir"]:
            return done(out=f"{tmp_path}\n")
        if "--python" not in argv:
            return done(1, err=OLD_PYTHON)
        return done(out="Installed 2 executables")

    assert uv_tool_pin.unpin("graphifyy", run).returncode == 0
    assert calls[1:] == [
        ["uv", "tool", "install", "graphifyy[sql]@latest"],
        [
            "uv",
            "tool",
            "install",
            "graphifyy[sql]@latest",
            "--python",
            ">=3.11.5,<3.15",
        ],
    ]


def test_unpin_without_receipt_or_python_hint(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv == ["uv", "tool", "dir"]:
            return done(out=str(tmp_path))
        return done(2, err="network down")

    assert uv_tool_pin.unpin("graphifyy", run).returncode == 2
    assert calls[1:] == [["uv", "tool", "install", "graphifyy@latest"]]  # no retry


def test_unsafe_extras_are_dropped(tmp_path: Path) -> None:
    receipt(tmp_path, '["sql", "x]; rm -rf ~"]')
    assert uv_tool_pin.extras_of("graphifyy", tmp_path) == ["sql"]


def test_update_external_tools_lifts_a_graphify_pin(monkeypatch: Any) -> None:
    from workgraph import daemon

    runs: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        runs.append(list(argv))
        if argv[:4] == ["uv", "tool", "upgrade", "graphifyy"]:
            return done(out=PINNED_OUT)
        if argv == ["uv", "tool", "dir"]:
            return done(out="/nonexistent")
        return done(out="ok")

    versions = iter(["cg 1", "cg 1", "graphify 0.9.103", "graphify 0.9.124"])
    monkeypatch.setattr(daemon.subprocess, "run", fake_run)
    monkeypatch.setattr(daemon.shutil, "which", lambda n: f"/bin/{n}")
    monkeypatch.setattr(daemon, "read_tool_version", lambda *a, **k: next(versions))
    graphify = {r.tool_name: r for r in daemon.update_external_tools()}["graphify"]
    assert graphify.ok and graphify.version_changed  # so its indexes get rebuilt
    assert "reinstalled at the latest" in graphify.detail
    assert ["uv", "tool", "install", "graphifyy@latest"] in runs


def test_update_external_tools_reports_a_failed_unpin(monkeypatch: Any) -> None:
    from workgraph import daemon

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[:4] == ["uv", "tool", "upgrade", "graphifyy"]:
            return done(out=PINNED_OUT)
        if argv[:3] == ["uv", "tool", "install"]:
            return done(1, err="no network")
        return done(out="ok")

    monkeypatch.setattr(daemon.subprocess, "run", fake_run)
    monkeypatch.setattr(daemon.shutil, "which", lambda n: f"/bin/{n}")
    monkeypatch.setattr(daemon, "read_tool_version", lambda *a, **k: "v")
    graphify = {r.tool_name: r for r in daemon.update_external_tools()}["graphify"]
    assert not graphify.ok
    assert "no network" in graphify.detail


def installed(tool_dir: Path, offered: list[str], extras: str = '["sql"]') -> None:
    receipt(tool_dir, extras)
    meta = (
        tool_dir / "graphifyy/lib/python3.14/site-packages/graphifyy-0.9.124.dist-info"
    )
    meta.mkdir(parents=True)
    lines = ["Metadata-Version: 2.4", "Name: graphifyy", "Version: 0.9.124"]
    lines += [f"Provides-Extra: {e}" for e in offered]
    (meta / "METADATA").write_text("\n".join(lines) + "\n\nbody\n", encoding="utf-8")


SKIP = ("all", "anthropic", "bedrock", "gemini", "kimi", "openai")


def test_wanted_extras_are_offered_ones_minus_cloud_sdks(tmp_path: Path) -> None:
    installed(tmp_path, ["sql", "terraform", "pdf", "openai", "all", "ollama"])
    assert uv_tool_pin.offered_extras("graphifyy", tmp_path) == [
        "all", "ollama", "openai", "pdf", "sql", "terraform",
    ]  # fmt: skip
    assert uv_tool_pin.wanted_extras("graphifyy", tmp_path, SKIP) == [
        "ollama", "pdf", "sql", "terraform",
    ]  # fmt: skip
    assert uv_tool_pin.missing_extras("graphifyy", tmp_path, SKIP) == [
        "ollama", "pdf", "terraform",
    ]  # fmt: skip


def test_no_metadata_means_nothing_missing(tmp_path: Path) -> None:
    receipt(tmp_path)
    assert uv_tool_pin.missing_extras("graphifyy", tmp_path, SKIP) == []


def test_update_adds_missing_extras_without_a_pin(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from workgraph import daemon

    installed(tmp_path, ["sql", "terraform", "openai"])
    runs: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        runs.append(list(argv))
        if argv == ["uv", "tool", "dir"]:
            return done(out=str(tmp_path))
        return done(out="Nothing to upgrade")

    monkeypatch.setattr(daemon.subprocess, "run", fake_run)
    monkeypatch.setattr(daemon.shutil, "which", lambda n: f"/bin/{n}")
    monkeypatch.setattr(daemon, "read_tool_version", lambda *a, **k: "v")
    graphify = {r.tool_name: r for r in daemon.update_external_tools()}["graphify"]
    assert graphify.ok
    assert "added extras: terraform" in graphify.detail
    assert ["uv", "tool", "install", "graphifyy[sql,terraform]@latest"] in runs


def test_update_does_nothing_more_when_current(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from workgraph import daemon

    installed(tmp_path, ["sql", "openai"])
    runs: list[list[str]] = []

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        runs.append(list(argv))
        return done(
            out=str(tmp_path) if argv == ["uv", "tool", "dir"] else "Nothing to upgrade"
        )

    monkeypatch.setattr(daemon.subprocess, "run", fake_run)
    monkeypatch.setattr(daemon.shutil, "which", lambda n: f"/bin/{n}")
    monkeypatch.setattr(daemon, "read_tool_version", lambda *a, **k: "v")
    daemon.update_external_tools()
    assert not [r for r in runs if r[:3] == ["uv", "tool", "install"]]
