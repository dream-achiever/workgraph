# SPDX-License-Identifier: Apache-2.0
"""Pre-commit secret and data-dump guard (plan v4 D10 extension, ADR-0074).

The end-to-end tests make real ``git commit`` calls in a temporary repo with
the hook installed, pointed at this checkout (``python -m workgraph``).
Fake secrets are built at runtime so this file does not trip a scanner.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from workgraph.agents.precommit import config, hook, scan

GIT_ENV = {
    "PATH": "/usr/bin:/bin",  # no installed workgraph or gitleaks: use this checkout
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _env() -> dict[str, str]:
    """Read at call time: the test's sandboxed feature log (conftest) must
    reach the hook's ``workgraph``; a copy made at import time sent it to
    the developer's real ``~/.agents`` (ADR-0099)."""
    return {**os.environ, **GIT_ENV}


FAKE_TOKEN = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
FAKE_URL = "https://svc:" + "S3cretPa" + "ss99@api.example.invalid/v1"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        env=_env(),
        check=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "README.md").write_text("# demo\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    written, message = hook.install(root)
    assert written, message
    # Point the hook at this checkout instead of an installed workgraph.
    fallback = shlex.join([sys.executable, "-m", "workgraph"])
    hook.hook_path(root).write_text(hook.hook_text(fallback=fallback))
    return root


def _commit(
    root: Path, name: str, text: str, *, force: bool = False
) -> tuple[bool, str]:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(root, "add", *(["-f"] if force else []), name)
    before = _git(root, "rev-parse", "HEAD").stdout
    proc = _git(root, "commit", "-m", f"add {name}")
    moved = _git(root, "rev-parse", "HEAD").stdout != before
    if not moved:
        _git(root, "reset", "-q", "HEAD", "--", name)
        path.unlink()
    return moved, proc.stdout + proc.stderr


def test_config_names() -> None:
    conf = config.load(Path("/nonexistent"))
    assert conf.refusal(".env").startswith("env file")
    assert conf.refusal("sub/dir/.env.local").startswith("env file")
    assert conf.refusal(".env.example") == ""
    assert conf.refusal("deploy/prod.pem") == "private key or certificate"
    assert conf.refusal("id_ed25519.pub") == ""
    assert conf.refusal("raw.har").startswith("raw browser capture")
    assert conf.refusal("flow.redacted.har") == ""
    assert conf.refusal("tests/fixtures/redacted/flow.har") == ""
    assert conf.refusal("query_result_2026.csv").startswith("query export")
    assert conf.refusal("src/app.py") == ""


def test_repo_config_extends_and_reports_problems(tmp_path: Path) -> None:
    (tmp_path / ".workgraph").mkdir()
    (tmp_path / config.REPO_CONFIG).write_text(
        json.dumps(
            {
                "refuse_names": [{"glob": "*.parquet", "why": "data export"}],
                "scanner": "trufflehog",
            }
        )
    )
    conf = config.load(tmp_path)
    assert conf.refusal("x/data.parquet") == "data export"
    assert conf.refusal(".env")  # defaults stay
    assert conf.problems and "trufflehog" in conf.problems[0]
    (tmp_path / config.REPO_CONFIG).write_text("{broken")
    assert config.load(tmp_path).problems


def test_commit_blocked_by_name_and_secret(repo: Path) -> None:
    ok, out = _commit(repo, ".env", "A=1\n", force=True)
    assert not ok and "refused by name" in out and ".env" in out
    ok, out = _commit(repo, "app/settings.py", f'TOKEN = "{FAKE_TOKEN}"\n')
    assert not ok and "known token or private key" in out
    assert FAKE_TOKEN not in out  # the value is never shown
    ok, out = _commit(repo, "client.py", f'URL = "{FAKE_URL}"\n')
    assert not ok and "credentials in a URL" in out
    ok, _ = _commit(repo, ".env.example", "A=\n", force=True)
    assert ok
    ok, _ = _commit(repo, "app/ok.py", 'TOKEN = os.environ["TOKEN"]\n')
    assert ok


def test_deleting_a_refused_file_is_allowed(repo: Path) -> None:
    (repo / "dump.rdb").write_text("x")
    _git(repo, "add", "dump.rdb")
    assert _git(repo, "commit", "--no-verify", "-qm", "old dump").returncode == 0
    _git(repo, "rm", "-q", "dump.rdb")
    assert _git(repo, "commit", "-qm", "remove dump").returncode == 0


def test_baseline_accepts_reviewed_findings_only(repo: Path) -> None:
    (repo / "fixture.py").write_text(f'KNOWN = "{FAKE_TOKEN}"\n')
    _git(repo, "add", "fixture.py")
    assert (
        _git(repo, "commit", "--no-verify", "-qm", "reviewed fixture").returncode == 0
    )
    conf = config.load(repo)
    findings = scan.scan_tree(repo)
    assert [(f.path, f.rule) for f in findings] == [
        ("fixture.py", "known token or private key")
    ]
    path = scan.write_baseline(repo, conf, findings)
    text = path.read_text()
    assert FAKE_TOKEN not in text and "fingerprint" in text
    # Re-staging the reviewed line (moved down) passes ...
    ok, out = _commit(repo, "fixture.py", f'# moved\nKNOWN = "{FAKE_TOKEN}"\n')
    assert ok, out
    # ... the same value in a new file is a new finding.
    ok, out = _commit(repo, "other.py", f'KNOWN = "{FAKE_TOKEN}"\n')
    assert not ok and "other.py:1" in out


def test_missing_gitleaks_blocks(repo: Path) -> None:
    (repo / ".workgraph").mkdir()
    (repo / config.REPO_CONFIG).write_text(json.dumps({"scanner": "gitleaks"}))
    ok, out = _commit(repo, "app.py", "print(1)\n")
    assert not ok and "gitleaks is configured as the scanner but is not on PATH" in out


def test_hook_blocks_when_workgraph_is_missing(repo: Path) -> None:
    hook.hook_path(repo).write_text(hook.hook_text(fallback=""))
    ok, out = _commit(repo, "app.py", "print(1)\n")
    assert not ok and "workgraph is not installed" in out


def test_install_never_overwrites(tmp_path: Path) -> None:
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q")
    existing = hook.hook_path(root)
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("#!/bin/sh\necho mine\n")
    written, message = hook.install(root)
    assert not written and "add this line" in message
    assert existing.read_text() == "#!/bin/sh\necho mine\n"
    existing.unlink()
    (root / ".pre-commit-config.yaml").write_text("repos: []\n")
    written, message = hook.install(root)
    assert not written and "hook manager" in message and not existing.exists()
    (root / ".pre-commit-config.yaml").unlink()
    assert hook.install(root)[0] is True
    assert hook.install(root) == (
        False,
        f"{existing} already runs the pre-commit guard",
    )


def test_cli_status_and_run_json(repo: Path) -> None:
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "workgraph",
            "agents",
            "precommit",
            "status",
            str(repo),
            "--json",
        ],
        capture_output=True,
        text=True,
        env=_env(),
        check=False,
    )
    info = json.loads(run.stdout)
    assert info["hook_installed"] is True and info["scanner"] == "builtin"
    (repo / "k.pem").write_text("x")
    _git(repo, "add", "k.pem")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "workgraph",
            "agents",
            "precommit",
            "run",
            str(repo),
            "--json",
        ],
        capture_output=True,
        text=True,
        env=_env(),
        check=False,
    )
    assert run.returncode == 1
    assert json.loads(run.stdout)["names"] == [
        {"path": "k.pem", "why": "private key or certificate"}
    ]
