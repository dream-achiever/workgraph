# SPDX-License-Identifier: Apache-2.0
"""Team bundle export (product plan C9)."""

from __future__ import annotations

import argparse
import json
import tomllib
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, bundle
from workgraph.agents.projects import _team_profile_servers


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.mcp_dir.mkdir(parents=True)
    paths.skills_dir.mkdir(parents=True)
    paths.registry.write_text(
        json.dumps(
            {
                "servers": {
                    "docs": {"url": "https://mcp.example.com/mcp"},
                    "db": {
                        "command": "npx",
                        "args": ["-y", "some-mcp", "--read-only"],
                        "env": {"DB_HOST": "db.internal", "LOG": "1"},
                        "env_from": {"DB_PASSWORD": "keychain:db/alice"},
                        "workgraph": {"environments": ["qa"], "access": "read-only"},
                        "_approved": "2026-11-01",
                    },
                    "leaky": {"command": "x", "args": ["--token", "ghp_" + "a" * 30]},
                    "mine": {"command": str(paths.home / "bin" / "tool")},
                    "private": {"command": "y"},
                },
                "_local_only": ["private"],
            }
        )
    )
    (paths.agents_dir / "connections.json").write_text(
        json.dumps(
            {
                "connections": {
                    "orders-qa": {
                        "kind": "mysql",
                        "hosts": ["db.qa.example.com"],
                        "username": "alice",
                        "secret": "keychain:orders-db/alice",
                        "tls": {"ca": str(paths.home / "ca.pem")},
                    }
                }
            }
        )
    )
    (paths.agents_dir / "hooks.json").write_text(
        json.dumps({"triggers": {"ticket": {"pattern": "ABC-\\d+", "message": "go"}}})
    )
    for name, head in (
        ("my-skill", "---\nname: my-skill\n---\nDo things.\n"),
        ("gstack-thing", "---\ndescription: x (gstack)\n---\n"),
        ("secret-skill", "---\nname: s\n---\nAPI_TOKEN = 'abcdefgh12345678'\n"),
        ("graphify", "---\nname: graphify\n---\n"),
    ):
        (paths.skills_dir / name).mkdir()
        (paths.skills_dir / name / "SKILL.md").write_text(head)
    (paths.skills_dir / "linked").symlink_to(paths.skills_dir / "my-skill")
    return paths


def test_export_contents_and_no_secrets(hub: HubPaths, tmp_path: Path) -> None:
    out = tmp_path / "bundle"
    result = bundle.export_bundle(hub, out, include_skills=["my-skill"])
    assert result.servers == ["db", "docs"]
    assert any("leaky" in s for s in result.skipped)
    assert any("mine" in s for s in result.skipped)
    assert any("private: local-only" in s for s in result.skipped)
    assert result.available_skills == ["my-skill", "secret-skill"]
    assert result.skills == ["my-skill"]
    assert (out / "skills/my-skill/SKILL.md").is_file()

    servers = json.loads((out / "mcp-servers.json").read_text())["servers"]
    assert servers["db"]["env"] == {"DB_HOST": "<value>", "LOG": "<value>"}
    assert servers["db"]["env_from"] == {"DB_PASSWORD": "keychain:db/<account>"}
    assert servers["db"]["workgraph"]["access"] == "read-only"
    assert "_approved" not in servers["db"]

    conn = json.loads((out / "connections.json").read_text())["connections"]
    assert conn["orders-qa"]["secret"] == "keychain:orders-db/<account>"
    assert conn["orders-qa"]["username"] == "<username>"
    assert conn["orders-qa"]["tls"] == {"ca": "<path>"}

    assert "ticket" in json.loads((out / "triggers.json").read_text())["triggers"]
    text = "".join(p.read_text() for p in out.rglob("*") if p.is_file())
    assert "alice" not in text and "ghp_" not in text
    assert "db.internal" not in text
    assert "workgraph agents approve" in (out / "README.md").read_text()


def test_profile_feeds_team_profile_flow(hub: HubPaths, tmp_path: Path) -> None:
    out = tmp_path / "bundle"
    bundle.export_bundle(hub, out)
    data = tomllib.loads((out / ".workgraph/agents.toml").read_text())
    assert set(data["servers"]) == {"db", "docs"}
    assert "env" not in data["servers"]["db"]
    staged = _team_profile_servers(out)
    assert staged["db"]["command"] == "npx"
    assert staged["docs"]["url"] == "https://mcp.example.com/mcp"


def test_skill_selection(hub: HubPaths, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a skill you own"):
        bundle.export_bundle(hub, tmp_path / "a", include_skills=["graphify"])
    result = bundle.export_bundle(hub, tmp_path / "b", include_skills=["all"])
    assert result.skills == ["my-skill"]
    assert any(s.startswith("skill secret-skill") for s in result.skipped)
    assert not (tmp_path / "b/skills/secret-skill").exists()
    none = bundle.export_bundle(hub, tmp_path / "c")
    assert none.skills == [] and not (tmp_path / "c/skills").exists()


def test_refuses_foreign_folder_but_refreshes_bundle(
    hub: HubPaths, tmp_path: Path
) -> None:
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "x").write_text("x")
    with pytest.raises(ValueError, match="not empty"):
        bundle.export_bundle(hub, foreign)
    out = tmp_path / "b"
    bundle.export_bundle(hub, out, include_skills=["my-skill"])
    bundle.export_bundle(hub, out)
    assert not (out / "skills").exists()
    assert (out / "bundle.json").is_file()


