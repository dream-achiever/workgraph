# SPDX-License-Identifier: Apache-2.0
"""Run configurations as data (product plan C7)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from workgraph import runconfigs as rc
from workgraph.agents import HubPaths

MANIFEST = """
environments = ["qa", "preprod"]

[[service]]
name = "orders"
repo = "orders-service"
kind = "spring-boot"
main_class = "com.example.OrdersApplication"
module = "orders"
cloud_profile = "orders-dev"
port = 8081
vm_args = ["-Xmx1g"]
[service.profiles]
qa = "qa,local"
preprod = "preprod"
[service.env]
LOG_LEVEL = "debug"
DB_PASSWORD = "keychain:orders-db/dev"
API_KEY = "$ORDERS_API_KEY"

[[service]]
name = "web"
repo = "orders-service"
kind = "node"
command = ["npm", "run", "start"]

[[service]]
name = "tool"
repo = "orders-service"
kind = "command"
command = ["make", "serve"]
"""

POM = """<project>
  <parent><java.version>8</java.version></parent>
  <!-- <java.version>11</java.version> -->
  <properties><java.version>17</java.version></properties>
</project>
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _jdk(version: str) -> str | None:
    return f"/jdks/{rc.java_major(version)}" if version else None


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    repo = ws / "orders-service"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "pom.xml").write_text(POM)
    (repo / "mvnw").write_text("#!/bin/sh\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    (ws / ".workgraph").mkdir()
    (ws / ".workgraph" / "runconfigs.toml").write_text(MANIFEST)
    return ws


@pytest.fixture(autouse=True)
def _hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path / "home"))


def _apply(ws: Path, env: str | None = None, dry_run: bool = False) -> rc.Report:
    return rc.apply(rc.load_manifest(ws), env, dry_run=dry_run, jdk_finder=_jdk)


def test_java_version_from_build_files(tmp_path: Path) -> None:
    (tmp_path / "pom.xml").write_text(POM)
    assert rc.java_version(tmp_path) == "17"
    other = tmp_path / "g"
    other.mkdir()
    (other / "build.gradle.kts").write_text(
        "java { toolchain { languageVersion.set(JavaLanguageVersion.of(21)) } }"
    )
    assert rc.java_version(other) == "21"
    (other / "build.gradle.kts").write_text("sourceCompatibility = '1.8'")
    assert rc.java_version(other) == "1.8"
    assert rc.java_major("1.8") == 8


@pytest.mark.parametrize(
    "line",
    [
        'DB_PASSWORD = "hunter2hunter2"',
        'TOKEN = "ghp_' + "a" * 30 + '"',
        'URL = "postgres://u:pw1234@db/x"',
        'X = "<fill me>"',
    ],
)
def test_literal_secrets_refused(tmp_path: Path, line: str) -> None:
    path = tmp_path / "m.toml"
    path.write_text(
        '[[service]]\nname="a"\nrepo="."\nkind="command"\ncommand=["x"]\n'
        f"[service.env]\n{line}\n"
    )
    with pytest.raises(ValueError):
        rc.load_manifest(path)


def test_manifest_validation(tmp_path: Path) -> None:
    path = tmp_path / "m.toml"
    path.write_text('[[service]]\nname="a"\nrepo="."\nkind="spring-boot"\n')
    with pytest.raises(ValueError, match="main_class"):
        rc.load_manifest(path)
    path.write_text('[[service]]\nname="a"\nrepo="."\nkind="rust"\n')
    with pytest.raises(ValueError, match="kind"):
        rc.load_manifest(path)


def test_apply_writes_everything_and_keeps_git_clean(workspace: Path) -> None:
    repo = workspace / "orders-service"
    report = _apply(workspace)
    names = {p.split("/", 1)[1] for p in report.written}
    assert ".run/orders [qa].xml" in names
    assert ".run/web [preprod].xml" in names
    assert ".workgraph/run/orders-qa.sh" in names
    assert ".vscode/launch.json" in names
    assert _git(repo, "status", "--porcelain") == ""

    xml = (repo / ".run" / "orders [qa].xml").read_text()
    assert "SpringBootApplicationConfigurationType" in xml
    assert 'name="ACTIVE_PROFILES" value="qa,local"' in xml
    assert 'value="/jdks/17"' in xml
    assert 'name="AWS_PROFILE" value="orders-dev"' in xml
    assert "DB_PASSWORD" not in xml and "keychain" not in xml
    assert rc.MARK in xml
    assert "ShConfigurationType" in (repo / ".run" / "web [qa].xml").read_text()

    script = (repo / ".workgraph/run/orders-qa.sh").read_text()
    assert 'DB_PASSWORD="$(security find-generic-password -s orders-db -a dev -w)"' in (
        script
    )
    assert 'API_KEY="${ORDERS_API_KEY}"' in script
    assert "export SPRING_PROFILES_ACTIVE=qa,local" in script
    assert "export JAVA_HOME=/jdks/17" in script
    assert "exec ./mvnw spring-boot:run -pl orders" in script
    assert (repo / ".workgraph/run/orders-qa.sh").stat().st_mode & 0o111

    launch = json.loads((repo / ".vscode/launch.json").read_text())
    by_name = {c["name"]: c for c in launch["configurations"]}
    orders = by_name["orders [qa]"]
    assert orders["workgraph"] is True and orders["type"] == "java"
    assert orders["env"]["API_KEY"] == "${env:ORDERS_API_KEY}"
    assert "DB_PASSWORD" not in orders["env"]
    assert by_name["web [qa]"]["type"] == "node-terminal"
    assert "tool [qa]" not in by_name
    assert any("tool [qa]: no launch.json entry" in n for n in report.notes)

    # Second run: nothing to write; doctor is clean.
    again = _apply(workspace)
    assert again.written == [] and again.removed == []
    assert rc.doctor(rc.load_manifest(workspace), jdk_finder=_jdk) == []


