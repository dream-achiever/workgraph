# SPDX-License-Identifier: Apache-2.0
"""bump-version.py: version bump after feature and fix commits (ADR-0055)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/git-hooks/bump-version.py"
INSTALLER = ROOT / "scripts/install-git-hooks.sh"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bump_version", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bump = _load()


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("feat: add work log", "minor"),
        ("feat(agents): add work log", "minor"),
        ("fix: guard heredoc", "patch"),
        ("perf(mcp): faster probe", "patch"),
        ("refactor: split cli", "patch"),
        ("improve: clearer doctor output", "patch"),
        ("feat!: drop old flag", "major"),
        ("fix: x\n\nBREAKING CHANGE: config renamed", "major"),
        ("docs: plan", None),
        ("chore: deps", None),
        ("test: more cases", None),
        ("Update README", None),
        ("Suggested commit message: feat(agents): x", "minor"),
        ("Commit message: `fix: y`", "patch"),
        ("changes", None),
    ],
)
def test_bump_kind(message: str, kind: str | None) -> None:
    assert bump.bump_kind(message) == kind


@pytest.mark.parametrize(
    ("current", "kind", "new"),
    [
        ("0.8.0", "minor", "0.9.0"),
        ("0.8.3", "patch", "0.8.4"),
        ("0.8.3", "major", "0.9.0"),  # pre-1.0: breaking is a minor bump
        ("1.2.3", "major", "2.0.0"),
        ("1.2.3", "minor", "1.3.0"),
    ],
)
def test_next_version(current: str, kind: str, new: str) -> None:
    assert bump.next_version(current, kind) == new


def test_changelog_moves_unreleased_notes() -> None:
    text = (
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- thing\n\n"
        "## [0.8.0] - 2026-01-01\n\nold\n"
    )
    out = bump.set_changelog(text, "0.9.0", "feat: thing", "2026-11-09")
    assert out.index("## [Unreleased]") < out.index("## [0.9.0] - 2026-11-09")
    assert out.index("- thing") > out.index("## [0.9.0]")
    assert out.index("- thing") < out.index("## [0.8.0]")


def test_changelog_uses_subject_when_nothing_unreleased() -> None:
    out = bump.set_changelog("## [Unreleased]\n\n", "0.8.1", "fix: x", "2026-11-09")
    assert "## [0.8.1] - 2026-11-09\n\n- fix: x" in out


def test_uv_lock_only_touches_workgraph() -> None:
    lock = (
        '[[package]]\nname = "other"\nversion = "0.8.0"\n\n'
        '[[package]]\nname = "workgraph"\nversion = "0.8.0"\n'
        'source = { editable = "." }\n'
    )
    out = bump.set_uv_lock(lock, "0.8.0", "0.9.0")
    assert 'name = "other"\nversion = "0.8.0"' in out
    assert 'name = "workgraph"\nversion = "0.9.0"' in out


PYPROJECT = '[project]\nname = "workgraph"\nversion = "{}"\n'
LOCK = '[[package]]\nname = "workgraph"\nversion = "0.8.0"\n'


# ---- end to end through the installed post-commit hook ------------------------------
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None or shutil.which("python3") is None:
        pytest.skip("needs git and python3")
    repo = tmp_path / "wg"
    (repo / "scripts/git-hooks").mkdir(parents=True)
    (repo / "src/workgraph").mkdir(parents=True)
    shutil.copy(INSTALLER, repo / "scripts/install-git-hooks.sh")
    shutil.copy(SCRIPT, repo / "scripts/git-hooks/bump-version.py")
    (repo / "scripts/git-hooks/workgraph-self-install.sh").write_text(
        f'#!/bin/sh\necho "$1" >> "{tmp_path / "installs"}"\n'
    )
    (repo / "pyproject.toml").write_text(PYPROJECT.format("0.8.0"))
    (repo / "uv.lock").write_text(LOCK)
    (repo / "src/workgraph/__init__.py").write_text('def f():\n    return "0.8.0"\n')
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "chore: start")
    _git(repo, "tag", "-a", "v0.8.0", "-m", "start")
    subprocess.run(
        ["sh", "scripts/install-git-hooks.sh"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo


def _version(repo: Path) -> str:
    return str(bump.read_version((repo / "pyproject.toml").read_text()))


def test_feat_commit_bumps_amends_and_tags(repo: Path) -> None:
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: x")
    assert _version(repo) == "0.9.0"
    assert _git(repo, "status", "--porcelain").strip() == ""
    subjects = _git(repo, "log", "--format=%s").split("\n")[:2]
    assert subjects == ["feat: x", "chore: start"]
    assert "pyproject.toml" in _git(repo, "show", "--name-only", "--format=", "HEAD")
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]
    assert 'version = "0.9.0"' in (repo / "uv.lock").read_text()
    assert '"0.9.0"' in (repo / "src/workgraph/__init__.py").read_text()
    assert "## [0.9.0]" in (repo / "CHANGELOG.md").read_text()
    installs = (repo.parent / "installs").read_text().split()
    assert installs == ["post-commit"]  # once, after the amend


def test_docs_commit_does_not_bump(repo: Path) -> None:
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: docs only")  # no package code
    assert _version(repo) == "0.8.0"


def test_fix_on_other_branch_does_not_bump(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "topic")
    (repo / "src/workgraph/y.py").write_text("Y = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fix: y")
    assert _version(repo) == "0.8.0"


def test_commit_that_sets_version_is_left_alone(repo: Path) -> None:
    (repo / "pyproject.toml").write_text(PYPROJECT.format("1.0.0"))
    (repo / "src/workgraph/z.py").write_text("Z = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feat: release 1.0")
    assert _version(repo) == "1.0.0"


def _commit(repo: Path, name: str, message: str, *extra: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text("X = 1\n")
    _git(repo, "add", "-A")
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", message, *extra],
        check=True, capture_output=True, text=True,
    )  # fmt: skip


def test_wrapped_subject_still_releases(repo: Path) -> None:
    _commit(
        repo, "src/workgraph/x.py", "Suggested commit message: feat: x", "--no-verify"
    )
    assert _version(repo) == "0.9.0"


def test_missed_release_is_made_by_the_next_commit(repo: Path) -> None:
    _commit(repo, "src/workgraph/x.py", "wip", "--no-verify")  # missed: no type
    _commit(repo, "src/workgraph/y.py", "feat: y")  # releases itself
    assert _version(repo) == "0.9.0"
    assert _git(repo, "tag", "--list", "v0.9.0").strip() == "v0.9.0"
    _commit(repo, "README.md", "docs: note")  # nothing owed after the release
    assert _version(repo) == "0.9.0"


def test_owed_feature_released_by_a_later_docs_commit(repo: Path) -> None:
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    env_commit = ["commit", "-qm", "feat: x", "--no-verify"]
    # --no-verify skips commit-msg only; make post-commit see the feature as unbumped
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=t@e",
            "-c",
            "user.name=t",
            *env_commit,
        ],
        check=True,
        capture_output=True,
        env={"WORKGRAPH_NO_BUMP": "1", "PATH": _path()},
    )
    assert _version(repo) == "0.8.0"
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "docs: note")
    assert _version(repo) == "0.9.0"
    assert "- feat: x" in (repo / "CHANGELOG.md").read_text()
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]


def _path() -> str:
    import os

    return os.environ["PATH"]


def test_hand_bumped_version_gets_its_tag(repo: Path) -> None:
    (repo / "pyproject.toml").write_text(PYPROJECT.format("0.9.0"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "chore: release 0.9.0", "--no-verify")
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]


def _try_commit(
    repo: Path, message: str, *extra: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", message, *extra],
        capture_output=True, text=True, check=False,
    )  # fmt: skip


def _subject(repo: Path) -> str:
    return _git(repo, "log", "-1", "--format=%s").strip()


def test_commit_msg_strict_refuses_bad_subject_on_code_change(repo: Path) -> None:
    _git(repo, "config", "workgraph.commitSubject", bump.STRICT)  # as before
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    for bad in ("changes", "Suggested commit message: feat: x"):
        result = _try_commit(repo, bad)
        assert result.returncode != 0
        assert "Conventional Commits" in result.stderr
    assert _version(repo) == "0.8.0"


@pytest.mark.parametrize(
    ("typed", "committed", "version"),
    [  # a commit box left the type out (2026-12-23): repaired, released
        (
            "keep promo out of every index",
            "fix(x): keep promo out of every index",
            "0.8.1",
        ),
        ("Suggested commit message: feat: x", "feat: x", "0.9.0"),
        ("`fix(study): x`", "fix(study): x", "0.8.1"),
    ],
)
def test_commit_msg_repairs_a_bad_subject_and_releases(
    repo: Path, typed: str, committed: str, version: str
) -> None:
    (repo / "src/workgraph/agents/x").mkdir(parents=True)
    (repo / "src/workgraph/agents/x/y.py").write_text("Y = 1\n")
    _git(repo, "add", "-A")
    result = _try_commit(repo, typed)
    assert result.returncode == 0, result.stderr
    if committed != typed:
        assert "is not Conventional Commits; committed as" in result.stderr
    assert _subject(repo) == committed
    assert _version(repo) == version


def test_commit_msg_keeps_the_body_and_refuses_an_empty_subject(repo: Path) -> None:
    (repo / "src/workgraph/clock.py").write_text("C = 1\n")
    _git(repo, "add", "-A")
    assert _try_commit(repo, "", "--allow-empty-message").returncode != 0
    assert _try_commit(repo, "tidy the clock\n\nwhy: it drifted").returncode == 0
    assert _git(repo, "log", "-1", "--format=%B").startswith(
        "fix(clock): tidy the clock\n\nwhy: it drifted"
    )


def test_scope_is_the_package_folder_most_files_are_in() -> None:
    assert bump.scope_of(
        ["src/workgraph/agents/study/a.py", "src/workgraph/agents/study/b.py",
         "src/workgraph/agents/hub/c.py", "tests/t.py", "docs/d.md"]
    ) == "study"  # fmt: skip
    assert bump.scope_of(["src/workgraph/mcp/server.py"]) == "mcp"
    assert bump.scope_of(["src/workgraph/clock.py"]) == "clock"
    assert bump.scope_of(["src/workgraph/__init__.py", "pyproject.toml"]) == ""
    assert bump.repaired("tidy", ["pyproject.toml"]) == "fix: tidy"
    assert bump.repaired("feat(x): y", []) == "feat(x): y"
    assert bump.repaired("  ", []) == ""


def test_commit_msg_allows_docs_without_type_merges_and_override(repo: Path) -> None:
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "changes")  # no package code: allowed
    _commit(repo, "src/workgraph/x.py", "Merge branch topic")  # merge-like: allowed
    (repo / "src/workgraph/y.py").write_text("Y = 1\n")
    _git(repo, "add", "-A")
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", "changes"],
        check=True, capture_output=True, env={"WORKGRAPH_NO_BUMP": "1", "PATH": _path()}, # noqa: E501
    )  # fmt: skip


def test_untagged_hand_bump_is_tagged_by_a_later_commit(repo: Path) -> None:
    (repo / "pyproject.toml").write_text(PYPROJECT.format("0.9.0"))
    _git(repo, "add", "-A")
    env = {"WORKGRAPH_NO_BUMP": "1", "PATH": _path()}
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", "changes", "--no-verify"],
        check=True, capture_output=True, env=env,
    )  # fmt: skip
    assert "v0.9.0" not in _git(repo, "tag", "--list")
    first = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "docs: later")
    assert _git(repo, "rev-list", "-n1", "v0.9.0").strip() == first


# ---- the quality gate holds a release ----------------------------------------------
def _gate(repo: Path, code: int) -> None:
    (repo / bump.GATE).write_text(
        f'#!/bin/sh\necho "workgraph gate: FAILED: ruff black" >&2\nexit {code}\n'
        if code
        else "#!/bin/sh\nexit 0\n"
    )


@pytest.fixture
def flog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "features"
    monkeypatch.setenv("WORKGRAPH_FEATURELOG_DIR", str(folder))
    monkeypatch.delenv("WORKGRAPH_FEATURELOG", raising=False)
    monkeypatch.delenv("WORKGRAPH_SKIP_GATE", raising=False)
    return folder


def _rows(folder: Path) -> list[dict[str, object]]:
    import json

    return [
        json.loads(line)
        for f in sorted(folder.glob("*.jsonl"))
        for line in f.read_text().splitlines()
    ]


def test_red_gate_holds_the_release_and_logs_why(repo: Path, flog: Path) -> None:
    _gate(repo, 1)
    _commit(repo, "src/workgraph/x.py", "feat: x")
    assert _version(repo) == "0.8.0"
    assert _git(repo, "tag", "--list").split() == ["v0.8.0"]
    assert not (repo.parent / "installs").exists()  # not reinstalled
    row, verdict = _rows(flog)
    assert row["ev"] == "problem" and row["job"] == "release"
    assert row["path"] == "release/quality-gate" and row["kind"] == "gate-red"
    assert "ruff black" in str(row["msg"]) and "0.8.0 -> 0.9.0" in str(row["msg"])
    # the gate's verdict, which counts as a run of the release row
    assert (verdict["ev"], verdict["outcome"]) == ("check", "fail")
    assert verdict["path"] == "release/quality-gate" and "fp" not in verdict


def test_green_gate_bumps_and_installs_as_before(repo: Path, flog: Path) -> None:
    _gate(repo, 0)
    _commit(repo, "src/workgraph/x.py", "feat: x")
    assert _version(repo) == "0.9.0"
    assert _git(repo, "tag", "--list").split() == ["v0.8.0", "v0.9.0"]
    assert (repo.parent / "installs").read_text().split() == ["post-commit"]
    [row] = _rows(flog)  # the pass that closes open "quality gate red" issues
    assert (row["ev"], row["outcome"], row["job"]) == ("check", "ok", "release")
    assert row["path"] == "release/quality-gate" and "0.8.0 -> 0.9.0" in str(row["msg"])


def test_held_release_is_made_once_the_gate_is_green(repo: Path, flog: Path) -> None:
    _gate(repo, 1)
    _commit(repo, "src/workgraph/x.py", "feat: x")
    assert _version(repo) == "0.8.0"
    _gate(repo, 0)
    _commit(repo, "README.md", "docs: fixed lint")
    assert _version(repo) == "0.9.0"
    assert "- feat: x" in (repo / "CHANGELOG.md").read_text()


def test_skip_gate_releases_with_a_warning(
    repo: Path, flog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copy(ROOT / bump.GATE, repo / bump.GATE)  # the real gate script
    monkeypatch.setenv("WORKGRAPH_SKIP_GATE", "1")
    (repo / "src/workgraph/x.py").write_text("X = 1\n")
    _git(repo, "add", "-A")
    out = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@e", "-c", "user.name=t",
         "commit", "-qm", "fix: x"],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    assert "WARNING: skipped (WORKGRAPH_SKIP_GATE=1)" in out.stderr
    assert _version(repo) == "0.8.1"
    assert _rows(flog) == []  # a skipped gate is no evidence that it passes


def test_no_gate_script_means_no_gate(tmp_path: Path) -> None:
    assert bump.run_gate(tmp_path) is None


def test_feature_log_row_becomes_a_health_issue(flog: Path, tmp_path: Path) -> None:
    import datetime as dt

    from workgraph.agents.context import HubPaths
    from workgraph.agents.health import feature_events

    bump.log_gate_red("ruff", "quality gate FAILED: ruff; release 0.8.0 -> 0.9.0 held")
    bump.log_gate_red("ruff", "quality gate FAILED: ruff; release 0.9.0 -> 0.10.0 held")
    found = feature_events.found(HubPaths(tmp_path), dt.date.today())
    [issue] = found  # one issue however many releases it held
    assert issue.feature == "release" and issue.count == 2
    assert "quality-gate: gate-red: quality gate FAILED: ruff" in issue.text


def test_feature_log_off_writes_nothing(
    flog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKGRAPH_FEATURELOG", "0")
    bump.log_gate_red("ruff", "x")
    bump.log_gate_green("x")
    assert not flog.exists()


def test_a_later_green_gate_closes_the_red_gate_issue(
    flog: Path, tmp_path: Path
) -> None:
    import datetime as dt

    from workgraph.agents.context import HubPaths
    from workgraph.agents.health import feature_events, issues, status

    paths = HubPaths(tmp_path)
    bump.log_gate_red("ruff", "quality gate FAILED: ruff; release 0.8.0 -> 0.9.0 held")
    [issue] = feature_events.found(paths, dt.date.today())
    led: dict[str, issues.Entry] = {}
    issues.update(led, [issue], issue.last)
    import time

    time.sleep(1.1)  # the ledger keeps seconds: a pass must come after the failure
    bump.log_gate_green("quality gate passed; release 0.8.0 -> 0.9.0")
    _, checks = status.feature_runs(paths, dt.date.today())
    issues.update(led, [issue], dt.datetime.now(), passes=status.passes(checks))
    assert led[issue.id].state == "quiet"
    assert led[issue.id].closed_by == "quality-gate passed"
