# SPDX-License-Identifier: Apache-2.0
"""Coverage for ``workgraph.agents.adopt``: table validation, state edge
cases, plan JSON, apply/undo refusals and the ``agents adopt`` CLI."""

from __future__ import annotations

import argparse
import json
import plistlib
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import adopt
from workgraph.agents import adopt_launchd as al
from workgraph.agents.context import HubPaths


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    adopt.bin_dir(paths).mkdir(parents=True)
    return paths


def _script(paths: HubPaths, name: str) -> Path:
    p = adopt.bin_dir(paths) / name
    p.write_text('#!/bin/sh\necho "orig $*"\n')
    p.chmod(0o755)
    return p


def _user_table(paths: HubPaths, text: str) -> None:
    adopt.user_table_path(paths).write_text(text)


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    adopt.add_adopt_parser(sub)
    return parser.parse_args(["adopt", *argv])


# ---- owner table ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("toml", "match"),
    [
        ('[scripts.m]\ncommand = ["a", 1]\n', "argv must be a list of strings"),
        ("[scripts.m.subcommands]\nx = 'agents'\n", "argv must be a list of strings"),
        (
            '[scripts.m]\ncommand = ["agents"]\n[[scripts.m.settings]]\nfrom = "a"\n',
            "settings needs from, to, map",
        ),
        (
            '[scripts.m]\ncommand = ["agents"]\n'
            '[[scripts.m.settings]]\nfrom = "a"\nto = "b"\nmap = "x"\n',
            "settings needs from, to, map",
        ),
        ("[scripts.m\n", "adopt.toml"),
    ],
)
def test_bad_user_tables(tmp_path: Path, toml: str, match: str) -> None:
    paths = _hub(tmp_path)
    _user_table(paths, toml)
    with pytest.raises(ValueError, match=match):
        adopt.load_owners(paths)