def test_runconfigs_included(hub: HubPaths, tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".workgraph").mkdir(parents=True)
    (ws / ".workgraph/runconfigs.toml").write_text(
        '[[service]]\nname="a"\nrepo="a"\nkind="command"\ncommand=["make"]\n'
    )
    out = tmp_path / "b"
    result = bundle.export_bundle(hub, out, runconfigs=ws)
    assert ".workgraph/runconfigs.toml" in result.files
    assert (out / ".workgraph/runconfigs.toml").read_text().startswith("[[service]]")


def test_toml_writer_round_trips() -> None:
    servers = {
        "a b": {
            "command": 'x "q"',
            "args": ["-y", "z"],
            "workgraph": {"environments": ["qa"], "n": 1, "ok": True},
        }
    }
    data = tomllib.loads(bundle.render_profile(servers))
    assert data["servers"] == servers


def test_cli(
    hub: HubPaths,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    parser = argparse.ArgumentParser()
    bundle.add_bundle_parser(parser.add_subparsers(dest="agents_command"))
    args = parser.parse_args(
        ["bundle", "export", str(tmp_path / "b"), "--runconfigs", str(tmp_path)]
    )
    with pytest.raises(ValueError, match="no run-configuration manifest"):
        bundle.cmd_bundle(args, hub)
    assert not (tmp_path / "b").exists()  # nothing written before validation
    args = parser.parse_args(["bundle", "export", str(tmp_path / "c")])
    assert bundle.cmd_bundle(args, hub) == 0
    out = capsys.readouterr().out
    assert "skills you own" in out and "my-skill" in out


def test_refresh_never_deletes_outside_the_bundle(tmp_path: Path) -> None:
    from workgraph.agents.bundle import _clear_earlier_bundle

    outside = tmp_path / "precious.txt"
    outside.write_text("keep")
    out = tmp_path / "bundle"
    out.mkdir()
    (out / "bundle.json").write_text(json.dumps({"files": ["../precious.txt"]}))
    (out / "README.md").write_text("old")
    (out / "mcp-servers.json").symlink_to(outside)
    _clear_earlier_bundle(out)
    assert outside.read_text() == "keep"
    assert not (out / "README.md").exists()


# ---- import (plan v3 V2-3) ---------------------------------------------------
def _teammate(tmp_path: Path) -> HubPaths:
    other = HubPaths(tmp_path / "mate")
    other.mcp_dir.mkdir(parents=True)
    other.skills_dir.mkdir(parents=True)
    (other.agents_dir / "connections.json").write_text(
        json.dumps(
            {"connections": {"keep-mine": {"kind": "mysql", "hosts": ["x.local"]}}}
        )
    )
    return other


def test_import_dry_run_changes_nothing(hub: HubPaths, tmp_path: Path) -> None:
    from workgraph.agents.bundle_import import import_bundle

    out = tmp_path / "bundle"
    bundle.export_bundle(hub, out, include_skills=["my-skill"])
    mate = _teammate(tmp_path)
    before = (mate.agents_dir / "connections.json").read_text()
    result = import_bundle(mate, out, skills=["all"])
    assert result.connections == ["orders-qa"]
    assert result.triggers == ["ticket"]
    assert result.skills == ["my-skill"]
    assert (mate.agents_dir / "connections.json").read_text() == before
    assert not (mate.skills_dir / "my-skill").exists()
    assert not (mate.agents_dir / "pending").exists()


def test_import_applies_connections_stages_triggers_copies_skills(
    hub: HubPaths, tmp_path: Path
) -> None:
    from workgraph.agents import connections, pending
    from workgraph.agents.bundle_import import import_bundle

    out = tmp_path / "bundle"
    bundle.export_bundle(hub, out, include_skills=["my-skill"])
    mate = _teammate(tmp_path)
    result = import_bundle(mate, out, apply=True, skills=["my-skill", "nope"])

    conns = connections.load_connections(mate)
    assert set(conns) == {"keep-mine", "orders-qa"}
    assert conns["orders-qa"]["username"] == "<username>"  # placeholder kept
    assert "alice" not in json.dumps(conns)
    # the trigger is staged for the developer, never merged into hooks.json
    assert not (mate.agents_dir / "hooks.json").exists()
    assert [r["name"] for r in pending.list_proposals(mate)] == ["ticket"]
    assert (mate.skills_dir / "my-skill" / "SKILL.md").is_file()
    assert any("nope: not in the bundle" in s for s in result.skipped)
    assert len(result.todos) == 2  # connection fill-in + trigger review

    # a second import keeps what the teammate already has
    again = import_bundle(mate, out, apply=True, skills=["my-skill"])
    assert again.connections == []
    assert any("my-skill: already in the hub" in s for s in again.skipped)


def test_import_refuses_a_folder_without_bundle_json(
    hub: HubPaths, tmp_path: Path
) -> None:
    from workgraph.agents.bundle_import import import_bundle

    with pytest.raises(ValueError, match=r"bundle\.json"):
        import_bundle(hub, tmp_path)
