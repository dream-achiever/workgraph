# SPDX-License-Identifier: Apache-2.0
"""scripts/git-hooks/workgraph-self-install.sh with a fake ``uv``: one install
per source (post-commit, pre-push and pull fire for the same commit), a retry
when uv fails half-way, a check that the installed tool starts, and a wait
(not a skip) when another install holds the lock."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/git-hooks/workgraph-self-install.sh"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

FAKE_UV = """#!/bin/sh
if [ "$1 $2" = "tool dir" ]; then echo "${UV_TOOL_DIR:-$FAKE_TOOLS}"; exit 0; fi
echo "$*" >> "$UV_LOG"
FAKE_TOOLS="${UV_TOOL_DIR:-$FAKE_TOOLS}"  # like uv: the env var picks the folder
n="$(cat "$UV_FAILS" 2>/dev/null || echo 0)"
if [ "$n" -gt 0 ]; then
    echo $((n - 1)) > "$UV_FAILS"
    rm -rf "$FAKE_TOOLS/workgraph"  # a half-done install: no interpreter
    echo "error: failed to remove directory" >&2
    exit 2
fi
mkdir -p "$FAKE_TOOLS/workgraph/bin"
printf '#!/bin/sh\\nexit 0\\n' > "$FAKE_TOOLS/workgraph/bin/python"
chmod +x "$FAKE_TOOLS/workgraph/bin/python"
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    (repo / "src/a.py").write_text("a = 1\n")
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "a"], check=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "uv").write_text(FAKE_UV)
    (bin_ / "uv").chmod(0o755)
    (bin_ / "workgraph").write_text("#!/bin/sh\necho workgraph 9.9.9\n")
    (bin_ / "workgraph").chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),  # no watch daemon plist
        "WORKGRAPH_LOG_DIR": str(tmp_path / "logs"),
        "WORKGRAPH_SELF_INSTALL_SYNC": "1",
        "WORKGRAPH_SELF_INSTALL_RETRY_S": "0",
        "FAKE_TOOLS": str(tmp_path / "tools"),
        "UV_LOG": str(tmp_path / "uv.log"),
        "UV_FAILS": str(tmp_path / "uv.fails"),
        "REPO": str(repo),
    }


def _run(env: dict[str, str], reason: str = "post-commit") -> tuple[int, str]:
    p = subprocess.run(
        ["sh", str(SCRIPT), reason],
        cwd=env["REPO"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return p.returncode, p.stdout + p.stderr


def _installs(env: dict[str, str]) -> int:
    log = Path(env["UV_LOG"])
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_same_source_installs_once(env: dict[str, str]) -> None:
    assert _run(env, "post-commit")[0] == 0
    rc, out = _run(env, "pre-push")
    assert rc == 0 and "already installed from this source" in out
    assert _run(env, "pull")[0] == 0
    assert _installs(env) == 1
    assert "--compile-bytecode" in Path(env["UV_LOG"]).read_text()


def test_changed_source_installs_again(env: dict[str, str]) -> None:
    assert _run(env)[0] == 0
    Path(env["REPO"], "src/a.py").write_text("a = 2\n")  # uncommitted change
    assert _run(env, "manual")[0] == 0
    Path(env["REPO"], "src/b.py").write_text("b = 1\n")  # new untracked file
    assert _run(env, "manual")[0] == 0
    assert _installs(env) == 3


def test_broken_tool_is_reinstalled_even_for_the_same_source(
    env: dict[str, str],
) -> None:
    assert _run(env)[0] == 0
    shutil.rmtree(Path(env["FAKE_TOOLS"], "workgraph"))
    assert _run(env, "pull")[0] == 0
    assert _installs(env) == 2


def test_force_reinstalls(env: dict[str, str]) -> None:
    assert _run(env)[0] == 0
    assert _run({**env, "WORKGRAPH_SELF_INSTALL_FORCE": "1"})[0] == 0
    assert _installs(env) == 2


def test_a_failed_install_is_tried_once_more(env: dict[str, str]) -> None:
    Path(env["UV_FAILS"]).write_text("1")
    rc, out = _run(env)
    assert rc == 0, out
    assert "trying once more" in out and "installed: workgraph" in out
    assert Path(env["FAKE_TOOLS"], "workgraph/bin/python").exists()
    assert _installs(env) == 2


def test_two_failures_report_failed_and_leave_no_stamp(env: dict[str, str]) -> None:
    Path(env["UV_FAILS"]).write_text("2")
    rc, out = _run(env)
    assert rc == 1 and "install FAILED" in out
    assert not Path(env["WORKGRAPH_LOG_DIR"], "self-install.done").exists()
    assert _run(env)[0] == 0  # the next hook tries again
    assert _installs(env) == 3


def test_waits_for_a_running_install_instead_of_skipping(env: dict[str, str]) -> None:
    lock = Path(env["WORKGRAPH_LOG_DIR"], "self-install.lock")
    lock.mkdir(parents=True)
    p = subprocess.Popen(
        ["sh", str(SCRIPT), "post-commit"],
        cwd=env["REPO"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    subprocess.run(["sleep", "2"], check=True)
    lock.rmdir()
    out, _ = p.communicate(timeout=60)
    assert p.returncode == 0 and "installed: workgraph" in out
    assert _installs(env) == 1


def test_gives_up_after_the_wait(env: dict[str, str]) -> None:
    Path(env["WORKGRAPH_LOG_DIR"], "self-install.lock").mkdir(parents=True)
    rc, out = _run({**env, "WORKGRAPH_SELF_INSTALL_WAIT_S": "1"})
    assert rc == 0 and "another self-install is running; skipped" in out
    assert _installs(env) == 0