def test_bad_table_names_the_user_file(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _user_table(paths, '[scripts.m]\ncommand = ["a", 1]\n')
    with pytest.raises(ValueError, match=str(adopt.user_table_path(paths))):
        adopt.load_owners(paths)


def test_owned_text_for_full_and_partial() -> None:
    full = adopt.Owner("x", command=("agents", "lint"))
    assert full.owned() == "workgraph agents lint"
    part = adopt.Owner("y", subcommands={"a": ("agents", "a"), "b": ("b",)})
    assert part.owned() == "a -> workgraph agents a, b -> workgraph b"


# ---- state ----------------------------------------------------------------------
def test_state_of_unreadable_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _hub(tmp_path)
    _script(paths, "handoff")
    real = Path.read_text

    def boom(self: Path, *a: Any, **k: Any) -> str:
        if self.name == "handoff":
            raise OSError("denied")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", boom)
    assert adopt.state_of(paths, "handoff") == "missing"


def test_alias_text_fixed_date_and_quoting(tmp_path: Path) -> None:
    owner = adopt.Owner("n", command=("agents", "x y"))
    text = adopt.alias_text(owner, tmp_path / "with space" / "n", today="2026-01-02")
    assert f"{adopt.MARKER} (2026-01-02)" in text
    assert f"exec '{tmp_path}/with space/n'" in text
    assert 'exec "$WG" agents \'x y\' "$@"' in text


# ---- plan / apply / undo ----------------------------------------------------------
def test_read_json_rejects_non_object(tmp_path: Path) -> None:
    f = tmp_path / "a.json"
    f.write_text("[1]")
    with pytest.raises(ValueError, match="must be a JSON object"):
        adopt._read_json(f)
    f.write_text("")
    assert adopt._read_json(f) == {}


def test_plan_to_json(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    _script(paths, "localai")
    (paths.agents_dir / "localai.json").write_text(json.dumps({"fast": "m:4b"}))
    data = adopt.plan(paths, "localai").to_json()
    assert data["name"] == "localai"
    assert data["script"] == str(adopt.bin_dir(paths) / "localai")
    assert data["kept"] == str(adopt.kept_dir(paths) / "localai")
    assert data["moves"] == [
        {
            "to": ".agents/models.json",
            "key": "routes.summarise",
            "from_key": "fast",
            "value": "m:4b",
        }
    ]
    assert data["alias"].startswith("#!/bin/sh")


def test_apply_refuses_when_kept_exists(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    script = _script(paths, "handoff")
    p = adopt.plan(paths, "handoff")
    p.kept.parent.mkdir(parents=True)
    p.kept.write_text("older")
    with pytest.raises(ValueError, match="earlier adoption was not undone"):
        adopt.apply(paths, p)
    assert adopt.MARKER not in script.read_text()


def test_undo_without_kept_original(tmp_path: Path) -> None:
    paths = _hub(tmp_path)
    with pytest.raises(ValueError, match="no kept original"):
        adopt.undo(paths, "handoff")


def test_callers_skip_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _hub(tmp_path)
    script = _script(paths, "handoff")
    la = paths.home / "Library/LaunchAgents"
    la.mkdir(parents=True)
    (la / "a.plist").write_text(str(script))
    (la / "b.plist").write_text(str(script))
    real = Path.read_text

    def maybe(self: Path, *a: Any, **k: Any) -> str:
        if self.name == "a.plist":
            raise OSError("gone")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", maybe)
    assert adopt._callers(paths, script) == [str(la / "b.plist")]


# ---- CLI ------------------------------------------------------------------------
def test_cmd_list_table_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    _script(paths, "handoff")
    la = al.agents_dir(paths)
    la.mkdir(parents=True)
    (la / "com.me.j.plist").write_bytes(
        plistlib.dumps(
            {"Label": "com.me.j", "ProgramArguments": ["/x"], "StartInterval": 600}
        )
    )
    assert adopt.cmd_adopt(_parse([]), paths) == 0
    out = capsys.readouterr().out
    assert "Scripts in ~/.agents/bin:" in out
    assert any(line.split()[:2] == ["handoff", "personal"] for line in out.splitlines())
    assert "LaunchAgents (adopt with --launchd LABEL):" in out
    assert "com.me.j" in out

    assert adopt.cmd_adopt(_parse(["--json"]), paths) == 0
    data = json.loads(capsys.readouterr().out)
    states = {r["name"]: r["state"] for r in data["scripts"]}
    assert states["handoff"] == "personal" and states["localai"] == "missing"
    assert data["launchagents"][0]["label"] == "com.me.j"


def test_cmd_delegates_launchd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _hub(tmp_path)
    seen: list[Any] = []
    monkeypatch.setattr(al, "cmd", lambda args, p: seen.append(args.name) or 7)
    assert adopt.cmd_adopt(_parse(["com.me.x", "--launchd"]), paths) == 7
    assert seen == ["com.me.x"]


def test_cmd_unknown_returns_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    assert adopt.cmd_adopt(_parse(["nope"]), paths) == 2
    assert capsys.readouterr().out.startswith("adopt: no workgraph owner for 'nope'")
    assert adopt.cmd_adopt(_parse(["nope", "--undo"]), paths) == 2


def test_cmd_json_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    script = _script(paths, "handoff")
    before = script.read_text()
    assert adopt.cmd_adopt(_parse(["handoff", "--json"]), paths) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "handoff"
    assert script.read_text() == before


def test_cmd_dry_run_yes_and_undo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _hub(tmp_path)
    script = _script(paths, "localai")
    original = script.read_text()
    (paths.agents_dir / "localai.json").write_text(
        json.dumps({"fast": "a:4b", "deep": "b:9b"})
    )
    (paths.agents_dir / "models.json").write_text(
        json.dumps({"routes": {"draft": "mine"}})
    )
    la = paths.home / "Library/LaunchAgents"
    la.mkdir(parents=True)
    (la / "x.plist").write_text(str(script))

    assert adopt.cmd_adopt(_parse(["localai"]), paths) == 0
    out = capsys.readouterr().out
    assert "setting: fast = 'a:4b' -> routes.summarise in ~/.agents/models.json" in out
    assert "setting kept: routes.draft already set" in out
    assert f"still works (same path): {la / 'x.plist'}" in out
    assert "dry run; add --yes" in out
    assert script.read_text() == original

    assert adopt.cmd_adopt(_parse(["localai", "--yes"]), paths) == 0
    assert "adopted localai" in capsys.readouterr().out
    assert adopt.state_of(paths, "localai") == "adopted"
    models = json.loads((paths.agents_dir / "models.json").read_text())
    assert models["routes"] == {"draft": "mine", "summarise": "a:4b"}

    assert adopt.cmd_adopt(_parse(["localai", "--undo"]), paths) == 0
    assert capsys.readouterr().out.strip() == f"restored {script}"
    assert script.read_text() == original
