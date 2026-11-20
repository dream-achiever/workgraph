# SPDX-License-Identifier: Apache-2.0
"""Extra coverage for ``agents mcp install`` and ``drift`` (B3.4)."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import mcp_install as mi
from workgraph.agents.context import HubPaths
from workgraph.agents.mcp_install import InstallSpec

NOW = dt.datetime(2026, 11, 9, tzinfo=dt.UTC)
TIMES = {
    "created": "2025-01-01T00:00:00Z",
    "1.0.0": "2026-01-01T00:00:00Z",
    "1.1.0": "2026-11-05T00:00:00",  # naive stamp, too young
}


class FakeRun:
    def __init__(self, answers: dict[str, tuple[int, str, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answers = answers or {}
        self.files: dict[str, bytes] = {}

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "curl" and "-o" in argv:
            url = argv[-1]
            if url not in self.files:
                return subprocess.CompletedProcess(argv, 22, "", "curl: 404")
            Path(argv[argv.index("-o") + 1]).write_bytes(self.files[url])
            return subprocess.CompletedProcess(argv, 0, "", "")
        for key, (rc, out, err) in self.answers.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, rc, out, err)
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setattr(
        "workgraph.agents.mcp_clients.SYSTEM_APPLICATIONS", tmp_path / "no-apps"
    )
    paths = HubPaths(tmp_path / "home")
    paths.mcp_dir.mkdir(parents=True)
    return paths


def _registry(paths: HubPaths, servers: dict[str, Any]) -> None:
    paths.registry.write_text(json.dumps({"servers": servers}))


# ---- runners -------------------------------------------------------------------
def test_default_runners_pass_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kw)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mi.subprocess, "run", fake_run)
    mi._run(["x"])
    mi._run_help(["x", "--help"])
    assert seen[0]["timeout"] == mi.INSTALL_TIMEOUT
    assert seen[1]["timeout"] == mi.HELP_TIMEOUT
    assert seen[1]["stdin"] is subprocess.DEVNULL


# ---- validation and plans ------------------------------------------------------
@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (InstallSpec("pip", "x"), "--kind must be"),
        (InstallSpec("npm", "bad name!"), "not a package name"),
        (InstallSpec("npm", "x", "v1"), "not a version"),
        (InstallSpec("github", "x", url="http://a/b", sha256_url="https://a"), "--url"),
        (InstallSpec("github", "x", url="https://a/b"), "--sha256-url"),
    ],
)
def test_validate_rejects(spec: InstallSpec, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        spec.validate()


def test_plan_install_each_kind() -> None:
    npm = mi.plan_install(InstallSpec("npm", "@s/p"), min_age_days=7)
    assert "newest release older than 7 days" in npm[1]
    assert "--ignore-scripts" in npm[2]
    npm2 = mi.plan_install(InstallSpec("npm", "p", "1.0.0", allow_scripts=True))
    assert "pick 1.0.0" in npm2[1] and "ALLOWED" in npm2[2]
    uv = mi.plan_install(InstallSpec("uv", "p", "1.2"), min_age_days=3)
    assert uv == ["uv tool install p==1.2 --exclude-newer <today - 3 days>"]
    gh = mi.plan_install(
        InstallSpec("github", "t", url="https://a/t", sha256_url="https://a/s")
    )
    assert gh[0] == "download https://a/t (curl -fsSL)"
    assert "~/.mcp/bin/t" in gh[2]


# ---- versions ------------------------------------------------------------------
def test_pick_skips_bad_stamps_and_handles_naive() -> None:
    times = dict(TIMES, **{"0.9.0": "not a date", "0.8.0": 5})
    assert mi.pick_npm_version(times, wanted=None, min_age_days=14, now=NOW) == (
        "1.0.0",
        312,
    )
    assert mi.pick_npm_version(times, wanted="1.1.0", min_age_days=0, now=NOW)[0] == (
        "1.1.0"
    )


def test_pick_nothing_old_enough() -> None:
    with pytest.raises(ValueError, match="no stable release"):
        mi.pick_npm_version(TIMES, wanted=None, min_age_days=10_000, now=NOW)


# ---- checksums -----------------------------------------------------------------
def test_parse_checksum_skips_other_files_and_blank_lines() -> None:
    h, other = "b" * 64, "c" * 64
    text = f"\nSHA256 (other.tgz) = {other}\nnot-a-hash x\n{h}  dir/f\n"
    assert mi.parse_checksum(text, "f") == h
    with pytest.raises(ValueError, match="no SHA-256 for f"):
        mi.parse_checksum(f"{h}\n{other}\n", "f")  # two bare hashes: ambiguous


# ---- archives ------------------------------------------------------------------
def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pkg/", "")
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_extract_member_from_zip(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"pkg/tool": b"BIN", "pkg/README": b"r"}))
    dest = tmp_path / "out"
    mi._extract_member(archive, "tool", dest)
    assert dest.read_bytes() == b"BIN"


def test_extract_member_zip_ambiguous(tmp_path: Path) -> None:
    archive = tmp_path / "a.zip"
    archive.write_bytes(_zip({"a/tool": b"1", "b/tool": b"2"}))
    with pytest.raises(ValueError, match="2 file"):
        mi._extract_member(archive, "tool", tmp_path / "out")


def test_extract_member_tar_missing(tmp_path: Path) -> None:
    archive = tmp_path / "a.tar"
    with tarfile.open(archive, "w") as tf:
        info = tarfile.TarInfo("README")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="0 file"):
        mi._extract_member(archive, "tool", tmp_path / "out")


def test_extract_member_tar_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "a.tar"
    with tarfile.open(archive, "w") as tf:
        info = tarfile.TarInfo("tool")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    monkeypatch.setattr(tarfile.TarFile, "extractfile", lambda self, m: None)
    with pytest.raises(ValueError, match="cannot read tool"):
        mi._extract_member(archive, "tool", tmp_path / "out")


# ---- install failures ----------------------------------------------------------
def test_npm_view_failures(hub: HubPaths) -> None:
    spec = InstallSpec("npm", "pkg")
    failed = mi.install(
        hub, spec, now=NOW, run=FakeRun({"npm view": (1, "", "E404 not found")})
    )
    assert not failed.ok and failed.error == "npm view failed (exit 1): E404 not found"
    not_json = mi.install(hub, spec, now=NOW, run=FakeRun({"npm view": (0, "<", "")}))
    assert not_json.error == "npm view did not return JSON"
    not_dict = mi.install(hub, spec, now=NOW, run=FakeRun({"npm view": (0, "[]", "")}))
    assert not_dict.error == "npm view returned no publish times"


def test_npm_install_failure_keeps_version(hub: HubPaths) -> None:
    run = FakeRun({"npm view": (0, json.dumps(TIMES), ""), "npm install": (1, "", "")})
    result = mi.install(hub, InstallSpec("npm", "pkg"), now=NOW, run=run)
    assert not result.ok and result.version == "1.0.0"
    assert result.error == "npm failed (exit 1): "


def test_npm_install_success_notes(hub: HubPaths) -> None:
    run = FakeRun({"npm view": (0, json.dumps(TIMES), "")})
    result = mi.install(
        hub, InstallSpec("npm", "pkg", allow_scripts=True), now=NOW, run=run
    )
    assert result.ok and "install scripts ran (allowed)" in result.notes


def test_uv_install_failure_names_cutoff(hub: HubPaths) -> None:
    run = FakeRun({"uv tool": (2, "", "no matching version")})
    result = mi.install(hub, InstallSpec("uv", "p", "9.9"), now=NOW, run=run)
    assert not result.ok and result.version == "9.9"
    assert "no matching version" in result.error
    assert "--exclude-newer" in result.error and "2026-10-26T00:00:00Z" in result.error


def test_github_download_failure(hub: HubPaths) -> None:
    spec = InstallSpec(
        "github", "tool", url="https://e.test/tool", sha256_url="https://e.test/s"
    )
    result = mi.install(hub, spec, run=FakeRun())
    assert not result.ok and result.error.startswith("download failed (exit 22)")


def test_github_zip_install(hub: HubPaths) -> None:
    body = _zip({"pkg/tool": b"ZIPBIN"})
    url = "https://e.test/tool.zip"
    run = FakeRun({"sums": (0, hashlib.sha256(body).hexdigest() + "\n", "")})
    run.files[url] = body
    spec = InstallSpec("github", "tool", url=url, sha256_url="https://e.test/sums")
    result = mi.install(hub, spec, run=run)
    assert result.ok, result.error
    assert (hub.mcp_dir / "bin" / "tool").read_bytes() == b"ZIPBIN"


def test_install_catches_oserror(hub: HubPaths) -> None:
    def boom(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("npm")

    result = mi.install(hub, InstallSpec("npm", "pkg"), now=NOW, run=boom)
    assert not result.ok and "npm" in result.error


# ---- flag drift ----------------------------------------------------------------
def test_registry_flags_dedupes() -> None:
    assert mi.registry_flags(["--a=1", "-b", "--a", "--", "--c"]) == ["--a", "--c"]


def test_flag_drift_edge_cases(hub: HubPaths) -> None:
    _registry(
        hub,
        {
            "remote": {"url": "https://x"},
            "plain": {"command": "srv", "args": ["serve", "--help"]},
            "s": {"command": "srv", "args": ["--ro"]},
        },
    )
    assert mi.flag_drift(hub, "remote").error == "no stdio server with this name"
    assert mi.flag_drift(hub, "missing").error
    plain = mi.flag_drift(hub, "plain", run=FakeRun())
    assert plain.error == "" and plain.checked == []

    def oserr(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise OSError("no such file")

    assert mi.flag_drift(hub, "s", run=oserr).error == "cannot run: no such file"
    empty = mi.flag_drift(hub, "s", run=FakeRun())
    assert empty.error == "--help printed nothing" and empty.checked == ["--ro"]
    ok = mi.flag_drift(hub, "s", run=FakeRun({"--help": (0, "", "  --ro  x\n")}))
    assert ok.missing == [] and ok.error == ""


# ---- CLI -----------------------------------------------------------------------
def _install_args(**kw: Any) -> argparse.Namespace:
    base: dict[str, Any] = {
        "kind": "uv",
        "spec": "p",
        "version": "1.0",
        "url": None,
        "sha256_url": None,
        "allow_scripts": False,
        "min_age_days": None,
        "yes": False,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def test_cmd_install_declined(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda _p: "n")
    called: list[Any] = []
    monkeypatch.setattr(mi, "install", lambda *a, **k: called.append(a))
    assert mi.cmd_install(_install_args(), hub) == 1
    out = capsys.readouterr().out
    assert "uv tool install p==1.0" in out and "not installed" in out
    assert called == []


def test_cmd_install_success_and_failure(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def fake_install(paths: HubPaths, spec: InstallSpec, **kw: Any) -> Any:
        seen.update(kw)
        return mi.InstallResult(spec, True, "1.0", "uv tool", ["note one"])

    monkeypatch.setattr(mi, "install", fake_install)
    monkeypatch.setattr("builtins.input", lambda _p: "yes")
    assert mi.cmd_install(_install_args(min_age_days=3), hub) == 0
    out = capsys.readouterr().out
    assert "installed p 1.0 -> uv tool" in out and "  note one" in out
    assert seen["min_age_days"] == 3

    monkeypatch.setattr(
        mi, "install", lambda p, s, **k: mi.InstallResult(s, False, error="boom")
    )
    assert mi.cmd_install(_install_args(yes=True), hub) == 1
    assert "install p: boom" in capsys.readouterr().out


def test_cmd_drift_and_dispatch(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _registry(
        hub,
        {
            "a": {"command": "x"},
            "b": {"command": "x"},
            "c": {"command": "x"},
            "r": {"url": "https://x"},
        },
    )
    reports = {
        "a": mi.DriftReport("a", error="--help timed out (10s)"),
        "b": mi.DriftReport("b", missing=["--ro"], checked=["--ro"]),
        "c": mi.DriftReport("c", checked=["--x"]),
    }
    monkeypatch.setattr(mi, "flag_drift", lambda paths, name: reports[name])
    args = argparse.Namespace(agents_command="mcp", mcp_command="drift", names=[])
    assert mi.dispatch_part2(args, hub) == 1
    out = capsys.readouterr().out
    assert "?    a: --help timed out" in out
    assert "WARN b: not in --help: --ro" in out
    assert "ok   c (1 flag(s) checked)" in out

    only_c = argparse.Namespace(agents_command="mcp", mcp_command="drift", names=["c"])
    assert mi.dispatch_part2(only_c, hub) == 0


def test_dispatch_routes(hub: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents import secret_store

    monkeypatch.setattr(secret_store, "cmd_secret_set", lambda a, p: 7)
    monkeypatch.setattr(mi, "cmd_install", lambda a, p: 5)
    assert (
        mi.dispatch_part2(
            argparse.Namespace(agents_command="secret", secret_command="set"), hub
        )
        == 7
    )
    assert (
        mi.dispatch_part2(
            argparse.Namespace(agents_command="mcp", mcp_command="install"), hub
        )
        == 5
    )
    assert mi.dispatch_part2(argparse.Namespace(agents_command="sync"), hub) is None
    assert (
        mi.dispatch_part2(
            argparse.Namespace(agents_command="mcp", mcp_command="other"), hub
        )
        is None
    )
