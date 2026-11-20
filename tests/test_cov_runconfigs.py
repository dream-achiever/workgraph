# SPDX-License-Identifier: Apache-2.0
"""Extra coverage for ``workgraph.runconfigs``: validation, rendering, git, CLI."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph import runconfigs as rc


@pytest.fixture(autouse=True)
def _hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _svc(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"name": "a", "repo": ".", "kind": "command"}
    base["command"] = ["run"]
    base.update(over)
    return base


def _parse(tmp_path: Path, *services: dict[str, Any], **top: Any) -> rc.Manifest:
    return rc.parse_manifest({"service": list(services), **top}, tmp_path / "m.toml")


def _service(repo: Path, **over: Any) -> rc.Service:
    fields: dict[str, Any] = {"name": "svc", "repo": repo, "kind": "command"}
    fields.update(over)
    return rc.Service(**fields)


def _resolved(service: rc.Service, **over: Any) -> rc.Resolved:
    fields: dict[str, Any] = {
        "service": service,
        "env": "qa",
        "java": "",
        "jdk": "",
        "profiles": "",
        "env_vars": {},
        "notes": (),
    }
    fields.update(over)
    return rc.Resolved(**fields)


# ---- validation ------------------------------------------------------------------


def test_str_list_accepts_shell_string_and_rejects_bad_types() -> None:
    assert rc._str_list("a 'b c'", "w") == ("a", "b c")
    assert rc._str_list(None, "w") == ()
    with pytest.raises(ValueError, match="list of strings"):
        rc._str_list([1, 2], "w")


def test_check_env_value_rejects_bad_key_and_non_string() -> None:
    with pytest.raises(ValueError, match="not an environment variable name"):
        rc.check_env_value("1BAD", "x", "w")
    with pytest.raises(ValueError, match="must be a string"):
        rc.check_env_value("OK", 5, "w")  # type: ignore[arg-type]
    assert rc.check_env_value("OK", "$HOME", "w") == "$HOME"
    assert rc.check_env_value("LEVEL", "debug", "w") == "debug"


def test_env_table_must_be_table() -> None:
    assert rc._env_table(None, "w") == {}
    with pytest.raises(ValueError, match="must be a table"):
        rc._env_table(["x"], "w")


@pytest.mark.parametrize(
    ("services", "match"),
    [
        ([], "at least one"),
        (["str"], "must be a table"),
        ([_svc(name="")], "name must be"),
        ([_svc(), _svc()], "duplicate name"),
        ([_svc(kind="ruby")], "kind must be one of"),
        ([_svc(repo="")], "needs repo"),
        ([_svc(profiles=["x"])], "profiles must be a table"),
        ([_svc(profiles={"bad env!": "p"})], "bad environment name"),
        ([_svc(env_by_environment=["x"])], "env_by_environment must be a table"),
        ([_svc(env_by_environment={"bad env!": {}})], "bad environment name"),
        ([_svc(kind="java", command=None)], "needs main_class"),
        ([_svc(kind="node", command=None)], "needs command"),
        ([_svc(kind="python", command=None)], "needs module or command"),
        ([_svc(port="80")], "port must be an integer"),
        ([_svc(cloud_profile="ghp_" + "a" * 36)], "cloud_profile must be"),
        ([_svc(intellij="eclipse")], "intellij must be"),
        ([_svc(args=["--token=ghp_" + "a" * 36])], "looks like a literal secret"),
    ],
)
def test_parse_manifest_errors(tmp_path: Path, services: list, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        rc.parse_manifest({"service": services}, tmp_path / "m.toml")


def test_parse_manifest_environments_and_defaults(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="environments: bad name"):
        _parse(tmp_path, _svc(), environments=["ok", "bad name"])
    m = _parse(tmp_path, _svc())
    assert m.environments == ("local",)
    m = _parse(
        tmp_path,
        _svc(
            profiles={"qa": ["a", "b"]},
            env_by_environment={"qa": {"X": "1"}, "dev": {"Y": "2"}},
            repo=str(tmp_path / "abs"),
        ),
    )
    assert m.environments == ("qa", "dev")
    assert m.services[0].profiles == {"qa": "a,b"}
    assert m.services[0].repo == (tmp_path / "abs").resolve()
    m = _parse(tmp_path, _svc(), environments=["x", "y"])
    assert m.environments == ("x", "y")


def test_parse_manifest_workspace_is_parent_of_dot_workgraph(tmp_path: Path) -> None:
    path = tmp_path / ".workgraph" / "runconfigs.toml"
    m = rc.parse_manifest({"service": [_svc(repo="r")]}, path)
    assert m.workspace == tmp_path.resolve()
    assert m.services[0].repo == (tmp_path / "r").resolve()


def test_load_manifest_missing_and_invalid_toml(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no run-configuration manifest"):
        rc.load_manifest(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("x = [", encoding="utf-8")
    with pytest.raises(ValueError, match=r"bad\.toml"):
        rc.load_manifest(bad)


def test_find_manifest_walks_up(tmp_path: Path) -> None:
    (tmp_path / ".workgraph").mkdir()
    (tmp_path / ".workgraph" / "runconfigs.toml").write_text("", encoding="utf-8")
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    assert rc.find_manifest(deep) == tmp_path.resolve() / rc.MANIFEST


# ---- java version and JDK ----------------------------------------------------------


def test_java_version_module_pom_and_gradle_variants(tmp_path: Path) -> None:
    repo = tmp_path / "r"
    (repo / "mod").mkdir(parents=True)
    (repo / "mod" / "pom.xml").write_text(
        "<project><maven.compiler.release>21</maven.compiler.release></project>"
    )
    assert rc.java_version(repo) == "21"

    g = tmp_path / "g"
    (g / "app").mkdir(parents=True)
    (g / "app" / "build.gradle").write_text(
        "sourceCompatibility = JavaVersion.VERSION_1_8\n"
    )
    assert rc.java_version(g) == "1.8"

    k = tmp_path / "k"
    k.mkdir()
    (k / "build.gradle.kts").write_text("kotlin { jvmToolchain(17) }\n")
    assert rc.java_version(k) == "17"

    nothing = tmp_path / "n"
    nothing.mkdir()
    (nothing / "pom.xml").write_text("<project/>")
    (nothing / "build.gradle").write_text("plugins {}\n")
    assert rc.java_version(nothing) is None


def test_java_major() -> None:
    assert rc.java_major("1.8") == 8
    assert rc.java_major("17.0.2") == 17


def test_default_jdk_finder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc.Path, "exists", lambda self: False)
    assert rc.default_jdk_finder("17") is None
    monkeypatch.setattr(rc.Path, "exists", lambda self: True)

    calls: list[list[str]] = []

    def ok(argv: list[str], **kw: Any) -> SimpleNamespace:
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="/jdk/17\n")

    monkeypatch.setattr(rc.subprocess, "run", ok)
    assert rc.default_jdk_finder("17") == "/jdk/17"
    assert calls[0] == ["/usr/libexec/java_home", "-v", "17", "-F"]

    monkeypatch.setattr(
        rc.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(returncode=1, stdout=""),
    )
    assert rc.default_jdk_finder("17") is None

    def boom(argv: list[str], **kw: Any) -> None:
        raise subprocess.TimeoutExpired(argv, 10)

    monkeypatch.setattr(rc.subprocess, "run", boom)
    assert rc.default_jdk_finder("17") is None
    assert rc.default_jdk_finder("x") is None  # ValueError from java_major


# ---- resolve / render --------------------------------------------------------------


def test_resolve_notes_and_port_env(tmp_path: Path) -> None:
    java = _service(tmp_path, kind="java", main_class="M", port=9000)
    r = rc.resolve(java, "qa", lambda v: None)
    assert r.notes == ("no Java version in the manifest, pom.xml or build.gradle",)
    assert r.env_vars["PORT"] == "9000"

    java17 = _service(tmp_path, kind="java", main_class="M", java_version="17")
    r = rc.resolve(java17, "qa", lambda v: None)
    assert r.notes == ("no JDK 17 found; the IDE uses its default JDK",)


def test_intellij_type_and_application_render(tmp_path: Path) -> None:
    explicit = _service(tmp_path, kind="node", command=("x",), intellij="application")
    assert rc._intellij_type(_resolved(explicit)) == "application"
    java = _service(
        tmp_path,
        kind="java",
        main_class="com.M",
        module="core",
        vm_args=("-Xmx1g",),
        args=("--a", "b c"),
    )
    r = _resolved(java, jdk="/jdk", env_vars={"A": "1"})
    assert rc._intellij_type(r) == "application"
    xml = rc.render_intellij(r)
    assert 'type="Application"' in xml
    assert 'name="MAIN_CLASS_NAME" value="com.M"' in xml
    assert 'name="ALTERNATIVE_JRE_PATH" value="/jdk"' in xml
    assert '<module name="core" />' in xml
    assert "PROGRAM_PARAMETERS" in xml and "'b c'" in xml
    assert '<env name="A" value="1" />' in xml


def test_render_vscode_variants(tmp_path: Path) -> None:
    java = _service(
        tmp_path,
        kind="java",
        main_class="M",
        module="core",
        vm_args=("-Xmx1g",),
        args=("x",),
    )
    e = rc.render_vscode(
        _resolved(java, jdk="/jdk", env_vars={"S": "keychain:a/b", "R": "$HOME"})
    )
    assert e is not None
    assert e["projectName"] == "core"
    assert e["javaExec"] == str(Path("/jdk") / "bin" / "java")
    assert e["vmArgs"] == "-Xmx1g" and e["args"] == ["x"]
    assert e["env"] == {"R": "${env:HOME}"}  # keychain refs never in launch.json

    py = _service(tmp_path, kind="python", module="pkg.main", args=("--v",))
    e = rc.render_vscode(_resolved(py))
    assert e is not None
    assert (e["type"], e["module"], e["args"]) == ("debugpy", "pkg.main", ["--v"])

    pycmd = _service(tmp_path, kind="python", command=("python3", "x.py"))
    e = rc.render_vscode(_resolved(pycmd))
    assert e is not None and e["command"] == "python3 x.py"


def test_ref_shell_variants() -> None:
    assert rc._ref_shell("${TOKEN}", {}) == '"${TOKEN}"'
    assert rc._ref_shell("keychain:svc", {}) == (
        '"$(security find-generic-password -s svc -w)"'
    )
    assert rc._ref_shell("keychain:svc/acct", {}) == (
        '"$(security find-generic-password -s svc -a acct -w)"'
    )
    with pytest.raises(ValueError, match="unknown secret provider"):
        rc._ref_shell("cmd:vault/x", {})
    with pytest.raises(ValueError, match="unsupported reference"):
        rc._ref_shell("file:git/x", {})


def test_launch_argv_variants(tmp_path: Path) -> None:
    py = _service(tmp_path, kind="python", module="pkg", args=("a",))
    assert rc._launch_argv(_resolved(py)) == ["python3", "-m", "pkg", "a"]

    mvn = tmp_path / "mvn"
    mvn.mkdir()
    (mvn / "pom.xml").write_text("<project/>")
    boot = _service(
        mvn,
        kind="spring-boot",
        main_class="M",
        module="api",
        vm_args=("-Xmx1g",),
        args=("--x=1",),
    )
    assert rc._launch_argv(_resolved(boot)) == [
        "mvn",
        "spring-boot:run",
        "-pl",
        "api",
        "-Dspring-boot.run.jvmArguments=-Xmx1g",
        "-Dspring-boot.run.arguments=--x=1",
    ]
    java = _service(mvn, kind="java", main_class="com.M")
    assert rc._launch_argv(_resolved(java)) == [
        "mvn",
        "-q",
        "exec:java",
        "-Dexec.mainClass=com.M",
    ]

    gradle = tmp_path / "gradle"
    gradle.mkdir()
    (gradle / "gradlew").write_text("")
    boot_g = _service(gradle, kind="spring-boot", main_class="M", module="api")
    assert rc._launch_argv(_resolved(boot_g)) == ["./gradlew", ":api:bootRun"]
    plain = tmp_path / "plain"
    plain.mkdir()
    java_g = _service(plain, kind="java", main_class="M")
    assert rc._launch_argv(_resolved(java_g)) == ["gradle", "run"]


def test_render_script_exports_jdk(tmp_path: Path) -> None:
    s = _service(tmp_path, command=("run",))
    text = rc.render_script(_resolved(s, jdk="/jdk 17"), {})
    assert "export JAVA_HOME='/jdk 17'" in text
    assert 'export PATH="$JAVA_HOME/bin:$PATH"' in text
    assert text.rstrip().endswith('exec run "$@"')


# ---- git helpers ---------------------------------------------------------------------


def test_git_helper_handles_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> None:
        raise OSError("no git")

    monkeypatch.setattr(rc.subprocess, "run", boom)
    assert rc._git(Path("/x"), "status") == (1, "")
    assert rc.tracked(Path("/x"), []) == set()
    assert rc.tracked(Path("/x"), ["a"]) == set()
    assert rc.exclude_file(Path("/x")) is None


def test_exclude_file_relative_common_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rc, "_git", lambda repo, *a: (0, ".git\n"))
    assert rc.exclude_file(tmp_path) == (tmp_path / ".git").resolve() / "info" / (
        "exclude"
    )


def test_exclude_pattern_escapes_and_merge() -> None:
    assert rc._exclude_pattern("a[b]*.txt") == "/a\\[b\\]\\*.txt"
    assert rc._exclude_pattern("trail ") == "/trail\\ "
    block = rc.exclude_block(["x"])
    merged = rc._merge_exclude("keep\n" + block + "\n", rc.exclude_block(["y"]))
    assert "/y" in merged and "/x" not in merged and merged.startswith("keep\n")


# ---- record / envs / report ----------------------------------------------------------


def test_load_record_and_envs(tmp_path: Path) -> None:
    (tmp_path / rc.RECORD).parent.mkdir(parents=True)
    (tmp_path / rc.RECORD).write_text("[1, 2]")
    assert rc._load_record(tmp_path) == {}
    (tmp_path / rc.RECORD).write_text('{"files": {"a": 1}}')
    assert rc._load_record(tmp_path) == {"a": "1"}
    m = _parse(tmp_path, _svc())
    assert rc._envs(m, "qa") == ("qa",)
    with pytest.raises(ValueError, match="bad environment name"):
        rc._envs(m, "bad env")


def test_report_lines() -> None:
    rep = rc.Report(unchanged=["a", "b"])
    assert rep.lines(dry_run=True) == ["up to date (2 file(s))"]
    rep = rc.Report(written=["w"], removed=["r"], skipped=["s"], notes=["n"])
    assert rep.lines(dry_run=False) == [
        "wrote: w",
        "removed: r",
        "skipped: s",
        "note: n",
    ]
    assert rep.lines(dry_run=True)[:2] == ["would write: w", "would remove: r"]


def test_launch_merge_rejects_non_list() -> None:
    with pytest.raises(ValueError, match="not a list"):
        rc._launch_merge({"configurations": {}}, [], set())


def test_is_ours_oserror(tmp_path: Path) -> None:
    assert rc._is_ours(tmp_path / "missing") is False


# ---- apply / doctor without git ---------------------------------------------


def _no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """No git repo: nothing tracked, no exclude file, empty status."""
    monkeypatch.setattr(rc, "_git", lambda repo, *args: (1, ""))


def _cmd_manifest(tmp_path: Path, **top: Any) -> rc.Manifest:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return rc.parse_manifest(
        {
            "service": [
                {"name": "tool", "repo": str(repo), "kind": "command", "command": ["x"]}
            ],
            "environments": ["qa"],
            **top,
        },
        tmp_path / "m.toml",
    )


def test_apply_skips_missing_repo_and_filters_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_git(monkeypatch)
    m = rc.parse_manifest(
        {"service": [_svc(repo=str(tmp_path / "gone"))], "environments": ["qa"]},
        tmp_path / "m.toml",
    )
    rep = rc.apply(m, dry_run=True)
    assert rep.skipped == [f"{(tmp_path / 'gone').resolve()} (repo folder not found)"]
    assert rc.doctor(m) == [f"{(tmp_path / 'gone').resolve()}: repo folder not found"]
    m2 = _cmd_manifest(tmp_path)
    rep = rc.apply(m2, dry_run=True, repos=[tmp_path / "elsewhere"])
    assert rep.written == [] and rep.skipped == []


def test_apply_writes_without_git_exclude_and_removes_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_git(monkeypatch)
    m = _cmd_manifest(tmp_path)
    repo = (tmp_path / "repo").resolve()
    rep = rc.apply(m, dry_run=False)
    assert "repo/.workgraph/run/tool-qa.sh" in rep.written
    assert any("no launch.json entry" in n for n in rep.notes)
    assert not (repo / ".vscode").exists()  # command services: no launch.json
    record = json.loads((repo / rc.RECORD).read_text())
    assert ".workgraph/run/tool-qa.sh" in record["files"]

    # a recorded file the manifest no longer makes is stale; ours -> removed,
    # foreign -> left alone.
    stale = repo / ".workgraph/run/old-qa.sh"
    stale.write_text(f"# {rc.MARK}\n")
    foreign = repo / ".workgraph/run/foreign.sh"
    foreign.write_text("mine\n")
    record["files"]["missing.sh"] = "x"
    record["files"][".workgraph/run/old-qa.sh"] = "x"
    record["files"][".workgraph/run/foreign.sh"] = "x"
    (repo / rc.RECORD).write_text(json.dumps(record))
    problems = rc.doctor(m)
    assert "repo/.workgraph/run/old-qa.sh: no longer in the manifest" in problems
    rep = rc.apply(m, dry_run=False)
    assert rep.removed == ["repo/.workgraph/run/old-qa.sh"]
    assert not stale.exists() and foreign.exists()


def test_doctor_flags_missing_exclude_and_git_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = _cmd_manifest(tmp_path)
    repo = (tmp_path / "repo").resolve()
    gitdir = tmp_path / "gitdir"

    def fake(r: Path, *args: str) -> tuple[int, str]:
        if "rev-parse" in args:
            return 0, str(gitdir) + "\n"
        if "status" in args:
            return 0, "?? .workgraph/run/tool-qa.sh\n"
        return 1, ""

    monkeypatch.setattr(rc, "_git", fake)
    problems = rc.doctor(m)
    assert f"{repo.name}: generated files not in .git/info/exclude" in problems
    assert f"{repo.name}: generated files show in git status" in problems
    assert f"{repo.name}/.workgraph/run/tool-qa.sh: missing" in problems
    rc.apply(m, dry_run=False)
    text = (gitdir / "info" / "exclude").read_text()
    assert rc.EXCLUDE_BEGIN in text and "/.workgraph/run/tool-qa.sh" in text
    # second apply: exclude unchanged (no rewrite), files unchanged
    rep = rc.apply(m, dry_run=False)
    assert rep.written == [] and "repo/.workgraph/run/tool-qa.sh" in rep.unchanged


def test_apply_launch_json_not_an_object_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_git(monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".vscode").mkdir()
    (repo / ".vscode/launch.json").write_text("[]")
    m = rc.parse_manifest(
        {
            "service": [
                {"name": "web", "repo": str(repo), "kind": "node", "command": ["npm"]}
            ],
            "environments": ["qa"],
        },
        tmp_path / "m.toml",
    )
    rep = rc.apply(m, dry_run=True)
    assert any("launch.json (not plain JSON" in s for s in rep.skipped)


def test_list_lines_reports_java_without_jdk_and_refs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    m = rc.parse_manifest(
        {
            "service": [
                {
                    "name": "api",
                    "repo": str(repo),
                    "kind": "java",
                    "main_class": "M",
                    "java_version": "17",
                    "env": {"TOKEN": "$API_TOKEN"},
                }
            ],
            "environments": ["qa"],
        },
        tmp_path / "m.toml",
    )
    rows = rc.list_lines(m, jdk_finder=lambda v: None)
    assert "java 17 (no JDK)" in rows[1]
    assert "refs TOKEN" in rows[1]


def test_heal_repo_not_in_manifest(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".workgraph").mkdir(parents=True)
    (ws / "other").mkdir()
    (ws / "svc").mkdir()
    (ws / ".workgraph/runconfigs.toml").write_text(
        '[[service]]\nname="a"\nrepo="svc"\nkind="command"\ncommand=["x"]\n'
    )
    assert rc.heal(ws / "other") == []


# ---- CLI ---------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    rc.add_runconfigs_parser(p.add_subparsers(dest="command"))
    return p


def test_cli_without_manifest_uses_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    args = _parser().parse_args(["runconfigs", "list"])
    assert rc.cmd_runconfigs(args) == 2
    assert "no .workgraph/runconfigs.toml here or above" in capsys.readouterr().out

    (tmp_path / "svc").mkdir()
    (tmp_path / ".workgraph").mkdir()
    (tmp_path / ".workgraph/runconfigs.toml").write_text(
        'environments=["qa"]\n[[service]]\nname="a"\nrepo="svc"\n'
        'kind="command"\ncommand=["x"]\n'
    )
    _no_git(monkeypatch)
    args = _parser().parse_args(["runconfigs", "apply", "--yes"])
    assert rc.cmd_runconfigs(args) == 0
    out = capsys.readouterr().out
    assert "wrote: svc/.workgraph/run/a-qa.sh" in out and "dry run" not in out
    args = _parser().parse_args(["runconfigs", "doctor"])
    assert rc.cmd_runconfigs(args) == 0
    assert "run configurations: ok" in capsys.readouterr().out
