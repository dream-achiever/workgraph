# SPDX-License-Identifier: Apache-2.0
"""Index trust: repos health, coverage gaps, ignore suggestions (ADR-0051)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers_discovery import make_git_repo
from workgraph import index_health
from workgraph.__main__ import main
from workgraph.agents import HubPaths
from workgraph.agents import doctor as hub_doctor
from workgraph.db import Database, Migrator
from workgraph.discovery.store import RepoStore
from workgraph.doctor import run_doctor
from workgraph.index_health import (
    EXTRACTORS,
    GRAPH_HTML_NODE_LIMIT,
    coverage_gaps,
    repo_health,
    suggest_ignores,
    write_ignores,
)
from workgraph.platform import PosixPlatform


def _git_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for rel, text in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    return path


def test_repo_health_states_and_notes(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    (repo / ".codegraph").mkdir(parents=True)
    out = repo / "graphify-out"
    out.mkdir()
    nodes = [{"id": i} for i in range(GRAPH_HTML_NODE_LIMIT + 1)]
    (out / "graph.json").write_text(json.dumps({"nodes": nodes}))

    health = repo_health(repo, last_failure="timeout (3x)", probe=False)
    assert health.codegraph == "broken"
    assert health.graph_nodes == GRAPH_HTML_NODE_LIMIT + 1
    assert "codegraph index broken" in health.problems
    assert "last failure: timeout (3x)" in health.problems
    assert health.notes and "aggregated view" in health.notes[0]

    (repo / ".codegraph" / "codegraph.db").write_bytes(b"")
    healthy = repo_health(repo, probe=False)
    assert healthy.codegraph == "ok" and healthy.problems == []


def test_coverage_gap_names_the_pinned_install_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(index_health, "tool_version", lambda _t: "0.9.103")
    gaps = coverage_gaps(["db/a.sql", "db/b.SQL", "src/x.py"], list(EXTRACTORS))
    assert gaps == [
        "2 SQL file(s) add nothing to the graphify graph: its parser is not "
        'installed -> uv tool install --force "graphifyy[sql]==0.9.103"'
    ]
    assert coverage_gaps(["src/x.py"], list(EXTRACTORS)) == []


def test_missing_extractors_reads_the_tools_own_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "graphify"
    script.write_text(f"#!{sys.executable}\nprint('hi')\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert index_health.tool_python("graphify") == Path(sys.executable)
    # This test interpreter has no tree_sitter_sql: the extractor is missing.
    assert [e.module for e in index_health.missing_extractors()] == ["tree_sitter_sql"]
    assert index_health.module_available(Path(sys.executable), "json") is True


def test_suggest_and_append_graphifyignore(tmp_path: Path) -> None:
    repo = _git_repo(
        tmp_path / "r",
        {
            "data/a.csv": "x",
            "data/b.csv": "y",
            "img/logo.png": "p",
            "src/app.py": "print(1)",
            ".graphifyignore": "# mine\n*.png\n",
        },
    )
    assert suggest_ignores(repo) == [("*.csv", 2)]
    write_ignores(repo, ["*.csv"])
    text = (repo / ".graphifyignore").read_text()
    assert text.startswith("# mine\n*.png\n") and text.rstrip().endswith("*.csv")
    assert sorted(p.name for p in repo.iterdir() if p.name.startswith(".graphify")) == [
        ".graphifyignore"
    ]  # append-only: no backup file left in the repo
    assert suggest_ignores(repo) == []


def test_cli_repos_health_and_graphify_ignore(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _git_repo(tmp_path / "r", {"a.csv": "1", "b.py": "x"})
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{tmp_path / "data"}"\n')
    assert (
        main(["repos", "health", str(repo), "--fast", "--json", "--config", str(cfg)])
        == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["codegraph"] == "missing"
    assert "codegraph index missing" in rows[0]["problems"]

    assert main(["graphify-ignore", "suggest", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "*.csv" in out and "--write" in out
    assert not (repo / ".graphifyignore").exists()


def test_workgraph_doctor_lists_repos_without_an_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("WORKGRAPH_CONFIG", "WORKGRAPH_DATA_DIR", "WORKGRAPH_GROUP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    data_dir = plat.default_paths().data_dir
    db = Database(data_dir / "workgraph.sqlite3")
    Migrator(db).migrate()
    store = RepoStore(db)
    broken = make_git_repo(tmp_path / "broken")
    (broken.path / ".codegraph").mkdir()
    store.upsert_discovered(broken)
    ok = make_git_repo(tmp_path / "ok")
    (ok.path / ".codegraph").mkdir()
    (ok.path / ".codegraph" / "codegraph.db").write_bytes(b"")
    store.upsert_discovered(ok)
    db.close()

    report = run_doctor(platform=plat, probe_daemon=False, hub_registry=tmp_path / "x")
    assert report.repos_without_index == (f"{broken.path} (broken)",)


# ---- agents doctor -----------------------------------------------------------------
@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path / "home")
    paths.skills_dir.mkdir(parents=True)
    return paths


def test_skill_copy_older_than_its_tool(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = hub.skills_dir / "graphify"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: graphify\ndescription: x\n---\n")
    (skill / ".graphify_version").write_text("0.9.54\n")
    (skill / "SKILL.md.bak").write_text("old")
    monkeypatch.setattr(index_health, "tool_version", lambda _t: "0.9.103")
    messages = [f.message for f in hub_doctor.check_skill_hygiene(hub)]
    assert (
        "graphify: skill is from graphify 0.9.54, installed graphify is 0.9.103"
        in messages
    )
    assert any("graphify/SKILL.md.bak: stray file" in m for m in messages)

    (skill / ".graphify_version").write_text("0.9.103\n")
    (skill / "SKILL.md.bak").unlink()
    assert hub_doctor.check_skill_hygiene(hub) == []


def test_instruction_paths_must_exist(hub: HubPaths) -> None:
    hub.agents_dir.mkdir(parents=True, exist_ok=True)
    real = hub.home / "tools" / "run.sh"
    real.parent.mkdir(parents=True)
    real.write_text("")
    hub.instructions.write_text(
        "Use `~/tools/run.sh` and `~/.venv/bin/graphify`.\n"
        "Placeholders are fine: `~/<repo>/x` and `~/skills/*/SKILL.md`.\n"
        "<!-- CAPABILITY-MAP:START (managed) -->\nNever edit `~/.agents/guard.json`.\n"
        "<!-- CAPABILITY-MAP:END -->\n"
    )
    [finding] = hub_doctor.check_instruction_paths(hub)
    assert "~/.venv/bin/graphify" in finding.message
    assert "run.sh" not in finding.message and "guard.json" not in finding.message
