# SPDX-License-Identifier: Apache-2.0
"""Manifest parser edge cases (``graph/manifests.py``): unreadable and
malformed files, BOM imports, Poetry/Cargo spec shapes, Terraform blocks."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.graph import manifests as mf


def _coords(deps: list[mf.DeclaredDependency]) -> dict[str, str]:
    return {d.coordinate: d.version for d in deps}


def test_unreadable_files_give_nothing(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    assert mf.parse_pom_xml(missing) == []
    assert mf.parse_package_json(missing) == []
    assert mf.parse_pyproject_toml(missing) == []
    assert mf.parse_go_mod(missing) == []
    assert mf.parse_cargo_toml(missing) == []


def test_malformed_files_give_nothing(tmp_path: Path) -> None:
    bad_json = tmp_path / "package.json"
    bad_json.write_text("{not json")
    assert mf.parse_package_json(bad_json) == []
    bad_json.write_text("[1, 2]")
    assert mf.parse_package_json(bad_json) == []
    bad_toml = tmp_path / "pyproject.toml"
    bad_toml.write_text("[project\nname=")
    assert mf.parse_pyproject_toml(bad_toml) == []
    bad_cargo = tmp_path / "Cargo.toml"
    bad_cargo.write_bytes(b"\xff\xfe")
    assert mf.parse_cargo_toml(bad_cargo) == []


def test_pom_bom_import_and_unresolved_property(tmp_path: Path) -> None:
    pom = tmp_path / "pom.xml"
    pom.write_text("""<project>
  <properties>
    <base.version>2.0</base.version>
    <spring.version>${base.version}</spring.version>
  </properties>
  <dependencyManagement><dependencies>
    <dependency>
      <groupId>org.springframework</groupId>
      <artifactId>spring-bom</artifactId>
      <version>${spring.version}</version>
      <type>pom</type>
      <scope>import</scope>
    </dependency>
  </dependencies></dependencyManagement>
  <dependency>
    <groupId>x</groupId>
    <artifactId>y</artifactId>
    <version>${missing.prop}</version>
  </dependency>
</project>""")
    deps = {d.coordinate: d for d in mf.parse_pom_xml(pom)}
    assert deps["x:y"].version == "${missing.prop}"
    assert deps["org.springframework:spring-bom"].version == "2.0"


def test_package_json_odd_sections(tmp_path: Path) -> None:
    p = tmp_path / "package.json"
    p.write_text(
        '{"dependencies": {"a": null, "b": "^1"}, "devDependencies": ["x"],'
        ' "peerDependencies": {"c": 2}}'
    )
    deps = mf.parse_package_json(p)
    assert _coords(deps) == {"a": "(unspecified)", "b": "^1", "c": "2"}
    assert {d.kind for d in deps} == {"dependencies", "peerDependencies"}


def test_pyproject_project_optional_and_poetry(tmp_path: Path) -> None:
    p = tmp_path / "pyproject.toml"
    p.write_text("""
[project]
dependencies = ["requests[socks]>=2", 5, "rich"]
[project.optional-dependencies]
dev = ["pytest>=8", 3]
broken = "not-a-list"
[tool.poetry.dependencies]
python = "^3.12"
httpx = "^0.27"
pydantic = { version = "^2", extras = ["email"] }
local = { path = "../local" }
weird = 3
[tool.poetry.dev-dependencies]
black = "*"
""")
    deps = mf.parse_pyproject_toml(p)
    by = {(d.coordinate, d.kind): d.version for d in deps}
    assert by[("requests", "project.dependencies")] == ">=2"
    assert by[("rich", "project.dependencies")] == "(unspecified)"
    assert by[("pytest", "optional:dev")] == ">=8"
    assert by[("httpx", "poetry.dependencies")] == "^0.27"
    assert by[("pydantic", "poetry.dependencies")] == "^2"
    assert by[("local", "poetry.dependencies")] == '{"path": "../local"}'
    assert by[("weird", "poetry.dependencies")] == "3"
    assert by[("black", "poetry.dev-dependencies")] == "*"
    assert not any(d.coordinate == "python" for d in deps)


def test_pyproject_tool_without_poetry(tmp_path: Path) -> None:
    p = tmp_path / "pyproject.toml"
    p.write_text('[tool.ruff]\nline-length = 88\n[tool.poetry]\nname = "x"\n')
    assert mf.parse_pyproject_toml(p) == []


def test_go_mod_single_and_block_require(tmp_path: Path) -> None:
    p = tmp_path / "go.mod"
    p.write_text(
        "module x\n\n// comment\nrequire github.com/a/b v1.2.3\nrequire short\n"
        "require (\n  github.com/c/d v0.1.0\n  lonely\n)\n"
    )
    assert _coords(mf.parse_go_mod(p)) == {
        "github.com/a/b": "v1.2.3",
        "github.com/c/d": "v0.1.0",
    }


def test_cargo_versions(tmp_path: Path) -> None:
    p = tmp_path / "Cargo.toml"
    p.write_text("""
