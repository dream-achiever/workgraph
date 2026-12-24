# SPDX-License-Identifier: Apache-2.0
"""ADR-0108: the self-install builds each version in its own folder and swaps
the fixed ``uv tool`` folder onto it with atomic renames, so a job that is
running while a commit reinstalls workgraph keeps importing the version it
started with.

The fake ``uv`` here builds a real virtual environment (``python -m venv``),
removes its target first the way ``uv tool install --force`` does, and honours
``UV_TOOL_DIR`` / ``UV_TOOL_BIN_DIR`` like the real one (checked against uv
0.14 on 2026-12-23)."""

from __future__ import annotations

import inspect
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import workgraph

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/git-hooks/workgraph-self-install.sh"

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="needs git"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script"),
]

FAKE_UV = r"""#!/bin/sh
case "$1 $2 ${3:-}" in
    "tool dir --bin") echo "$FAKE_BIN"; exit 0 ;;
    "tool dir "*) echo "${UV_TOOL_DIR:-$FAKE_TOOLS}"; exit 0 ;;
esac
for src; do :; done
T="${UV_TOOL_DIR:-$FAKE_TOOLS}/workgraph"
B="${UV_TOOL_BIN_DIR:-$FAKE_BIN}"
echo "start $$" >> "$UV_LOG"
rm -rf "$T"
sleep "${UV_SLEEP:-0}"
"$REAL_PY" -m venv --without-pip "$T" || exit 2
SP="$("$T/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cp -R "$src/src/workgraph" "$SP/"
printf '#!%s\nimport workgraph\nworkgraph.main()\n' "$T/bin/python" > "$T/bin/workgraph"
chmod +x "$T/bin/workgraph"
E='entrypoints = [{ name = "workgraph", install-path = "%s/workgraph" }]'
printf "[tool]\n$E\n" "$B" > "$T/uv-receipt.toml"
mkdir -p "$B"
ln -sf "$T/bin/workgraph" "$B/workgraph"
echo "end $$" >> "$UV_LOG"
"""

# The pin from workgraph/__init__.py, when this checkout has one: the fake
# package runs the same code at import that workgraph runs.
_PIN = getattr(workgraph, "_pin_install_paths", None)
PIN_SRC = (
    inspect.getsource(_PIN) + "\n_pin_install_paths(sys.path, __path__, sys.prefix)\n"
    if _PIN
    else ""
)

INIT = """import os
import sys
import time
from pathlib import Path

VERSION = {version}
{pin}

def main():
    Path(os.environ["STEP_READY"]).touch()
    go = Path(os.environ["STEP_GO"])
    while not go.exists():
        time.sleep(0.05)
    from workgraph import late
    print("init", VERSION, "late", late.VALUE)
"""


def _write_source(repo: Path, version: int) -> None:
    # named workgraph: the script's own check imports it
    pkg = repo / "src/workgraph"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(INIT.format(version=version, pin=PIN_SRC))
    (pkg / "late.py").write_text(f"VALUE = {version}\n")
    (pkg / "__main__.py").write_text("import workgraph\nworkgraph.main()\n")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n")
    _write_source(repo, 1)
    git = ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "a"], check=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "uv").write_text(FAKE_UV)
    (bin_ / "uv").chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return {
        **base,
        "PATH": f"{bin_}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),  # no watch daemon plist
        "WORKGRAPH_LOG_DIR": str(tmp_path / "logs"),
        "WORKGRAPH_SELF_INSTALL_SYNC": "1",
        "WORKGRAPH_SELF_INSTALL_RETRY_S": "0",
        "REAL_PY": getattr(sys, "_base_executable", sys.executable),
        "FAKE_TOOLS": str(tmp_path / "tools"),
        "FAKE_BIN": str(tmp_path / "localbin"),
        "UV_LOG": str(tmp_path / "uv.log"),
        "REPO": str(repo),
        "STEP_READY": str(tmp_path / "step.ready"),
        "STEP_GO": str(tmp_path / "step.go"),
    }


