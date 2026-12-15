# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents adopt``: personal scripts become workgraph aliases (E9)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import adopt, doctor
from workgraph.agents.context import HubPaths
from workgraph.agents.guard import classify_shell
from workgraph.agents.setup_plan import builtin_plans, load_plan


def _hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    adopt.bin_dir(paths).mkdir(parents=True)
    return paths


def _script(paths: HubPaths, name: str, body: str = 'echo "orig $*"') -> Path:
    p = adopt.bin_dir(paths) / name
    p.write_text(f"#!/bin/sh\n{body}\n")
    p.chmod(0o755)
    return p


def _fake_workgraph(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    wg = bindir / "workgraph"
    wg.write_text('#!/bin/sh\necho "wg $*"\n')
    wg.chmod(0o755)
    return {**os.environ, "PATH": f"{bindir}:/usr/bin:/bin"}


def test_builtin_table_loads_and_scan_states(tmp_path):
    paths = _hub(tmp_path)
    _script(paths, "agent-files-lint")
    rows = {r.name: r.state for r in adopt.scan(paths)}
    assert rows["agent-files-lint"] == "personal"
    assert rows["localai"] == "missing"


def test_full_alias_runs_workgraph_and_falls_back(tmp_path):
    paths = _hub(tmp_path)
    _script(paths, "context-handoff")
    p = adopt.plan(paths, "context-handoff")
    adopt.apply(paths, p)
    script = adopt.bin_dir(paths) / "context-handoff"
    assert script.stat().st_mode & stat.S_IXUSR
    assert adopt.state_of(paths, "context-handoff") == "adopted"
    env = _fake_workgraph(tmp_path)
    out = subprocess.run(
        [str(script), "hook", "prompt"], env=env, capture_output=True, text=True
    )
    assert out.stdout.strip() == "wg agents handoff hook prompt"
    no_wg = {**os.environ, "PATH": "/usr/bin:/bin"}
    out = subprocess.run(
        [str(script), "x y"], env=no_wg, capture_output=True, text=True
    )
    assert out.stdout.strip() == "orig x y"  # original kept and used without workgraph


def test_partial_alias_maps_only_listed_subcommands(tmp_path):
    paths = _hub(tmp_path)
    _script(paths, "localai")
    adopt.apply(paths, adopt.plan(paths, "localai"))
    script = str(adopt.bin_dir(paths) / "localai")
    env = _fake_workgraph(tmp_path)

    def run(*args: str) -> str:
        return subprocess.run(
            [script, *args], env=env, capture_output=True, text=True
        ).stdout.strip()

    assert run("continue-config", "--force") == (
        "wg agents models client-config continue --write --force"
    )
    assert run("health") == "orig health"  # writes its own report: not mapped
    assert run() == "orig"


def test_settings_move_only_unset_keys(tmp_path):
    paths = _hub(tmp_path)
    _script(paths, "localai")
    (paths.agents_dir / "localai.json").write_text(
        json.dumps({"fast": "a:4b", "deep": "b:9b", "repos_root": "~/dev"})
    )
    (paths.agents_dir / "models.json").write_text(
        json.dumps({"routes": {"draft": "mine:7b"}, "battery": "off"})
    )
    p = adopt.plan(paths, "localai")
    assert [(k, v) for _, _, k, v in p.moves] == [("routes.summarise", "a:4b")]
    assert p.kept_settings == ["routes.draft already set in .agents/models.json"]
    adopt.apply(paths, p)
    data = json.loads((paths.agents_dir / "models.json").read_text())
    assert data == {
        "routes": {"draft": "mine:7b", "summarise": "a:4b"},
        "battery": "off",
    }


def test_refuses_twice_and_undo_restores(tmp_path):
    paths = _hub(tmp_path)
    original = _script(paths, "handoff").read_text()
    adopt.apply(paths, adopt.plan(paths, "handoff"))
    with pytest.raises(ValueError, match="adopted"):
        adopt.plan(paths, "handoff")
    adopt.undo(paths, "handoff")
    assert (adopt.bin_dir(paths) / "handoff").read_text() == original
    assert not (adopt.kept_dir(paths) / "handoff").exists()


def test_undo_never_overwrites_a_non_alias(tmp_path):
    paths = _hub(tmp_path)
    _script(paths, "handoff")
    adopt.kept_dir(paths).mkdir(parents=True)
    (adopt.kept_dir(paths) / "handoff").write_text("old")
    with pytest.raises(ValueError, match="not an adopt alias"):
        adopt.undo(paths, "handoff")


def test_unknown_script_and_bad_user_table(tmp_path):
    paths = _hub(tmp_path)
    with pytest.raises(ValueError, match="no workgraph owner"):
        adopt.plan(paths, "nope")
    (paths.agents_dir / "adopt.toml").write_text("[scripts.mine]\nwhy = 'x'\n")
    with pytest.raises(ValueError, match="needs 'command' or 'subcommands'"):
        adopt.load_owners(paths)


def test_user_table_adds_a_script(tmp_path):
    paths = _hub(tmp_path)
    (paths.agents_dir / "adopt.toml").write_text(
        '[scripts.mine]\ncommand = ["agents", "doctor"]\n'
    )
    _script(paths, "mine")
    assert 'exec "$WG" agents doctor "$@"' in adopt.plan(paths, "mine").alias


def test_callers_listed(tmp_path):
    paths = _hub(tmp_path)
    script = _script(paths, "localai")
    la = paths.home / "Library/LaunchAgents"
    la.mkdir(parents=True)
    (la / "x.plist").write_text(f"<string>{script}</string>")
    (la / "y.plist").write_text("<string>other</string>")
    assert adopt.plan(paths, "localai").callers == [str(la / "x.plist")]


def test_doctor_lists_personal_scripts_only(tmp_path):
    paths = _hub(tmp_path)
    _script(paths, "agent-files-lint")
    _script(paths, "handoff")
    adopt.apply(paths, adopt.plan(paths, "handoff"))
    found = doctor.check_personal_scripts(paths)
    assert [(f.level, f.area) for f in found] == [("info", "adopt")]
    assert "agent-files-lint" in found[0].message and "agents lint" in found[0].message


def test_guard_keeps_writes_human_only():
    assert classify_shell("workgraph agents adopt localai", {}).severity == "allow"
    assert classify_shell("workgraph agents adopt", {}).severity == "allow"
    assert classify_shell("workgraph agents adopt localai --yes", {}).severity == "ask"
    assert classify_shell("workgraph agents adopt --undo localai", {}).severity == "ask"


def test_personal_productivity_plan_is_builtin():
    assert "personal-productivity" in builtin_plans()
    plan = load_plan("personal-productivity")
    ids = [s.id for s in plan.steps]
    assert ids[0] == "doctor" and "adopt" in ids and "model-clients" in ids
    human = {s.id for s in plan.steps if s.human}
    assert human == {"schedule", "adopt"}


def _py_script(paths: HubPaths, name: str) -> Path:
    p = adopt.bin_dir(paths) / name
    # like localai: imports a module next to it and uses its own path
    (p.parent / "sibling_mod.py").write_text("NAME = 'sib'\n")
    p.write_text(
        "#!/usr/bin/env python3\nimport sys, os\nimport sibling_mod\n"
        "assert os.path.dirname(os.path.abspath(__file__)) == "
        "os.path.dirname(os.path.abspath(sys.argv[0]))\n"
        "if os.environ.get('SHOW_FILE'): print(os.path.abspath(__file__))\n"
        "else: print('orig', *sys.argv[1:])\n"
    )
    p.chmod(0o755)
    return p


@pytest.mark.parametrize("via_python", [False, True])
def test_python_script_alias_works_when_run_by_python(tmp_path, via_python):
    """2026-12-15: an editor ran `python3 ~/.agents/bin/localai`; the shell alias
    made Python fail with "SyntaxError: unmatched ')'"."""
    import sys

    paths = _hub(tmp_path)
    script = _py_script(paths, "localai")
    p = adopt.plan(paths, "localai")
    assert p.alias.startswith("#!/usr/bin/env python3")
    adopt.apply(paths, p)
    assert adopt.state_of(paths, "localai") == "adopted"
    argv = [sys.executable, str(script)] if via_python else [str(script)]
    env = _fake_workgraph(tmp_path)
    run = lambda *a, e=env: subprocess.run(  # noqa: E731
        [*argv, *a], capture_output=True, text=True, env=e
    ).stdout.strip()
    assert run("continue-config", "-x") == (
        "wg agents models client-config continue --write -x"
    )
    assert run("health") == "orig health"  # not owned: the kept original
    no_wg = {**os.environ, "PATH": "/usr/bin:/bin"}
    assert run("continue-config", e=no_wg) == "orig continue-config"
    # the kept original still sees the original location (not .adopted/)
    assert run("x", e={**env, "SHOW_FILE": "1"}) == str(script.resolve())
    assert adopt.undo(paths, "localai").read_text().startswith("#!/usr/bin/env python3")


def test_full_python_alias_and_shell_alias_unchanged(tmp_path):
    import sys

    paths = _hub(tmp_path)
    script = _py_script(paths, "context-handoff")
    adopt.apply(paths, adopt.plan(paths, "context-handoff"))
    out = subprocess.run(
        [sys.executable, str(script), "hook", "prompt"],
        capture_output=True,
        text=True,
        env=_fake_workgraph(tmp_path),
    ).stdout.strip()
    assert out == "wg agents handoff hook prompt"
    _script(paths, "unhide-project")  # a shell original keeps the shell alias
    assert adopt.plan(paths, "unhide-project").alias.startswith("#!/bin/sh")