[dependencies]
serde = "1"
tokio = { version = "1.3", features = ["full"] }
mine = { path = "../mine" }
odd = 7
[dev-dependencies]
insta = "1"
""")
    by = _coords(mf.parse_cargo_toml(p))
    assert by == {
        "serde": "1",
        "tokio": "1.3",
        "mine": "(unspecified)",
        "odd": "7",
        "insta": "1",
    }


def test_terraform_providers_and_skipped_dirs(tmp_path: Path) -> None:
    (tmp_path / "main.tf").write_text("""
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    random = {
      source = "hashicorp/random"
    }
    nosource = {
      version = "1"
    }
  }
}
""")
    skipped = tmp_path / "node_modules" / "m"
    skipped.mkdir(parents=True)
    (skipped / "x.tf").write_text('required_providers { a = { source = "skip/me" } }')
    (tmp_path / "dir.tf").mkdir()  # a folder named *.tf is not a file
    deps = mf.find_terraform_provider_dependencies(tmp_path)
    assert _coords(deps) == {
        "hashicorp/aws": "~> 5.0",
        "hashicorp/random": "(unspecified)",
    }


def test_terraform_unreadable_file_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.tf").write_text('required_providers { a = { source = "x/y" } }')
    orig = Path.read_text

    def boom(self: Path, *a: object, **k: object) -> str:
        if self.suffix == ".tf":
            raise OSError("denied")
        return orig(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", boom)
    assert mf.find_terraform_provider_dependencies(tmp_path) == []


def test_terraform_unbalanced_blocks() -> None:
    assert mf._parse_tf_required_providers("required_providers", "m.tf") == []
    assert mf._parse_tf_required_providers("required_providers { a = {", "m.tf") == []
    assert mf._extract_braced_block("no braces", 0) is None
    assert mf._parse_tf_provider_entries("a = { source = ", "m.tf") == []


def test_pom_properties_resolve_nested_chain() -> None:
    props = mf._pom_properties(
        "<properties><a>${b}</a><b>${c}</b><c>3</c></properties>"
    )
    assert props == {"a": "3", "b": "3", "c": "3"}


def test_split_pep508_unclosed_extra() -> None:
    assert mf._split_pep508("pkg[extra") == ("pkg", "[extra")
    assert mf._split_pep508("pkg [x] ==1") == ("pkg", "==1")


def test_parse_repo_dependencies_reads_every_manifest(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("require github.com/a/b v1\n")
    (tmp_path / "Cargo.toml").write_text('[dependencies]\nserde = "1"\n')
    got = _coords(mf.parse_repo_dependencies(tmp_path))
    assert got == {"github.com/a/b": "v1", "serde": "1"}


def test_shared_pairs_sorted() -> None:
    d = mf.DeclaredDependency(
        coordinate="c", version="1", manifest_path="p", kind="dependency"
    )
    pairs = mf.shared_dependency_pairs({"b": [d], "a": [d], "c": []})
    assert [(a, b) for a, b, _, _ in pairs] == [("a", "b")]


def test_pyproject_wrong_shapes(tmp_path: Path) -> None:
    p = tmp_path / "pyproject.toml"
    p.write_text(
        'tool = "x"\n[project]\ndependencies = "x"\noptional-dependencies = 3\n'
    )
    assert mf.parse_pyproject_toml(p) == []
    p.write_text('[tool]\npoetry = "x"\n')
    assert mf.parse_pyproject_toml(p) == []


def test_pom_property_cycle_stops() -> None:
    props = mf._pom_properties("<properties><a>${b}</a><b>${a}</b></properties>")
    assert set(props) == {"a", "b"}
    assert props["a"] in ("${a}", "${b}")
    assert mf._resolve_pom_version("${a}", {"a": "${b}", "b": "${a}"}) in (
        "${a}",
        "${b}",
    )