def test_dry_run_writes_nothing(workspace: Path) -> None:
    repo = workspace / "orders-service"
    report = _apply(workspace, dry_run=True)
    assert report.written
    assert not (repo / ".run").exists() and not (repo / ".vscode").exists()
    assert "would write" in report.lines(dry_run=True)[0]


def test_launch_merge_keeps_unmarked_and_refuses_jsonc(workspace: Path) -> None:
    repo = workspace / "orders-service"
    (repo / ".vscode").mkdir()
    mine = {"name": "my debug", "type": "node", "request": "launch"}
    old = {"name": "gone [qa]", "workgraph": True, "type": "java"}
    (repo / ".vscode/launch.json").write_text(
        json.dumps({"version": "0.2.0", "configurations": [mine, old]})
    )
    _apply(workspace, env="qa")
    configs = json.loads((repo / ".vscode/launch.json").read_text())["configurations"]
    names = [c["name"] for c in configs]
    assert names[0] == "my debug" and "gone [qa]" not in names
    assert "orders [qa]" in names and "orders [preprod]" not in names
    # Applying another environment keeps the qa entries.
    _apply(workspace, env="preprod")
    configs = json.loads((repo / ".vscode/launch.json").read_text())["configurations"]
    assert {"orders [qa]", "orders [preprod]", "my debug"} <= {
        c["name"] for c in configs
    }

    jsonc = '{\n  // mine\n  "configurations": []\n}\n'
    (repo / ".vscode/launch.json").write_text(jsonc)
    report = _apply(workspace)
    assert any("not plain JSON" in s for s in report.skipped)
    assert (repo / ".vscode/launch.json").read_text() == jsonc


def test_tracked_files_are_never_touched(workspace: Path) -> None:
    repo = workspace / "orders-service"
    (repo / ".vscode").mkdir()
    (repo / ".vscode/launch.json").write_text('{"configurations": []}\n')
    _git(repo, "add", ".vscode/launch.json")
    _git(repo, "commit", "-qm", "track launch")
    report = _apply(workspace)
    assert any("launch.json (tracked by git" in s for s in report.skipped)
    assert (repo / ".vscode/launch.json").read_text() == '{"configurations": []}\n'
    assert _git(repo, "status", "--porcelain") == ""
    exclude = (repo / ".git/info/exclude").read_text()
    assert "launch.json" not in exclude
    assert "/.run/orders \\[qa\\].xml" in exclude


def test_doctor_reports_missing_stale_and_removed(workspace: Path) -> None:
    repo = workspace / "orders-service"
    manifest = rc.load_manifest(workspace)
    assert any("missing" in p for p in rc.doctor(manifest, jdk_finder=_jdk))
    _apply(workspace)
    (repo / ".run/orders [qa].xml").write_text(f"<!-- {rc.MARK} -->\nold\n")
    (repo / ".workgraph/run/web-qa.sh").unlink()
    problems = rc.doctor(manifest, jdk_finder=_jdk)
    assert "orders-service/.run/orders [qa].xml: stale" in problems
    assert "orders-service/.workgraph/run/web-qa.sh: missing" in problems

    # Service dropped from the manifest: its files are removed on apply.
    text = (workspace / ".workgraph/runconfigs.toml").read_text()
    cut = text.index('[[service]]\nname = "tool"')
    (workspace / ".workgraph/runconfigs.toml").write_text(text[:cut])
    report = _apply(workspace)
    assert "orders-service/.run/tool [qa].xml" in report.removed
    assert not (repo / ".run/tool [qa].xml").exists()
    assert rc.doctor(rc.load_manifest(workspace), jdk_finder=_jdk) == []