def _install(env: dict[str, str], reason: str = "post-commit", **extra: str):
    return subprocess.Popen(
        ["sh", str(SCRIPT), reason],
        cwd=env["REPO"],
        env={**env, **extra},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _run(env: dict[str, str], reason: str = "post-commit", **extra: str):
    p = _install(env, reason, **extra)
    out, _ = p.communicate(timeout=120)
    return p.returncode, out


def _wait(pred, timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end, "timed out waiting"
        time.sleep(0.05)


def _starts(env: dict[str, str]) -> int:
    log = Path(env["UV_LOG"])
    return log.read_text().count("start") if log.exists() else 0


def _tool(env: dict[str, str]) -> Path:
    return Path(env["FAKE_TOOLS"], "workgraph")


def _live(env: dict[str, str]) -> str:
    """The version folder the fixed tool folder points at now."""
    return os.path.realpath(_tool(env) / "lib")


def _step(env: dict[str, str], argv: list[str]):
    return subprocess.Popen(
        argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )


def _new_source(env: dict[str, str]) -> None:
    _write_source(Path(env["REPO"]), 2)  # an uncommitted change: a new source


def test_step_importing_while_an_install_runs_keeps_its_version(
    env: dict[str, str],
) -> None:
    # A schedule job runs `<uv tools>/workgraph/bin/workgraph ...` (launchd
    # plists, PATH) and imports a module late, after an install has begun.
    assert _run(env)[0] == 0
    step = _step(env, [str(_tool(env) / "bin/workgraph")])
    _wait(lambda: Path(env["STEP_READY"]).exists())
    _new_source(env)
    install = _install(env, UV_SLEEP="2")
    _wait(lambda: _starts(env) == 2)  # uv has removed its target and is building
    time.sleep(0.3)
    Path(env["STEP_GO"]).touch()
    out, _ = step.communicate(timeout=60)
    assert step.returncode == 0, out
    assert "ModuleNotFoundError" not in out and "init 1 late 1" in out
    log, _ = install.communicate(timeout=120)
    assert install.returncode == 0, log
    # the next process starts on the new version
    Path(env["STEP_GO"]).unlink()
    after = _step(env, [str(_tool(env) / "bin/workgraph")])
    _wait(lambda: Path(env["STEP_READY"]).exists())
    Path(env["STEP_GO"]).touch()
    assert "init 2 late 2" in after.communicate(timeout=60)[0]


def test_python_m_step_keeps_its_version_after_the_swap(env: dict[str, str]) -> None:
    # Hooks and two plists run `<uv tools>/workgraph/bin/python -m ...`: the
    # interpreter sees the fixed folder, so the package pins its import paths
    # to the version folder when it starts.
    assert _run(env)[0] == 0
    step = _step(env, [str(_tool(env) / "bin/python"), "-m", "workgraph"])
    _wait(lambda: Path(env["STEP_READY"]).exists())
    _new_source(env)
    assert _run(env)[0] == 0  # the swap is done before the late import
    Path(env["STEP_GO"]).touch()
    out, _ = step.communicate(timeout=60)
    assert step.returncode == 0, out
    assert "init 1 late 1" in out, out


def test_concurrent_second_install_waits_and_both_finish(env: dict[str, str]) -> None:
    assert _run(env)[0] == 0
    first = _install(env, WORKGRAPH_SELF_INSTALL_FORCE="1", UV_SLEEP="1")
    second = _install(env, WORKGRAPH_SELF_INSTALL_FORCE="1", UV_SLEEP="1")
    outs = [p.communicate(timeout=120)[0] for p in (first, second)]
    assert first.returncode == 0 and second.returncode == 0, outs
    lines = Path(env["UV_LOG"]).read_text().split()[::2]
    assert lines == ["start", "end"] * 3  # one install at a time, never overlapping
    # the fixed folder is whole and points at the newest version folder
    assert (_tool(env) / "bin/python").exists()
    assert not list(_tool(env).glob(".*.new"))
    versions = sorted(Path(_live(env)).parents[1].parent.iterdir())
    assert Path(_live(env)).parents[1] == versions[-1]
    ok = subprocess.run(
        [str(_tool(env) / "bin/python"), "-c", "import workgraph"], env=env, check=False
    )
    assert ok.returncode == 0


def test_install_timeout_keeps_the_live_version_and_stays_owed(
    env: dict[str, str],
) -> None:
    assert _run(env)[0] == 0
    live = _live(env)
    stamp = Path(env["WORKGRAPH_LOG_DIR"], "self-install.done")
    _new_source(env)
    rc, out = _run(
        env,
        UV_SLEEP="30",
        WORKGRAPH_SELF_INSTALL_TIMEOUT_S="1",
    )
    assert rc == 1 and "timed out" in out, out
    assert _live(env) == live  # nothing was swapped
    assert not stamp.exists()  # the install is still owed
    assert len(list(Path(live).parents[1].parent.iterdir())) == 1  # no half folder
    rc, out = _run(env, "pull")  # the next hook installs it
    assert rc == 0 and "installed" in out, out
    assert _live(env) != live and stamp.exists()


def test_rollback_points_back_at_the_previous_version(env: dict[str, str]) -> None:
    assert _run(env)[0] == 0
    first = _live(env)
    _new_source(env)
    assert _run(env)[0] == 0
    assert _live(env) != first
    rc, out = _run(env, "rollback")
    assert rc == 0 and "rolled back" in out, out
    assert _live(env) == first
    assert not Path(env["WORKGRAPH_LOG_DIR"], "self-install.done").exists()


def test_old_versions_are_removed_unless_in_use(env: dict[str, str]) -> None:
    keep = {"WORKGRAPH_SELF_INSTALL_KEEP": "1", "WORKGRAPH_SELF_INSTALL_MIN_AGE_M": "0"}
    assert _run(env, **keep)[0] == 0
    v1 = Path(_live(env)).parents[1]
    holder = subprocess.Popen(  # a process with a file open in version 1
        [
            sys.executable,
            "-c",
            "import sys,time; f=open(sys.argv[1]); time.sleep(60)",
            str(next(v1.rglob("late.py"))),
        ]
    )
    try:
        time.sleep(0.5)
        assert _run(env, WORKGRAPH_SELF_INSTALL_FORCE="1", **keep)[0] == 0
        v2 = Path(_live(env)).parents[1]
        assert v1.exists()  # in use: kept
        holder.kill()
        holder.wait()
        assert _run(env, WORKGRAPH_SELF_INSTALL_FORCE="1", **keep)[0] == 0
        assert not v1.exists() and not v2.exists()
        assert Path(_live(env)).exists()
    finally:
        holder.kill()


def test_a_plain_uv_install_is_moved_into_a_version_folder(
    env: dict[str, str],
) -> None:
    # Today's layout (and what `workgraph update` leaves): a real folder.
    subprocess.run(
        ["uv", "tool", "install", "--force", env["REPO"]], env=env, check=True
    )
    assert not (_tool(env) / "lib").is_symlink()
    rc, out = _run(env)
    assert rc == 0, out
    assert (_tool(env) / "lib").is_symlink() and (_tool(env) / "bin").is_symlink()
    versions = sorted(os.listdir(Path(env["FAKE_TOOLS"]).parent / "workgraph-versions"))
    assert versions[0].startswith("00000000-000000-00-legacy-")  # sorts oldest
    assert (_tool(env) / "uv-receipt.toml").is_file()
    assert (_tool(env) / "pyvenv.cfg").is_file()
    receipt = (_tool(env) / "uv-receipt.toml").read_text()
    assert f"{env['FAKE_BIN']}/workgraph" in receipt  # uninstall removes the real link
    link = Path(env["FAKE_BIN"], "workgraph")
    assert os.readlink(link) == str(_tool(env) / "bin/workgraph")


def test_stable_tool_path_maps_a_version_folder_back(tmp_path: Path) -> None:
    stable = tmp_path / "tools/workgraph"
    version = tmp_path / "workgraph-versions/20261223-abc/workgraph"
    (version / "bin").mkdir(parents=True)
    (version.parent / "stable-path").write_text(f"{stable}\n")
    exe = str(version / "bin/workgraph")
    assert workgraph.stable_tool_path(exe) == str(stable / "bin/workgraph")
    other = str(tmp_path / "elsewhere/bin/workgraph")
    assert workgraph.stable_tool_path(other) == other


def test_pin_install_paths_resolves_only_the_prefix(tmp_path: Path) -> None:
    real = tmp_path / "v1/lib"
    real.mkdir(parents=True)
    prefix = tmp_path / "tool"
    prefix.mkdir()
    (prefix / "lib").symlink_to(real)
    outside = tmp_path / "outside"
    paths = [str(prefix / "lib"), str(outside), ""]
    pkg = [str(prefix / "lib/pkg")]
    workgraph._pin_install_paths(paths, pkg, str(prefix))
    assert paths == [os.path.realpath(real), str(outside), ""]
    assert pkg == [os.path.join(os.path.realpath(real), "pkg")]


def test_daemon_stores_the_fixed_path_not_the_version_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # R28 shape: `which workgraph` -> ~/.local/bin link -> fixed folder -> version
    from workgraph import daemon

    version = tmp_path / "workgraph-versions/20261223-000000-01-abc"
    (version / "workgraph/bin").mkdir(parents=True)
    (version / "workgraph/bin/workgraph").write_text("#!/bin/sh\n")
    stable = tmp_path / "tools/workgraph"
    stable.mkdir(parents=True)
    (version / "stable-path").write_text(f"{stable}\n")
    (stable / "bin").symlink_to(version / "workgraph/bin")
    link = tmp_path / "localbin/workgraph"
    link.parent.mkdir()
    link.symlink_to(stable / "bin/workgraph")
    monkeypatch.setattr(daemon.shutil, "which", lambda name: str(link))
    exe = daemon.resolve_workgraph_executable()
    assert exe == [os.path.join(os.path.realpath(stable), "bin/workgraph")]


def test_mid_run_matches_a_traceback_from_a_version_folder() -> None:
    from workgraph.agents.schedule import remedies

    tail = (
        'File "/u/.local/share/uv/workgraph-versions/20261223-01-abc/workgraph/'
        'lib/python3.15/site-packages/workgraph/agents/sync.py", line 9\n'
        "ImportError: cannot import name 'x' from 'y'\n"
    )
    assert remedies.updated_mid_run(tail)


# ---- `workgraph update` (ADR-0108 addendum) ---------------------------------
def _update_argv(source: Path) -> list[str]:
    """The command `workgraph update` runs for ``source`` (on code without
    the addendum: the plain in-place `uv tool install --force`)."""
    from workgraph import daemon_update

    plain = ["uv", "tool", "install", "--force", str(source)]
    to_argv = getattr(daemon_update, "versioned_install_argv", lambda a: a)
    return list(to_argv(plain))


def _update(env: dict[str, str], source: Path, cwd: Path, **extra: str):
    return subprocess.Popen(  # launchd starts it outside any checkout
        _update_argv(source),
        cwd=cwd,
        env={**env, **extra},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_update_keeps_a_running_step_on_its_version(
    env: dict[str, str], tmp_path: Path
) -> None:
    # The daily `workgraph update` (com.workgraph.update, RunAtLoad) ran a
    # plain `uv tool install --force <git source>`: it rewrote the tool folder
    # in place, so the next update broke whatever job was running then.
    elsewhere = tmp_path / "launchd-cwd"
    elsewhere.mkdir()
    remote = tmp_path / "remote"
    _write_source(remote, 2)
    first = _update(env, remote, elsewhere)
    out, _ = first.communicate(timeout=120)
    assert first.returncode == 0, out
    step = _step(env, [str(_tool(env) / "bin/workgraph")])
    _wait(lambda: Path(env["STEP_READY"]).exists())
    _write_source(remote, 3)
    second = _update(env, remote, elsewhere, UV_SLEEP="2")
    _wait(lambda: _starts(env) == 2)  # uv has removed its target and is building
    time.sleep(0.3)
    Path(env["STEP_GO"]).touch()
    out, _ = step.communicate(timeout=60)
    assert step.returncode == 0, out
    assert "init 2 late 2" in out, out
    log, _ = second.communicate(timeout=120)
    assert second.returncode == 0, log
    assert (_tool(env) / "lib").is_symlink()  # still the version layout


def test_update_leaves_the_hook_stamp_and_the_daemon_alone(
    env: dict[str, str], tmp_path: Path
) -> None:
    assert _run(env)[0] == 0
    stamp = Path(env["WORKGRAPH_LOG_DIR"], "self-install.done")
    before = stamp.read_text()
    remote = tmp_path / "remote"
    _write_source(remote, 2)
    p = _update(env, remote, tmp_path)
    out, _ = p.communicate(timeout=120)
    assert p.returncode == 0, out
    assert f"installing workgraph from {remote}" in out
    assert stamp.read_text() == before  # the hook's source is still owed/known
    assert "watch daemon" not in out  # check_and_apply_self_update restarts it
    py = str(_tool(env) / "bin/python")
    read = "from workgraph import late; print(late.VALUE)"
    v = subprocess.run(
        [py, "-c", read], env=env, capture_output=True, text=True, check=True
    )
    assert v.stdout.strip() == "2"


def test_update_and_a_hook_install_at_once_both_finish(
    env: dict[str, str], tmp_path: Path
) -> None:
    assert _run(env)[0] == 0
    remote = tmp_path / "remote"
    _write_source(remote, 2)
    hook = _install(env, WORKGRAPH_SELF_INSTALL_FORCE="1", UV_SLEEP="1")
    upd = _update(env, remote, tmp_path, UV_SLEEP="1")
    outs = [p.communicate(timeout=120)[0] for p in (hook, upd)]
    assert hook.returncode == 0 and upd.returncode == 0, outs
    lines = Path(env["UV_LOG"]).read_text().split()[::2]
    assert lines == ["start", "end"] * 3  # one at a time, never overlapping
    assert (_tool(env) / "bin/python").exists()
    assert not list(_tool(env).glob(".*.new"))


def test_versioned_install_argv_wraps_only_a_plain_uv_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph import daemon_update

    src = "git+ssh://git@example/o/r.git"
    argv = daemon_update.versioned_install_argv(
        ["uv", "tool", "install", "--force", src]
    )
    assert argv[0] == "env" and argv[-3:-1] == ["sh", str(SCRIPT.resolve())]
    assert f"WORKGRAPH_SELF_INSTALL_SOURCE={src}" in argv
    assert "WORKGRAPH_SELF_INSTALL_SYNC=1" in argv
    # the script must finish inside the caller's subprocess limit
    wait = int(
        next(a for a in argv if a.startswith("WORKGRAPH_SELF_INSTALL_WAIT_S=")).split(
            "="
        )[1]
    )
    limit = int(
        next(
            a for a in argv if a.startswith("WORKGRAPH_SELF_INSTALL_TIMEOUT_S=")
        ).split("=")[1]
    )
    assert wait + limit < daemon_update._SELF_UPDATE_INSTALL_TIMEOUT
    for other in (
        ["fake-uv"],
        ["uv", "tool", "install", src],
        ["uv", "tool", "upgrade", "x", "y"],
    ):
        assert daemon_update.versioned_install_argv(list(other)) == other
    monkeypatch.setattr(daemon_update, "self_install_script", lambda: None)
    plain = ["uv", "tool", "install", "--force", src]
    assert daemon_update.versioned_install_argv(list(plain)) == plain


def test_the_wheel_ships_the_script() -> None:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    shipped = wheel["force-include"]["scripts/git-hooks/workgraph-self-install.sh"]
    assert shipped == "workgraph/_self_install.sh"
