# SPDX-License-Identifier: Apache-2.0
"""``agents precommit`` in-process: install, run (builtin and gitleaks),
baseline and status, text and JSON (ADR-0074).

Real ``git`` in a temporary repo with the global and system git config cut
off; ``gitleaks`` is never executed (``shutil.which`` and ``subprocess.run``
are faked). Fake secrets are built at runtime so this file does not trip a
scanner.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.precommit import cli as pcli
from workgraph.agents.precommit import config, hook, scan

REAL_RUN = subprocess.run
FAKE_TOKEN = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


@pytest.fixture(autouse=True)
def _isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key, value in (
        ("GIT_AUTHOR_NAME", "t"),
        ("GIT_AUTHOR_EMAIL", "t@example.invalid"),
        ("GIT_COMMITTER_NAME", "t"),
        ("GIT_COMMITTER_EMAIL", "t@example.invalid"),
    ):
        monkeypatch.setenv(key, value)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "README.md").write_text("# demo\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    return root


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / "home" / ".agents").mkdir(parents=True)
    return HubPaths(tmp_path / "home")


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    pcli.add_precommit_parser(parser.add_subparsers(dest="cmd"))
    return pcli.cmd_precommit(parser.parse_args(["precommit", *argv]), paths)


def _stage(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(root, "add", "-f", name)


def _repo_config(root: Path, data: dict[str, Any]) -> None:
    (root / ".workgraph").mkdir(exist_ok=True)
    (root / config.REPO_CONFIG).write_text(json.dumps(data))


# ---- cli ---------------------------------------------------------------------------
def test_not_a_repo(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _cli(paths, "status", str(plain)) == 2
    assert "is not a git repository" in capsys.readouterr().err


def test_install_text_then_json(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "install", str(repo)) == 0
    assert capsys.readouterr().out.startswith("wrote ")
    assert hook.installed(repo)
    assert _cli(paths, "install", str(repo), "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["written"] is False and "already runs" in data["message"]


def test_status_text_shows_hook_baseline_and_problems(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo_config(repo, {"scanner": "trufflehog", "allow_names": ["ok.env"]})
    assert _cli(paths, "status", str(repo)) == 0
    out = capsys.readouterr().out
    assert f"repo: {repo.resolve()}" in out
    assert "hook installed: no (agents precommit install)" in out
    assert "scanner: trufflehog" in out
    assert "(0 entries)" in out
    assert "refused names: " in out and ".env" in out
    assert "allowed names: " in out and "ok.env" in out
    assert "! .workgraph/precommit.json: scanner 'trufflehog'" in out
    hook.install(repo)
    assert _cli(paths, "status", str(repo)) == 0
    assert "hook installed: yes" in capsys.readouterr().out


def test_run_clean_passes(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stage(repo, "app.py", "print(1)\n")
    assert _cli(paths, "run", str(repo)) == 0
    assert capsys.readouterr().err == ""


def test_run_text_blocks_names_secrets_and_problems(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo_config(repo, ["not", "an", "object"])  # type: ignore[arg-type]
    _stage(repo, ".env", "A=1\n")
    _stage(repo, "app/settings.py", f'x = 1\nTOKEN = "{FAKE_TOKEN}"\n')
    assert _cli(paths, "run", str(repo)) == 1
    err = capsys.readouterr().err
    assert "pre-commit: .workgraph/precommit.json: not an object" in err
    assert "refused by name:" in err and ".env  -> env file" in err
    assert "git restore --staged" in err
    assert "new secret(s) in the staged changes" in err
    assert "app/settings.py:2  known token or private key" in err
    assert FAKE_TOKEN not in err  # the value is never shown
    assert "commit blocked. Do not bypass with --no-verify." in err


def test_run_json_with_secret(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _stage(repo, "a.py", f'K = "{FAKE_TOKEN}"\n')
    assert _cli(paths, "run", str(repo), "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False and data["scanner"] == "builtin"
    assert [(s["path"], s["line"]) for s in data["secrets"]] == [("a.py", 1)]
    assert FAKE_TOKEN not in json.dumps(data)


def test_run_unknown_scanner_blocks(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo_config(repo, {"scanner": "trufflehog"})
    _stage(repo, "a.py", "print(1)\n")
    assert _cli(paths, "run", str(repo)) == 1
    err = capsys.readouterr().err
    assert "pre-commit: unknown scanner 'trufflehog'" in err


def test_run_gitleaks_ok_and_failing(
    paths: HubPaths,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _repo_config(repo, {"scanner": "gitleaks"})
    _stage(repo, "a.py", "print(1)\n")
    calls: list[list[str]] = []
    rc = [0]

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":  # repo lookups stay real
            return REAL_RUN(argv, **kw)
        calls.append(argv)
        assert kw["cwd"] == repo.resolve()
        return subprocess.CompletedProcess(argv, rc[0], "leak found", "")

    monkeypatch.setattr(scan.shutil, "which", lambda name: "/fake/gitleaks")
    monkeypatch.setattr(scan.subprocess, "run", fake_run)
    assert _cli(paths, "run", str(repo), "--json") == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    rc[0] = 1
    assert _cli(paths, "run", str(repo)) == 1
    assert "pre-commit: leak found" in capsys.readouterr().err
    assert calls[0][:2] == ["/fake/gitleaks", "git"] and calls[0][-1] == "."


# ---- baseline ---------------------------------------------------------------------
def test_baseline_text_and_json(
    paths: HubPaths, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "fixture.py").write_text(f'KNOWN = "{FAKE_TOKEN}"\n')
    (repo / "blob.bin").write_bytes(b"\0\x01binary " + FAKE_TOKEN.encode())
    (repo / "pkg.lock").write_text(f'K = "{FAKE_TOKEN}"\n')
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "fixtures")
    assert _cli(paths, "baseline", str(repo)) == 0
    out = capsys.readouterr().out
    assert "  fixture.py:1  known token or private key" in out
    assert "wrote 1 reviewed finding(s)" in out and FAKE_TOKEN not in out
    conf = config.load(repo)
    assert len(scan.load_baseline(repo, conf)) == 1
    assert _cli(paths, "baseline", str(repo), "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["baseline"].endswith("secrets-baseline.json")
    assert [f["path"] for f in data["findings"]] == ["fixture.py"]
    # the reviewed line is accepted by run
    _stage(repo, "fixture.py", f'# moved\nKNOWN = "{FAKE_TOKEN}"\n')
    assert _cli(paths, "run", str(repo)) == 0


# ---- scan helpers -----------------------------------------------------------------
def test_load_baseline_tolerates_bad_files(repo: Path) -> None:
    conf = config.load(repo)
    path = repo / conf.baseline
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    assert scan.load_baseline(repo, conf) == set()
    path.write_text("[1, 2]")
    assert scan.load_baseline(repo, conf) == set()
    path.write_text(
        json.dumps({"findings": [{"fingerprint": "abc"}, {"x": 1}, "junk"]})
    )
    assert scan.load_baseline(repo, conf) == {"abc"}


def test_scan_tree_skips_missing_and_huge_files(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "big.py").write_text(f'K = "{FAKE_TOKEN}"\n')
    (repo / "gone.py").write_text(f'K = "{FAKE_TOKEN}"\n')
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "two")
    (repo / "gone.py").unlink()  # tracked but missing on disk
    monkeypatch.setattr(scan, "MAX_FILE_BYTES", 10)
    assert scan.scan_tree(repo) == []


def test_scan_tree_skips_unreadable(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "a.py").write_text(f'K = "{FAKE_TOKEN}"\n')
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "a")

    def boom(self: Path) -> bytes:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", boom)
    assert scan.scan_tree(repo) == []


def test_run_gitleaks_passes_config_and_baseline(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conf = config.load(repo)
    (repo / conf.gitleaks_config).write_text("[allowlist]\n")
    (repo / ".workgraph").mkdir()
    (repo / conf.baseline).write_text("{}")
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return REAL_RUN(argv, **kw)
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(scan.shutil, "which", lambda name: "/fake/gitleaks")
    monkeypatch.setattr(scan.subprocess, "run", fake_run)
    assert scan.run_gitleaks(repo, conf) == (False, "gitleaks failed")
    argv = seen[0]
    assert argv[argv.index("--config") + 1] == conf.gitleaks_config
    assert argv[argv.index("--baseline-path") + 1] == conf.baseline


def test_scan_staged_ignores_deleted_and_skipped_paths(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = "\n".join(
        [
            "+++ /dev/null",
            f'+K = "{FAKE_TOKEN}"',
            "+++ b/yarn.lock",
            "@@ -0,0 +1 @@",
            f'+K = "{FAKE_TOKEN}"',
            "+++ b/src/x.py",
            "@@ -3,0 +4,2 @@",
            "+fine = 1",
            f'+K = "{FAKE_TOKEN}"',
            "@@ nothing",
            f'+K = "{FAKE_TOKEN}"',
        ]
    )
    monkeypatch.setattr(
        scan,
        "git",
        lambda root, *a: subprocess.CompletedProcess(list(a), 0, diff, ""),
    )
    found = scan.scan_staged(repo)
    assert [(f.path, f.line) for f in found] == [("src/x.py", 5), ("src/x.py", 1)]


def test_status_json_and_missing_gitleaks(
    paths: HubPaths,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli(paths, "status", str(repo), "--json") == 0
    info = json.loads(capsys.readouterr().out)
    assert info["hook_installed"] is False and info["baseline_entries"] == 0
    monkeypatch.setattr(scan.shutil, "which", lambda name: None)
    ok, message = scan.run_gitleaks(repo, config.load(repo))
    assert not ok and "brew install gitleaks" in message
