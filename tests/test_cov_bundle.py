# SPDX-License-Identifier: Apache-2.0
"""Team bundle edge cases: placeholders, skips, final scan, import CLI (C9)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths, bundle


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.mcp_dir.mkdir(parents=True)
    paths.skills_dir.mkdir(parents=True)
    paths.registry.write_text(json.dumps({"servers": {}}))
    return paths


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    bundle.add_bundle_parser(parser.add_subparsers(dest="agents_command"))
    return parser


def _skill(paths: HubPaths, name: str, text: str = "---\nname: x\n---\n") -> Path:
    folder = paths.skills_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    return folder


def test_toml_value_refuses_unknown_types() -> None:
    assert bundle.toml_value({}) == "{}"
    assert bundle.toml_value(1.5) == "1.5"
    assert bundle.toml_value(False) == "false"
    with pytest.raises(ValueError, match="cannot write NoneType as TOML"):
        bundle.toml_value(None)
    with pytest.raises(ValueError, match="cannot write set"):
        bundle.toml_value({1})


def test_placeholder_reference_variants() -> None:
    assert bundle.placeholder_reference("keychain:svc/acct") == "keychain:svc/<account>"
    assert bundle.placeholder_reference("keychain:svc") == "keychain:svc"
    assert bundle.placeholder_reference("env:HOME") == "env:HOME"


def test_env_placeholders_shapes() -> None:
    assert bundle._env_placeholders(["not", "a", "dict"], "env") == {}
    table = {
        "A": {"from": "keychain:svc/me"},
        "B": {"from": 3},
        "C": "literal-not-a-reference",
    }
    out = bundle._env_placeholders(table, "env_from")
    assert out == {
        "A": "keychain:svc/<account>",
        "B": "<reference>",
        "C": "<reference>",
    }
    assert bundle._env_placeholders({"H": "v"}, "headers") == {"H": "<value>"}


def test_shareable_servers_skips_entries_without_command(hub: HubPaths) -> None:
    hub.registry.write_text(
        json.dumps(
            {
                "servers": {
                    "empty": {"env": {"A": "1"}},
                    "web": {"url": "https://x.example.com", "headers": {"K": "v"}},
                }
            }
        )
    )
    servers, skipped = bundle.shareable_servers(hub)
    assert list(servers) == ["web"]
    assert servers["web"]["headers"] == {"K": "<value>"}
    assert skipped == []


def test_shareable_connections_skips_secret_values(hub: HubPaths) -> None:
    (hub.agents_dir / "connections.json").write_text(
        json.dumps(
            {
                "connections": {
                    "leaky": {
                        "kind": "mysql",
                        "hosts": ["h"],
                        "password": "ghp_" + "b" * 36,
                    },
                    "fine": {
                        "kind": "redis",
                        "hosts": ["r"],
                        "secret": "keychain:r/me",
                        "tls": {"enabled": True, "ca": "/x/ca.pem"},
                    },
                }
            }
        )
    )
    conns, skipped = bundle.shareable_connections(hub)
    assert list(conns) == ["fine"]
    assert conns["fine"]["secret"] == "keychain:r/<account>"
    assert conns["fine"]["tls"] == {"enabled": True, "ca": "<path>"}
    assert skipped == ["connection leaky: holds a secret value"]


def test_lock_entries_bad_shapes(hub: HubPaths) -> None:
    lock = hub.agents_dir / ".skill-lock.json"
    assert bundle._lock_entries(hub) == {}
    lock.write_text("{not json")
    assert bundle._lock_entries(hub) == {}
    lock.write_text(json.dumps(["list"]))
    assert bundle._lock_entries(hub) == {}
    lock.write_text(json.dumps({"skills": ["x"]}))
    assert bundle._lock_entries(hub) == {}
    lock.write_text(json.dumps({"skills": {"locked": {}}}))
    assert bundle._lock_entries(hub) == {"locked": {}}


def test_owned_skills_filters(hub: HubPaths, tmp_path: Path) -> None:
    _skill(hub, "mine")
    _skill(hub, "locked")
    _skill(hub, "preamble", "---\nname: p\npreamble-tier: 2\n---\n")
    (hub.skills_dir / "no-skill-md").mkdir()
    (hub.skills_dir / "file.txt").write_text("x")
    _skill(hub, "binary").joinpath("SKILL.md").write_bytes(b"\xff\xfe\x00bad")
    (hub.agents_dir / ".skill-lock.json").write_text(
        json.dumps({"skills": {"locked": {}}})
    )
    assert bundle.owned_skills(hub) == ["mine"]
    assert bundle.owned_skills(HubPaths(tmp_path / "nobody")) == []


def test_copy_skill_skips_junk_and_refuses_secrets(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "__pycache__").mkdir(parents=True)
    (src / "__pycache__" / "m.pyc").write_bytes(b"\x00")
    (src / "SKILL.md").write_text("---\nname: s\n---\nUse it.\n")
    (src / "run.log").write_text("noise")
    (src / "ref").mkdir()
    (src / "ref" / "notes.md").write_text("more notes\n")
    (src / "link.md").symlink_to(src / "SKILL.md")
    dest = tmp_path / "dest"
    assert bundle._copy_skill(src, dest) == []
    copied = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
    assert copied == ["SKILL.md", "ref/notes.md"]

    (src / "ref" / "key.md").write_text("token: ghp_" + "c" * 36 + "\n")
    dest2 = tmp_path / "dest2"
    hits = bundle._copy_skill(src, dest2)
    assert hits and hits[0].startswith("ref/key.md: ")
    assert not dest2.exists()  # nothing copied


def test_version_unknown_when_metadata_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata

    def boom(_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError("workgraph")

    monkeypatch.setattr(importlib.metadata, "version", boom)
    assert bundle._version() == "unknown"


def test_export_refuses_runconfigs_with_home_paths(
    hub: HubPaths, tmp_path: Path
) -> None:
    manifest = tmp_path / "ws" / ".workgraph" / "runconfigs.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        '[[service]]\nname="a"\nrepo="a"\nkind="command"\n'
        f'command=["{hub.home}/bin/run"]\n'
    )
    result = bundle.export_bundle(hub, tmp_path / "b", runconfigs=manifest)
    assert ".workgraph/runconfigs.toml" not in result.files
    assert any("runconfigs: uses paths inside your home" in s for s in result.skipped)
    assert not (tmp_path / "b" / ".workgraph" / "runconfigs.toml").exists()


def test_export_final_scan_removes_leaky_file(hub: HubPaths, tmp_path: Path) -> None:
    secret = "ghp_" + "d" * 36
    (hub.agents_dir / "hooks.json").write_text(
        json.dumps({"triggers": {"leak": {"pattern": "X", "message": secret}}})
    )
    out = tmp_path / "b"
    result = bundle.export_bundle(hub, out)
    assert "triggers.json" not in result.files
    assert not (out / "triggers.json").exists()
    assert any(
        s.startswith("triggers.json: removed, secret rule") for s in result.skipped
    )
    meta = json.loads((out / "bundle.json").read_text())
    assert "triggers.json" not in meta["files"]
    assert secret not in (out / "README.md").read_text()
    assert "(nothing to share yet)" in (out / "README.md").read_text()


def test_export_unknown_skill_and_secret_skill(hub: HubPaths, tmp_path: Path) -> None:
    _skill(hub, "good")
    _skill(hub, "bad", "---\nname: b\n---\nAPI_TOKEN = 'abcdefgh12345678'\n")
    with pytest.raises(ValueError, match="not a skill you own: ghost"):
        bundle.export_bundle(hub, tmp_path / "x", include_skills=["ghost"])
    result = bundle.export_bundle(hub, tmp_path / "y", include_skills=["all"])
    assert result.skills == ["good"]
    assert any(s.startswith("skill bad: SKILL.md:") for s in result.skipped)


def test_cmd_bundle_unknown_command(hub: HubPaths) -> None:
    with pytest.raises(ValueError, match="unknown bundle command 'zip'"):
        bundle.cmd_bundle(argparse.Namespace(bundle_command="zip"), hub)


def test_cmd_bundle_export_lists_skills(
    hub: HubPaths,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _skill(hub, "good")
    args = _parser().parse_args(
        ["bundle", "export", str(tmp_path / "b"), "--skills", " good , "]
    )
    assert bundle.cmd_bundle(args, hub) == 0
    out = capsys.readouterr().out
    assert "  skills/good/" in out
    assert "skills you own" not in out
    assert out.rstrip().endswith("see its README.md")


def _export_for_import(tmp_path: Path) -> Path:
    src = HubPaths(tmp_path / "src")
    src.mcp_dir.mkdir(parents=True)
    src.skills_dir.mkdir(parents=True)
    src.registry.write_text(json.dumps({"servers": {}}))
    (src.agents_dir / "connections.json").write_text(
        json.dumps({"connections": {"orders": {"kind": "mysql", "hosts": ["h"]}}})
    )
    (src.agents_dir / "hooks.json").write_text(
        json.dumps({"triggers": {"ticket": {"pattern": "A-\\d+", "message": "go"}}})
    )
    _skill(src, "shared")
    out = tmp_path / "bundle"
    bundle.export_bundle(src, out, include_skills=["shared"])
    return out


def test_cmd_import_dry_run_text(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _export_for_import(tmp_path)
    args = _parser().parse_args(["bundle", "import", str(out)])
    assert bundle.cmd_bundle(args, hub) == 0
    text = capsys.readouterr().out
    assert "  would add connection orders" in text
    assert "  would stage trigger ticket" in text
    assert "skills in the bundle (add with --skills a,b or all): shared" in text
    assert text.rstrip().endswith("dry run: nothing changed; run again with --yes")
    assert not (hub.agents_dir / "connections.json").exists()


def test_cmd_import_apply_text_and_json(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _export_for_import(tmp_path)
    args = _parser().parse_args(
        ["bundle", "import", str(out), "--skills", "shared,ghost", "--yes"]
    )
    assert bundle.cmd_bundle(args, hub) == 0
    text = capsys.readouterr().out
    assert "  add connection orders" in text
    assert "  copy skill shared" in text
    assert "  skipped: skill ghost: not in the bundle" in text
    assert "  todos opened: " in text
    assert "dry run" not in text
    assert (hub.skills_dir / "shared" / "SKILL.md").is_file()

    args = _parser().parse_args(["bundle", "import", str(out), "--json"])
    assert bundle.cmd_bundle(args, hub) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["applied"] is False
    assert data["connections"] == []  # already added by the run above


def test_cmd_import_refuses_non_bundle(
    hub: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _parser().parse_args(["bundle", "import", str(tmp_path)])
    assert bundle.cmd_bundle(args, hub) == 2
    assert capsys.readouterr().out.startswith("bundle import: ")
