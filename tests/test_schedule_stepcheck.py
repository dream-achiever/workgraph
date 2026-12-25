# SPDX-License-Identifier: Apache-2.0
"""schedule.stepcheck: a job step's interpreter and its script's imports.

resolution-learning failed 17 runs on ``No module named 'jsonschema'``
(2026-12-21/22): its ``uv run --no-project --with pyyaml`` step loaded, by
path, a script whose helper imported jsonschema. These tests build that shape
in a temporary repo."""

from __future__ import annotations

import json
import shlex
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.schedule import stepcheck
from workgraph.agents.schedule.model import Job, Step, load_jobs

PY = sys.executable
MISSING = "wg_no_such_module_4d1e"  # no interpreter has it


def _repo(tmp_path: Path, needs: str = MISSING) -> Path:
    """learn.py -> (loads by path) sync-tool.py -> topology_validation -> ``needs``."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "learn").mkdir()
    (repo / "scripts").mkdir()
    (repo / "learn" / "learn.py").write_text(
        "import importlib.util, sys, json\n"
        "from pathlib import Path\n"
        "SYNC = Path(__file__).parents[1] / 'scripts' / 'sync-tool.py'\n"
        "def main():\n"
        "    spec = importlib.util.spec_from_file_location('s', SYNC)\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )
    (repo / "scripts" / "sync-tool.py").write_text(
        "import sys\nsys.path.insert(0, '.')\nfrom topology_validation import Guard\n"
    )
    (repo / "scripts" / "topology_validation.py").write_text(
        f"from {needs} import Validator\nclass Guard: pass\n"
    )
    return repo / "learn" / "learn.py"


def _fake_python(home: Path, site: Path | None = None) -> Path:
    """``python3`` first on the scheduler's PATH (``~/.local/bin``)."""
    bindir = home / ".local" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    exe = bindir / "python3"
    env = f"PYTHONPATH={shlex.quote(str(site))} " if site else ""
    exe.write_text(f'#!/bin/sh\n{env}exec {shlex.quote(PY)} "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


# ---------------------------------------------------------------- detection
def test_missing_module_detected_through_a_script_loaded_by_path(
    tmp_path: Path,
) -> None:
    script = _repo(tmp_path)
    home = tmp_path / "home"
    _fake_python(home)
    job = Job("resolution-learning", [Step(["python3", str(script), "daily"])])
    [p] = stepcheck.check_job(job, home)
    assert p.missing == [MISSING] and p.step == 1
    assert f"No module named '{MISSING}'" in p.text
    assert sys.version.split()[0] in p.text  # names the interpreter it asked


def test_present_modules_and_optional_or_lazy_imports_are_not_reported(
    tmp_path: Path,
) -> None:
    script = _repo(tmp_path, needs="json")  # stdlib: present
    helper = script.parent / "helper.py"
    helper.write_text(
        "try:\n    import wg_optional_x\n"
        "except ImportError:\n    wg_optional_x = None\n"
        "def later():\n    import wg_lazy_y  # runs only when called\n"
    )
    script.write_text(script.read_text() + "import helper\n")
    home = tmp_path / "home"
    _fake_python(home)
    job = Job("j", [Step(["python3", str(script)])])
    assert stepcheck.check_job(job, home) == []


def test_an_import_inside_the_scripts_own_function_counts(tmp_path: Path) -> None:
    script = tmp_path / "s.py"
    script.write_text(f"def main():\n    import {MISSING}\n")
    home = tmp_path / "home"
    _fake_python(home)
    [p] = stepcheck.check_job(Job("j", [Step(["python3", str(script)])]), home)
    assert p.missing == [MISSING]


def test_interpreter_differences_the_schedulers_python_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The terminal has the package (PYTHONPATH / VIRTUAL_ENV); the scheduler's
    ``python3`` does not: the step is reported. Give that python3 the package
    and it passes."""
    site = tmp_path / "site"
    (site / "wgpkg_only_here").mkdir(parents=True)
    (site / "wgpkg_only_here" / "__init__.py").write_text("")
    script = tmp_path / "s.py"
    script.write_text("import wgpkg_only_here\n")
    home = tmp_path / "home"
    monkeypatch.setenv("PYTHONPATH", str(site))  # the developer's terminal
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "venv"))
    job = Job("j", [Step(["python3", str(script)])])
    _fake_python(home)  # the scheduler's python3, without the package
    [p] = stepcheck.check_job(job, home)
    assert p.missing == ["wgpkg_only_here"]
    assert p.interpreter == str(home / ".local" / "bin" / "python3")
    _fake_python(home, site)  # now the scheduler's python3 has it
    assert stepcheck.check_job(job, home) == []


def test_a_shebang_script_uses_its_shebang_interpreter(tmp_path: Path) -> None:
    home = tmp_path / "home"
    py = _fake_python(home)
    tool = tmp_path / "tool"
    tool.write_text(f"#!{py}\nimport {MISSING}\n")
    tool.chmod(0o755)
    [p] = stepcheck.check_job(Job("j", [Step([str(tool), "brief"])]), home)
    assert p.interpreter == str(py) and p.missing == [MISSING]
    assert p.fixed[-3:] == ["python", str(tool), "brief"]  # its args kept


def test_missing_command_and_script_are_reported(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _fake_python(home)
    job = Job(
        "j",
        [
            Step(["wg-no-such-command-zz", "x"]),
            Step(["python3", str(tmp_path / "gone.py")]),
            Step(["workgraph", "agents", "brief"]),  # own install: not probed
        ],
    )
    a, b = stepcheck.check_job(job, home)
    assert "command not found" in a.text and "script not found" in b.text


# ---------------------------------------------------------------- uv steps
def _uv(home: Path) -> Path:
    bindir = home / ".local" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    uv = bindir / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)
    return uv


def test_uv_step_probes_with_its_own_with_list_and_gets_the_exact_fix(
    tmp_path: Path,
) -> None:
    script = _repo(tmp_path, needs="jsonschema")
    home = tmp_path / "home"
    uv = _uv(home)
    argv = [
        str(uv),
        "run",
        "--no-project",
        "--with",
        "pyyaml",
        "python",
        str(script),
        "daily",
        "--git-fetch",
    ]
    seen: list[list[str]] = []

    def run(cmd: list[str], env: dict[str, str], cwd: str) -> tuple[int, str]:
        seen.append(cmd)
        assert "VIRTUAL_ENV" not in env and env["PATH"].startswith(str(home))
        missing = [n for n in cmd[cmd.index("-c") + 2 :] if n == "jsonschema"]
        out = {
            "python": "3.10.20",
            "executable": "/x/python",
            "missing": missing,
            "site": [],
        }
        return 0, "Installed 1 package\nWGPROBE " + json.dumps(out)

    [p] = stepcheck.check_job(Job("rl", [Step(argv)]), home, run)
    # the probe runs in the step's own `uv run ... python`
    assert seen[0][:6] == argv[:6] and seen[0][6] == "-c"
    assert p.missing == ["jsonschema"] and p.packages == ["jsonschema"]
    assert p.fixed == [
        str(uv),
        "run",
        "--no-project",
        "--with",
        "pyyaml",
        "--with",
        "jsonschema",
        "python",
        str(script),
        "daily",
        "--git-fetch",
    ]


def test_yaml_is_named_with_its_package(tmp_path: Path) -> None:
    script = tmp_path / "s.py"
    script.write_text("import yaml\n")
    home = tmp_path / "home"
    uv = _uv(home)

    def run(cmd: list[str], env: dict[str, str], cwd: str) -> tuple[int, str]:
        return 0, 'WGPROBE {"missing": ["yaml"], "site": []}'

    [p] = stepcheck.check_job(
        Job("j", [Step([str(uv), "run", "--no-project", "python", str(script)])]),
        home,
        run,
    )
    assert "'yaml' (package pyyaml)" in p.text and "--with" in p.fixed
    assert p.fixed[p.fixed.index("--with") + 1] == "pyyaml"


@pytest.mark.parametrize(
    ("argv", "kind", "script", "module"),
    [
        (
            ["uv", "run", "--python", "3.12", "--with=a", "python", "-u", "x.py"],
            "uv",
            "x.py",
            "",
        ),
        (["uv", "run", "--no-project", "python", "-m", "pkg.mod"], "uv", "", "pkg.mod"),
        (["uv", "run", "ruff", "check"], "command", "", ""),
        (["python3", "-X", "dev", "-m", "tool"], "python", "", "tool"),
        (["workgraph", "agents", "brief"], "workgraph", "", ""),
    ],
)
def test_resolve(
    tmp_path: Path, argv: list[str], kind: str, script: str, module: str
) -> None:
    home = tmp_path / "home"
    _uv(home)
    _fake_python(home)
    path = stepcheck.scheduler_env(home)["PATH"]
    r = stepcheck.resolve(argv, path, str(tmp_path))
    assert r.kind == kind and r.module == module
    assert r.script == (str(tmp_path / script) if script else "")


def test_uv_script_with_its_own_dependencies_is_skipped(tmp_path: Path) -> None:
    home = tmp_path / "home"
    uv = _uv(home)
    script = tmp_path / "s.py"
    script.write_text("# /// script\n# dependencies = ['x']\n# ///\nimport x\n")
    r = stepcheck.resolve([str(uv), "run", str(script)], str(uv.parent), "")
    assert r.kind == "skip"


# ---------------------------------------------------------------- fix command
def test_add_command_rebuilds_the_same_job_with_the_fixed_step(
    tmp_path: Path,
) -> None:
    """The printed command, parsed by `schedule add`, gives the job back with
    only the fixed step changed."""
    import argparse

    from workgraph.agents.schedule import cli

    job = Job(
        "resolution-learning",
        [
            Step(
                [
                    "/opt/homebrew/bin/uv",
                    "run",
                    "--no-project",
                    "--with",
                    "pyyaml",
                    "python",
                    "/a b/learn.py",
                    "daily",
                ],
                3600,
            ),
            Step(["python3", "/a b/two.py"], 3600),
        ],
        at=["10:45"],
        on=["wake", "login"],
        days=["mon", "tue"],
        requires=["network", "host:example.org:443"],
        once_per_day_after_success=True,
        writes=["/a b/out", {"path": "/x", "fresh_within": "1d"}],
        models=True,
    )
    fixed = [*job.steps[0].argv[:5], "--with", "jsonschema", *job.steps[0].argv[5:]]
    problem = stepcheck.Problem(
        1, job.steps[0].argv, "uv", "t", ["jsonschema"], ["jsonschema"], fixed
    )
    cmd, lost = stepcheck.add_command(job, [problem])
    assert lost == []
    parser = argparse.ArgumentParser()
    cli.add_schedule_parser(parser.add_subparsers(dest="c"))
    args = parser.parse_args(shlex.split(cmd)[2:])
    got = cli._job_from_args(args)
    want = Job(**{**job.__dict__, "steps": [Step(fixed, 3600), job.steps[1]]})
    assert got.to_json() == want.to_json()


def test_add_command_names_what_it_cannot_carry() -> None:
    job = Job("j", [Step(["a"], 60), Step(["b"], 90, cwd="/w")], lane="net")
    _, lost = stepcheck.add_command(job, [])
    assert any("per-step timeouts" in x for x in lost) and "lane" in lost


# ---------------------------------------------------------------- entry points
def _schedule_add(paths: HubPaths, *argv: str) -> str:
    import argparse
    import contextlib
    import io

    from workgraph.agents.schedule import cli

    parser = argparse.ArgumentParser()
    cli.add_schedule_parser(parser.add_subparsers(dest="c"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert (
            cli.cmd_schedule(parser.parse_args(["schedule", "add", *argv]), paths) == 0
        )
    return out.getvalue()


def test_schedule_add_warns_with_the_fix_and_still_adds_the_job(
    tmp_path: Path,
) -> None:
    paths = HubPaths(tmp_path)
    _fake_python(tmp_path)
    script = _repo(tmp_path)
    out = _schedule_add(
        paths, "rl", "--step", f"python3 '{script}' daily", "--at", "10:45"
    )
    assert "rl" in load_jobs(paths)
    assert f"warning: step 1 `python3 {shlex.quote(str(script))} daily`" in out
    assert f"No module named '{MISSING}'" in out
    assert "fix the job (replaces it): workgraph agents schedule add rl --step" in out
    quiet = _schedule_add(
        paths, "rl", "--step", f"python3 '{script}'", "--at", "10:45", "--no-check"
    )
    assert "warning" not in quiet


def test_health_reports_the_problem_with_the_fix_command(tmp_path: Path) -> None:
    """Health run snapshots the check once a day; health status reads it and
    changes nothing; the issue's advice carries the exact command."""
    import datetime as dt

    from workgraph.agents.health import providers
    from workgraph.agents.schedule.model import save_jobs

    paths = HubPaths(tmp_path)
    _fake_python(tmp_path)
    script = _repo(tmp_path)
    save_jobs(paths, {"rl": Job("rl", [Step(["python3", str(script)])], at=["10:45"])})
    assert providers.step_imports(paths, dt.date.today()) == []  # not checked yet
    calls: list[Any] = []

    def run(cmd: list[str], env: dict[str, str], cwd: str) -> tuple[int, str]:
        calls.append(cmd)
        return stepcheck._run(cmd, env, cwd)

    stepcheck.daily(paths, dt.date(2026, 12, 23), run=run)
    stepcheck.daily(paths, dt.date(2026, 12, 23), run=run)  # once a day
    assert len(calls) == 1
    [f] = providers.step_imports(paths, dt.date.today())
    assert f.feature == "rl" and f.name == "missing-python-module"
    assert f"No module named '{MISSING}'" in f.text
    assert "`workgraph agents schedule add rl --step " in f.advice
    # the schedule changed: the old snapshot no longer counts
    save_jobs(paths, {"rl": Job("rl", [Step(["true"])], at=["10:45"])})
    assert providers.step_imports(paths, dt.date.today()) == []


def test_env_of_a_probe_has_the_schedulers_path_and_no_terminal_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", "/venv")
    monkeypatch.setenv("PYTHONPATH", "/site")
    env = stepcheck.scheduler_env(tmp_path)
    assert env["PATH"].split(":")[0] == str(tmp_path / ".local/bin")
    assert "VIRTUAL_ENV" not in env and "PYTHONPATH" not in env


UV_OFFLINE = (
    "error: Failed to fetch: `https://pypi.org/simple/pyyaml/`\n"
    "  Caused by: error sending request for url (https://pypi.org/simple/pyyaml/)\n"
    "  Caused by: client error (Connect)\n  Caused by: dns error\n"
    "  Caused by: failed to lookup address information: nodename nor servname "
    "provided, or not known\n"
)


def test_offline_uv_probe_is_not_a_broken_step_and_is_checked_again(
    tmp_path: Path,
) -> None:
    """2026-12-25: the snapshot ran with no DNS; `uv run --with pyyaml` could not
    fetch, and six jobs were reported as steps that cannot start, all day."""
    import datetime as dt

    from workgraph.agents.health import providers
    from workgraph.agents.schedule.model import save_jobs

    paths = HubPaths(tmp_path)
    _fake_python(tmp_path)
    script = _repo(tmp_path)
    save_jobs(paths, {"rl": Job("rl", [Step(["python3", str(script)])], at=["10:45"])})
    online = {"up": False}
    calls: list[Any] = []

    def run(cmd: list[str], env: dict[str, str], cwd: str) -> tuple[int, str]:
        calls.append(cmd)
        if not online["up"]:
            return 2, UV_OFFLINE
        return stepcheck._run(cmd, env, cwd)

    day = dt.date(2026, 12, 25)
    skipped: list[str] = []
    job = load_jobs(paths)["rl"]
    assert stepcheck.check_job(job, tmp_path, run, skipped) == []
    assert len(skipped) == 1 and "not checked, no network" in skipped[0]
    assert stepcheck.daily(paths, day, run=run) == {}
    assert providers.step_imports(paths, dt.date.today()) == []
    # back online: the same day is checked again and the real problem shows
    online["up"] = True
    [p] = stepcheck.daily(paths, day, run=run)["rl"]
    assert f"No module named '{MISSING}'" in p["text"]
    n = len(calls)
    stepcheck.daily(paths, day, run=run)  # now cached for the day
    assert len(calls) == n


def test_a_step_that_fails_for_another_reason_is_still_reported(tmp_path: Path) -> None:
    _fake_python(tmp_path)
    script = _repo(tmp_path)

    def run(cmd: list[str], env: dict[str, str], cwd: str) -> tuple[int, str]:
        return 2, "error: No interpreter found for Python 3.99"

    skipped: list[str] = []
    [p] = stepcheck.check_job(
        Job("j", [Step(["python3", str(script)])]), tmp_path, run, skipped
    )
    assert "did not start" in p.text and skipped == []
