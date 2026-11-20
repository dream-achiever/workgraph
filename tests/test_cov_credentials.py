# SPDX-License-Identifier: Apache-2.0
"""Coverage for ``workgraph.agents.credentials``: source parsing, presence
checks (with a fake runner, never the real Keychain), resolution order, hints
and tracked env files."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import credentials as creds
from workgraph.agents.context import HubPaths


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.agents_dir.mkdir(parents=True)
    paths.mcp_dir.mkdir(parents=True)
    return paths


def _done(rc: int, out: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], rc, out, "")


class Runner:
    def __init__(self, rc: int = 0, out: str = "", exc: Exception | None = None):
        self.rc, self.out, self.exc = rc, out, exc
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if self.exc:
            raise self.exc
        return _done(self.rc, self.out)


def _providers(hub: HubPaths) -> None:
    (hub.agents_dir / "secret-providers.toml").write_text(
        '[providers.vault]\ncommand = ["vault", "read", "{ref}"]\n'
    )


def test_is_source_and_validate() -> None:
    assert creds.is_source(5) is False
    assert creds.is_source("env:TOKEN") is True
    assert creds.is_source("envfile:/x/.env#KEY") is True
    assert creds.is_source("keychain:svc/acct") is True
    assert creds.is_source("plain-value") is False
    with pytest.raises(ValueError, match="non-empty"):
        creds.validate_sources([])
    with pytest.raises(ValueError, match="non-empty"):
        creds.validate_sources("env:X")
    with pytest.raises(ValueError, match="not a credential source"):
        creds.validate_sources(["env:X", "hunter2"])
    assert creds.validate_sources(["env:X"]) == ["env:X"]


def test_sources_prefers_list() -> None:
    assert creds.sources({"secrets": ["env:A", "env:B"], "secret": "env:C"}) == [
        "env:A",
        "env:B",
    ]
    assert creds.sources({"secrets": [], "secret": "env:C"}) == ["env:C"]
    assert creds.sources({"secret": ""}) == []
    assert creds.sources({}) == []


def test_git_tracked(tmp_path: Path) -> None:
    f = tmp_path / ".env"
    assert creds.git_tracked(tmp_path / "nodir" / ".env", Runner()) is False
    run = Runner(rc=0)
    assert creds.git_tracked(f, run) is True
    assert run.calls == [
        ["git", "-C", str(tmp_path), "ls-files", "--error-unmatch", ".env"]
    ]
    assert creds.git_tracked(f, Runner(rc=1)) is False
    assert creds.git_tracked(f, Runner(exc=OSError("no git"))) is False
    assert (
        creds.git_tracked(f, Runner(exc=subprocess.TimeoutExpired("git", 1))) is False
    )


def test_envfile_value(tmp_path: Path) -> None:
    f = tmp_path / ".env"
    assert creds._envfile_value(f, "K") is None
    f.write_text("# comment\nexport K='v1'\nOTHER=x\nnoequals\n")
    assert creds._envfile_value(f, "K") == "v1"
    assert creds._envfile_value(f, "MISSING") is None
    f.write_bytes(b"\xff\xfe\x00bad")
    assert creds._envfile_value(f, "K") is None


def test_check_env(hub: HubPaths) -> None:
    assert creds.check_source(hub, "env:T", env={"T": "x"}).present is True
    c = creds.check_source(hub, "env:T", env={"T": "  "})
    assert (c.present, c.reason) == (False, "not set")


def test_check_envfile(hub: HubPaths, tmp_path: Path) -> None:
    f = tmp_path / "s.env"
    src = f"envfile:{f}#KEY"
    assert creds.check_source(hub, src, run=Runner(rc=1)).reason == "file not found"
    f.write_text("KEY=\n")
    tracked = creds.check_source(hub, src, run=Runner(rc=0))
    assert tracked.present is False and "tracked by git" in tracked.reason
    assert creds.check_source(hub, src, run=Runner(rc=1)).reason == "key not in file"
    f.write_text("KEY=abc\n")
    assert creds.check_source(hub, src, run=Runner(rc=1)).present is True


def test_check_keychain_never_reads_value(hub: HubPaths) -> None:
    run = Runner(rc=0)
    assert creds.check_source(hub, "keychain:svc/acct", run=run).present is True
    assert run.calls == [
        ["security", "find-generic-password", "-s", "svc", "-a", "acct"]
    ]
    run = Runner(rc=44)
    c = creds.check_source(hub, "keychain:svc", run=run)
    assert (c.present, c.reason) == (False, "not in Keychain")
    assert "-w" not in run.calls[0] and "-a" not in run.calls[0]
    c = creds.check_source(hub, "keychain:svc", run=Runner(exc=OSError()))
    assert (c.present, c.reason) == (False, "OSError")


def test_check_cmd_provider_is_not_run(hub: HubPaths) -> None:
    run = Runner()
    c = creds.check_source(hub, "cmd:vault/path", run=run)
    assert (c.present, c.reason) == (False, "provider not declared")
    _providers(hub)
    assert creds.check_source(hub, "cmd:vault/path", run=run).present is True
    assert run.calls == []


def test_check_unsupported(hub: HubPaths) -> None:
    c = creds.check_source(hub, "ftp:nope")
    assert (c.present, c.reason) == (False, "unsupported source")


def test_envfile_warnings(tmp_path: Path) -> None:
    f = tmp_path / "s.env"
    assert creds.envfile_warnings("env:X") == []
    assert creds.envfile_warnings(f"envfile:{f}#K") == []
    f.write_text("K=v")
    f.chmod(0o644)
    assert creds.envfile_warnings(f"envfile:{f}#K") == [
        f"envfile:{f}#K: mode 0o644, expected 0o600"
    ]
    f.chmod(0o600)
    assert creds.envfile_warnings(f"envfile:{f}#K") == []


def test_try_sources_stops_at_first_present(hub: HubPaths, tmp_path: Path) -> None:
    f = tmp_path / "s.env"
    f.write_text("K=v")
    f.chmod(0o640)
    items = ["env:A", f"envfile:{f}#K", "env:B"]
    res = creds.try_sources(hub, items, run=Runner(rc=1), env={"B": "x"})
    assert res.ok and res.used == f"envfile:{f}#K"
    assert res.tried == items[:2]
    assert res.reason() == ""
    assert len(res.warnings) == 1
    empty = creds.try_sources(hub, [], env={})
    assert not empty.ok and empty.reason() == "no credential source"
    miss = creds.try_sources(hub, ["env:A"], env={})
    assert miss.reason() == "missing credential (env:A: not set)"


def test_resolve_first(hub: HubPaths, tmp_path: Path) -> None:
    f = tmp_path / "s.env"
    f.write_text("K=fromfile\n")
    value, res = creds.resolve_first(
        hub, ["env:A", f"envfile:{f}#K"], run=Runner(rc=1), env={"A": ""}
    )
    assert value == "fromfile"
    assert [c.present for c in res.checks] == [False, True]
    assert res.checks[0].reason == "empty"

    with pytest.raises(ValueError, match="tracked by git"):
        creds.resolve_first(hub, [f"envfile:{f}#K"], run=Runner(rc=0), env={})

    run = Runner(rc=0, out="kc-secret\n")
    value, res = creds.resolve_first(hub, ["keychain:svc/a"], run=run, env={})
    assert value == "kc-secret" and res.used == "keychain:svc/a"
    assert run.calls[0][-1] == "-w"

    with pytest.raises(ValueError, match="unknown secret provider"):
        creds.resolve_first(hub, ["cmd:nope/x"], run=Runner(), env={})
    with pytest.raises(ValueError, match="no credential source"):
        creds.resolve_first(hub, [], env={})


def test_resolve_first_uses_os_environ(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WG_COV_CRED", "envval")
    assert creds.resolve_first(hub, ["env:WG_COV_CRED"])[0] == "envval"


def test_fix_hint() -> None:
    assert creds.fix_hint("keychain:s/a") == "workgraph agents secret set keychain:s/a"
    assert creds.fix_hint("env:T").startswith("export T=...")
    assert creds.fix_hint("envfile:/p/.env#K") == (
        "add K=... to /p/.env (git-ignored, chmod 600)"
    )
    assert "secret-providers.toml" in creds.fix_hint("cmd:vault/x")
    assert creds.fix_hint("weird") == "add a credential source"


def _connections(hub: HubPaths, data: object) -> None:
    from workgraph.agents.connections import registry_path

    registry_path(hub).write_text(json.dumps(data))


def test_tracked_secret_files(hub: HubPaths, tmp_path: Path) -> None:
    assert creds.tracked_secret_files(hub, Runner(rc=0)) == []
    _connections(hub, [1])
    assert creds.tracked_secret_files(hub, Runner(rc=0)) == []
    f = tmp_path / "a.env"
    f.write_text("K=v")
    _connections(
        hub,
        {
            "connections": {
                "b": {"secrets": ["env:X", f"envfile:{f}#K"]},
                "a": {"secret": f"envfile:{tmp_path / 'missing.env'}#K"},
            }
        },
    )
    assert creds.tracked_secret_files(hub, Runner(rc=0)) == [("b", f)]
    assert creds.tracked_secret_files(hub, Runner(rc=1)) == []
