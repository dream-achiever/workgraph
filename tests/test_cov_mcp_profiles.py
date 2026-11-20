# SPDX-License-Identifier: Apache-2.0
"""Extra coverage for MCP profiles: edge cases, sync and the text CLI."""

from __future__ import annotations

import json
from argparse import ArgumentParser, Namespace
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import mcp_profiles as mp
from workgraph.agents.context import HubPaths, SyncContext

SERVERS: dict[str, Any] = {
    "git": {"command": "uvx", "args": ["mcp-server-git"]},
    "db-prod-unguarded": {
        "command": "db-mcp",
        "workgraph": {"environments": ["prod"], "enforced_by": "server-flag"},
    },
    "prod-remote": {
        "url": "https://mcp.example.test/sse",
        "workgraph": {"environments": ["prod"]},
    },
}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path)
    hub.mcp_dir.mkdir(parents=True)
    hub.agents_dir.mkdir(parents=True)
    hub.registry.write_text(json.dumps({"servers": SERVERS}))
    return hub


def test_load_bad_json_names_the_file(paths: HubPaths) -> None:
    mp.store_path(paths).write_text("{not json")
    with pytest.raises(ValueError, match=r"mcp-profiles\.json"):
        mp.load(paths)


@pytest.mark.parametrize("raw", ['["a"]', '{"profiles": []}', '{"x": 1}'])
def test_load_wrong_shape_is_empty(paths: HubPaths, raw: str) -> None:
    mp.store_path(paths).write_text(raw)
    assert mp.load(paths) == {}


def test_load_drops_non_dict_profiles(paths: HubPaths) -> None:
    mp.store_path(paths).write_text(
        json.dumps({"profiles": {"a": {"servers": ["git"]}, "b": "junk"}})
    )
    assert list(mp.load(paths)) == ["a"]


def test_atomic_write_cleans_tmp_on_failure(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = paths.agents_dir / "x.json"

    def boom(*_a: Any) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(mp.os, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        mp._atomic_write(target, "hi", 0o600)
    assert not target.exists()
    assert not [p for p in paths.agents_dir.iterdir() if p.name.startswith(".x")]


def test_refusal_production_remote() -> None:
    assert "remote" in mp.refusal(SERVERS["prod-remote"])
    assert mp.refusal(SERVERS["git"]) == ""


def test_add_requires_servers(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="at least one"):
        mp.add(paths, "code", [])


def test_add_dedupes_servers(paths: HubPaths) -> None:
    prof = mp.add(paths, "code", ["git", "git"])
    assert prof["servers"] == ["git"]


def test_remove_unknown(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="no profile"):
        mp.remove(paths, "nope")


def test_render_bad_client_and_unknown_profile(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="client must be"):
        mp.render(paths, "code", client="cursor")
    with pytest.raises(ValueError, match="no profile"):
        mp.render(paths, "missing")


def test_render_skips_removed_and_unsafe_servers(paths: HubPaths) -> None:
    mp.store_path(paths).write_text(
        json.dumps(
            {"profiles": {"p": {"servers": ["git", "gone", "db-prod-unguarded"]}}}
        )
    )
    text, skipped = mp.render(paths, "p")
    assert list(json.loads(text)["mcpServers"]) == ["git"]
    assert any("gone: no longer in the registry" in s for s in skipped)
    assert any(s.startswith("db-prod-unguarded:") for s in skipped)


def test_write_unchanged_second_time(paths: HubPaths) -> None:
    mp.add(paths, "code", ["git"])
    [(_, first, _)] = mp.write(paths)
    [(_, second, _)] = mp.write(paths)
    assert first is True and second is False


def test_sync_no_profiles_and_dry_run(paths: HubPaths) -> None:
    ctx = SyncContext(paths)
    mp.sync_profiles(ctx)
    assert ctx.lines == [] and ctx.warnings == []
    mp.add(paths, "code", ["git"])
    dry = SyncContext(paths, dry_run=True)
    mp.sync_profiles(dry)
    assert not (mp.out_dir(paths) / "code.claude.json").exists()


def test_sync_warns_on_skipped_and_errors(paths: HubPaths) -> None:
    mp.store_path(paths).write_text(
        json.dumps({"profiles": {"p": {"servers": ["git", "gone"]}}})
    )
    ctx = SyncContext(paths)
    mp.sync_profiles(ctx)
    assert any("left out gone" in w for w in ctx.warnings)
    mp.store_path(paths).write_text("{bad")
    ctx2 = SyncContext(paths)
    mp.sync_profiles(ctx2)
    assert any("mcp profiles not written" in w for w in ctx2.warnings)


def test_parser_builds(paths: HubPaths) -> None:
    parser = ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    mp.add_profile_parser(sub)
    args = parser.parse_args(["profile", "add", "code", "--server", "git"])
    assert args.profile_command == "add" and args.server == ["git"]
    args = parser.parse_args(["profile", "write", "--client", "claude"])
    assert args.names == []


def _ns(**kw: Any) -> Namespace:
    kw.setdefault("json", False)
    return Namespace(**kw)


def test_cli_text_flow(paths: HubPaths, capsys: pytest.CaptureFixture[str]) -> None:
    assert mp.cmd_profile(_ns(profile_command="list"), paths) == 0
    assert "no profiles" in capsys.readouterr().out

    rc = mp.cmd_profile(
        _ns(profile_command="add", name="code", server=["git"], description="d"),
        paths,
    )
    out = capsys.readouterr().out
    assert rc == 0 and "profile code: git" in out and "--mcp-config" in out

    assert mp.cmd_profile(_ns(profile_command="list"), paths) == 0
    assert "code" in capsys.readouterr().out

    rc = mp.cmd_profile(_ns(profile_command="write", names=[], client="claude"), paths)
    assert rc == 0 and "unchanged" in capsys.readouterr().out

    rc = mp.cmd_profile(
        _ns(profile_command="write", names=["code"], client="claude", json=True),
        paths,
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)[0]["changed"] is False

    assert mp.cmd_profile(_ns(profile_command="remove", name="code"), paths) == 0
    assert "removed profile code" in capsys.readouterr().out


def test_cli_write_with_skipped_returns_1(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    mp.store_path(paths).write_text(
        json.dumps({"profiles": {"p": {"servers": ["git", "gone"]}}})
    )
    rc = mp.cmd_profile(_ns(profile_command="write", names=[], client="claude"), paths)
    out = capsys.readouterr().out
    assert rc == 1 and "written" in out and "left out gone" in out


def test_cli_remove_json_and_text_error(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    mp.add(paths, "code", ["git"])
    mp.write(paths)
    rc = mp.cmd_profile(_ns(profile_command="remove", name="code", json=True), paths)
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["removed"] == "code" and len(data["files"]) == 1
    rc = mp.cmd_profile(_ns(profile_command="remove", name="code"), paths)
    assert rc == 1 and "mcp profile: no profile" in capsys.readouterr().err


def test_cli_unknown_command(paths: HubPaths) -> None:
    with pytest.raises(ValueError, match="unknown profile command"):
        mp.cmd_profile(_ns(profile_command="bogus"), paths)