def test_heal(workspace: Path, tmp_path: Path) -> None:
    repo = workspace / "orders-service"
    assert rc.heal(tmp_path / "elsewhere") == []
    written = rc.heal(repo, jdk_finder=_jdk)
    assert ".run/orders [qa].xml" in " ".join(written)
    (repo / ".run/orders [qa].xml").unlink()
    assert any("orders [qa]" in w for w in rc.heal(repo, jdk_finder=_jdk))
    (workspace / ".workgraph/runconfigs.toml").write_text("not = [toml")
    assert "heal failed" in rc.heal(repo)[0]


def test_cli(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    rc.add_runconfigs_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["runconfigs", "list", "--manifest", str(workspace)])
    assert rc.cmd_runconfigs(args) == 0
    out = capsys.readouterr().out
    assert "orders [qa]" in out and "profiles qa,local" in out
    args = parser.parse_args(
        ["runconfigs", "apply", "--manifest", str(workspace), "--env", "qa"]
    )
    assert rc.cmd_runconfigs(args) == 0
    assert "dry run" in capsys.readouterr().out
    args = parser.parse_args(["runconfigs", "doctor", "--manifest", str(workspace)])
    assert rc.cmd_runconfigs(args) == 1
    args = parser.parse_args(["runconfigs", "list", "--manifest", "/nope"])
    assert rc.cmd_runconfigs(args) == 2


def test_cmd_provider_reference(workspace: Path, tmp_path: Path) -> None:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True, exist_ok=True)
    (hub.agents_dir / "secret-providers.toml").write_text(
        '[providers.vault]\ncommand = ["vault", "kv", "get", "-field=v", "{ref}"]\n'
    )
    path = workspace / ".workgraph/runconfigs.toml"
    path.write_text(
        path.read_text().replace(
            'DB_PASSWORD = "keychain:orders-db/dev"',
            'DB_PASSWORD = "cmd:vault/secret/orders"',
        )
    )
    rc.apply(rc.load_manifest(workspace), "qa", dry_run=False, jdk_finder=_jdk,
             paths=hub)  # fmt: skip
    script = (workspace / "orders-service/.workgraph/run/orders-qa.sh").read_text()
    assert 'DB_PASSWORD="$(vault kv get -field=v secret/orders)"' in script


def test_eclipse_launch_files_are_opt_in(workspace: Path) -> None:
    """Plan v3 V2-2: Eclipse .launch files, only when the manifest asks."""
    repo = workspace / "orders-service"
    assert not any(".launch" in p for p in _apply(workspace).written)

    manifest = workspace / ".workgraph" / "runconfigs.toml"
    manifest.write_text("eclipse = true\n" + MANIFEST)
    report = _apply(workspace)
    names = {p.split("/", 1)[1] for p in report.written}
    assert ".workgraph/eclipse/orders [qa].launch" in names
    assert ".workgraph/eclipse/tool [preprod].launch" in names
    assert _git(repo, "status", "--porcelain") == ""

    # orders holds secret references -> it runs through the script, never a value
    orders = (repo / ".workgraph/eclipse/orders [qa].launch").read_text()
    assert rc.MARK in orders[:400]
    assert "ProgramLaunchConfigurationType" in orders
    assert "orders-qa.sh" in orders
    assert "keychain" not in orders and "DB_PASSWORD" not in orders

    # a JVM service with plain values only gets a real Spring Boot launch
    manifest.write_text(
        "eclipse = true\n"
        + MANIFEST.replace('DB_PASSWORD = "keychain:orders-db/dev"\n', "").replace(
            'API_KEY = "$ORDERS_API_KEY"\n', ""
        )
    )
    _apply(workspace)
    boot = (repo / ".workgraph/eclipse/orders [qa].launch").read_text()
    assert 'type="org.springframework.ide.eclipse.boot.launch"' in boot
    assert 'value="com.example.OrdersApplication"' in boot
    assert 'key="spring.boot.launch.profile" value="qa,local"' in boot
    assert "JavaSE-17" in boot
    assert '<mapEntry key="AWS_PROFILE" value="orders-dev"/>' in boot

    # turning it off removes the files it wrote
    manifest.write_text(MANIFEST)
    off = _apply(workspace)
    assert any(".launch" in p for p in off.removed)
    assert not (repo / ".workgraph/eclipse/orders [qa].launch").exists()


def test_eclipse_flag_must_be_bool(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="eclipse"):
        rc.parse_manifest(
            {
                "eclipse": "yes",
                "service": [
                    {"name": "a", "repo": ".", "kind": "command", "command": ["x"]}
                ],
            },
            tmp_path / "runconfigs.toml",
        )
