# SPDX-License-Identifier: Apache-2.0
"""Tests for Phase 2 cross-repo correlate (manifests + config refs)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers_discovery import make_git_repo
from workgraph.db import Database, JobStore, Migrator
from workgraph.discovery.groups import RepoGroupStore, repo_key_for_path
from workgraph.graph import (
    EDGE_TYPE_CONFIG_REFERENCE,
    EDGE_TYPE_SHARED_DEPENDENCY,
    JOB_KIND_GRAPH_CORRELATE,
    CorrelateHandler,
    CrossRepoEdgeStore,
    correlate_coalesce_key,
    correlate_group,
    enqueue_correlate_for_repo,
)
from workgraph.graph.config_refs import find_config_references
from workgraph.graph.manifests import (
    find_terraform_provider_dependencies,
    parse_cargo_toml,
    parse_go_mod,
    parse_package_json,
    parse_pom_xml,
    parse_pyproject_toml,
    parse_repo_dependencies,
    shared_dependency_pairs,
)


def _db(tmp_path: Path) -> tuple[Database, RepoGroupStore, CrossRepoEdgeStore]:
    db = Database(tmp_path / "db.sqlite3")
    assert Migrator(db).migrate() >= 6
    return db, RepoGroupStore(db), CrossRepoEdgeStore(db)


def test_migration_creates_cross_repo_edges(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    assert Migrator(db).migrate() >= 6
    rows = db.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='cross_repo_edges'"
    )
    assert len(rows) == 1
    db.close()


def test_parse_pom_parent_and_deps(tmp_path: Path) -> None:
    pom = tmp_path / "pom.xml"
    pom.write_text(
        """<?xml version="1.0"?>
        <project>
          <parent>
            <groupId>org.springframework.boot</groupId>
            <artifactId>spring-boot-starter-parent</artifactId>
            <version>3.4.10</version>
          </parent>
          <properties>
            <guava.version>32.0.1-jre</guava.version>
          </properties>
          <dependencies>
            <dependency>
              <groupId>com.google.guava</groupId>
              <artifactId>guava</artifactId>
              <version>${guava.version}</version>
            </dependency>
            <dependency>
              <groupId>org.springframework.boot</groupId>
              <artifactId>spring-boot-starter-web</artifactId>
            </dependency>
          </dependencies>
        </project>
        """,
        encoding="utf-8",
    )
    deps = parse_pom_xml(pom)
    by = {d.coordinate: d for d in deps}
    assert by["org.springframework.boot:spring-boot-starter-parent"].version == "3.4.10"
    assert by["com.google.guava:guava"].version == "32.0.1-jre"
    assert by["org.springframework.boot:spring-boot-starter-web"].version == "(managed)"


def test_parse_package_json(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    path.write_text(
        json.dumps(
            {
                "dependencies": {"lodash": "^4.17.21"},
                "devDependencies": {"typescript": "5.0.0"},
            }
        ),
        encoding="utf-8",
    )
    deps = parse_package_json(path)
    by = {d.coordinate: d for d in deps}
    assert by["lodash"].version == "^4.17.21"
    assert by["typescript"].kind == "devDependencies"


def test_parse_pyproject_toml(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        """
        [project]
        name = "demo"
        dependencies = ["httpx>=0.27", "rich"]

        [project.optional-dependencies]
        dev = ["pytest>=8"]

        [tool.poetry.dependencies]
        python = "^3.12"
        requests = "2.31.0"
        """,
        encoding="utf-8",
    )
    deps = parse_pyproject_toml(path)
    coords = {d.coordinate for d in deps}
    assert "httpx" in coords
    assert "rich" in coords
    assert "pytest" in coords
    assert "requests" in coords
    assert "python" not in coords


def test_parse_go_mod(tmp_path: Path) -> None:
    path = tmp_path / "go.mod"
    path.write_text(
        """
        module example.com/demo

        require (
            github.com/foo/bar v1.2.3
            github.com/baz/qux v0.1.0
        )
        require github.com/solo/pkg v9.9.9
        """,
        encoding="utf-8",
    )
    deps = parse_go_mod(path)
    by = {d.coordinate: d.version for d in deps}
    assert by["github.com/foo/bar"] == "v1.2.3"
    assert by["github.com/solo/pkg"] == "v9.9.9"


def test_parse_cargo_toml_dependencies(tmp_path: Path) -> None:
    path = tmp_path / "Cargo.toml"
    path.write_text(
        """
        [package]
        name = "demo-crate"
        version = "0.1.0"

        [dependencies]
        serde = "1.0"
        tokio = { version = "1.37", features = ["full"] }
        local-helper = { path = "../local-helper" }

        [dev-dependencies]
        criterion = "0.5"

        [build-dependencies]
        cc = "1.0"
        """,
        encoding="utf-8",
    )
    deps = parse_cargo_toml(path)
    by = {(d.coordinate, d.kind): d for d in deps}
    assert by[("serde", "dependencies")].version == "1.0"
    assert by[("tokio", "dependencies")].version == "1.37"
    assert by[("local-helper", "dependencies")].version == "(unspecified)"
    assert by[("criterion", "dev-dependencies")].version == "0.5"
    assert by[("cc", "build-dependencies")].version == "1.0"
    coords = {d.coordinate for d in deps}
    assert "demo-crate" not in coords


def test_parse_terraform_required_providers(tmp_path: Path) -> None:
    tf_dir = tmp_path / "modules" / "networking"
    tf_dir.mkdir(parents=True)
    path = tf_dir / "versions.tf"
    path.write_text(
        """
        terraform {
          required_providers {
            aws = {
              source  = "hashicorp/aws"
              version = "~> 5.0"
            }
            random = {
              source = "hashicorp/random"
            }
          }
        }

        module "vpc" {
          source = "../modules/vpc"
          version = "1.2.3"
        }
        """,
        encoding="utf-8",
    )
    deps = find_terraform_provider_dependencies(tmp_path)
    by = {d.coordinate: d for d in deps}
    assert by["hashicorp/aws"].version == "~> 5.0"
    assert by["hashicorp/random"].version == "(unspecified)"
    assert all(d.kind == "required_providers" for d in deps)
    assert all(d.manifest_path == "modules/networking/versions.tf" for d in deps)
    # module blocks are explicitly out of scope for this slice
    assert all(d.coordinate != "../modules/vpc" for d in deps)
    assert len(deps) == 2


def test_config_reference_scans_dockerfile(tmp_path: Path) -> None:
    root = tmp_path / "campaign-dps"
    root.mkdir()
    dockerfile = root / "Dockerfile"
    dockerfile.write_text(
        "\n".join(
            [
                "# FROM binder as commented",
                "FROM binder:latest AS runtime",
                "ARG SERVICE=binderish",
                "COPY . /app",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder", "datasnack"],
    )
    dsts = sorted({h.dst_repo_name for h in hits})
    assert "binder" in dsts
    assert all(h.file_path == "Dockerfile" for h in hits)
    # binderish must not match binder (whole-token only)
    assert all(
        h.dst_repo_name != "binder" or "binderish" not in h.raw_line for h in hits
    )


def test_config_reference_exact_token_not_substring(tmp_path: Path) -> None:
    root = tmp_path / "campaign-dps"
    root.mkdir()
    props = root / "application.properties"
    props.write_text(
        "\n".join(
            [
                "# supported.clients=binder commented",
                "cable.configuration.gdc_stream.supported.clients=binder",
                "DATASNACK_APOLLO_URL=https://gw.example/apollo/datasnack",
                "name=binderish",
                "self=campaign-dps",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder", "datasnack"],
    )
    dsts = sorted({(h.dst_repo_name, h.key) for h in hits})
    assert ("binder", "cable.configuration.gdc_stream.supported.clients") in dsts
    assert ("datasnack", "DATASNACK_APOLLO_URL") in dsts
    assert not any(h.dst_repo_name == "campaign-dps" for h in hits)
    # binderish must not match binder (whole-token only)
    assert all("binderish" not in h.raw_line for h in hits)


def test_compose_service_image_depends_on_build_context(tmp_path: Path) -> None:
    root = tmp_path / "campaign-dps"
    root.mkdir()
    compose = root / "docker-compose.yml"
    compose.write_text(
        "\n".join(
            [
                "version: '3.8'",
                "services:",
                "  app:",
                "    image: myregistry/binder:latest",
                "    depends_on:",
                "      - datasnack",
                "  worker:",
                "    build:",
                "      context: ../binder",
                "      dockerfile: Dockerfile.worker",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder", "datasnack"],
    )
    by_key = {(h.dst_repo_name, h.key) for h in hits}
    assert ("binder", "services.app.image") in by_key
    assert ("datasnack", "services.app.depends_on") in by_key
    assert ("binder", "services.worker.build.context") in by_key


def test_compose_build_shorthand_string_form(tmp_path: Path) -> None:
    root = tmp_path / "campaign-dps"
    root.mkdir()
    compose = root / "docker-compose.yml"
    compose.write_text(
        "\n".join(["services:", "  app:", "    build: ../binder"]),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder"],
    )
    by_key = {(h.dst_repo_name, h.key) for h in hits}
    assert ("binder", "services.app.build.context") in by_key


def test_compose_negative_control_non_reference_fields_excluded(
    tmp_path: Path,
) -> None:
    """The fix that actually matters: a member name in `environment:` /
    `labels:` (not `image`/`depends_on`/`build.context`) must not hit —
    the old generic per-line scan would have matched these."""
    root = tmp_path / "campaign-dps"
    root.mkdir()
    compose = root / "docker-compose.yml"
    compose.write_text(
        "\n".join(
            [
                "services:",
                "  app:",
                "    environment:",
                "      - UPSTREAM_NAME=binder",
                "    labels:",
                "      - com.example.upstream=binder",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder"],
    )
    assert not any(h.dst_repo_name == "binder" for h in hits)


@pytest.mark.parametrize(
    ("filename", "is_compose"),
    [
        ("docker-compose.yml", True),
        ("compose.yaml", True),
        ("docker-compose.prod.yml", True),
        ("application.yml", False),
        ("Docker-compose-notes.yml", False),
    ],
)
def test_compose_filename_recognition(
    tmp_path: Path, filename: str, is_compose: bool
) -> None:
    root = tmp_path / "campaign-dps"
    root.mkdir()
    (root / filename).write_text(
        "\n".join(["services:", "  app:", "    image: binder:latest"]),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder"],
    )
    by_key = {(h.dst_repo_name, h.key) for h in hits}
    if is_compose:
        assert ("binder", "services.app.image") in by_key
    else:
        # Not recognized as compose -> stays on the generic per-line scan:
        # still hits (the token is there), but with the generic key, not
        # the compose-aware dotted path.
        assert ("binder", "services.app.image") not in by_key
        assert any(h.dst_repo_name == "binder" for h in hits)


def test_compose_depends_on_inline_flow_form(tmp_path: Path) -> None:
    """Investigation 034 Gap 1: `depends_on: [a, b]` on one line."""
    root = tmp_path / "campaign-dps"
    root.mkdir()
    compose = root / "docker-compose.yml"
    compose.write_text(
        "\n".join(
            [
                "services:",
                "  app:",
                "    image: app:latest",
                "    depends_on: [binder, datasnack]",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder", "datasnack"],
    )
    by_key = {(h.dst_repo_name, h.key) for h in hits}
    assert ("binder", "services.app.depends_on") in by_key
    assert ("datasnack", "services.app.depends_on") in by_key


def test_compose_depends_on_condition_mapping_form(tmp_path: Path) -> None:
    """Investigation 034 Gap 2: long condition-mapping `depends_on:` form.

    The real risk here is a spurious hit on the nested `condition:` line or
    its `service_healthy` value — assert their absence explicitly, not just
    that the real dependency name was found.
    """
    root = tmp_path / "campaign-dps"
    root.mkdir()
    compose = root / "docker-compose.yml"
    compose.write_text(
        "\n".join(
            [
                "services:",
                "  app:",
                "    image: app:latest",
                "    depends_on:",
                "      binder:",
                "        condition: service_healthy",
                "      datasnack:",
                "        condition: service_started",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder", "datasnack"],
    )
    by_key = {(h.dst_repo_name, h.key) for h in hits}
    assert ("binder", "services.app.depends_on") in by_key
    assert ("datasnack", "services.app.depends_on") in by_key
    # The actual risk: a spurious hit from the nested `condition:` key or its
    # `service_healthy`/`service_started` value, not just the real deps.
    assert not any(h.dst_repo_name == "condition" for h in hits)
    assert not any(
        h.dst_repo_name in ("service_healthy", "service_started") for h in hits
    )
    assert len(hits) == 2


def test_compose_depends_on_mixed_forms_no_state_leak(tmp_path: Path) -> None:
    """Block-list form on one service, inline form on another, same file —
    proves the fix doesn't leak indent/mode state between services."""
    root = tmp_path / "campaign-dps"
    root.mkdir()
    compose = root / "docker-compose.yml"
    compose.write_text(
        "\n".join(
            [
                "services:",
                "  app:",
                "    depends_on:",
                "      - binder",
                "  worker:",
                "    depends_on: [datasnack]",
            ]
        ),
        encoding="utf-8",
    )
    hits = find_config_references(
        root,
        repo_name="campaign-dps",
        member_names=["campaign-dps", "binder", "datasnack"],
    )
    by_key = {(h.dst_repo_name, h.key) for h in hits}
    assert ("binder", "services.app.depends_on") in by_key
    assert ("datasnack", "services.worker.depends_on") in by_key
    assert ("datasnack", "services.app.depends_on") not in by_key
    assert ("binder", "services.worker.depends_on") not in by_key


def _write_workflow(root: Path, content: str, name: str = "build.yml") -> None:
    wf = root / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / name).write_text(content, encoding="utf-8")


def test_workflow_investigation_043_fixture_no_false_positives(
    tmp_path: Path,
) -> None:
    """Investigation 043's exact real fixture: the 3 true positives (job-
    level reusable workflow, step-level composite action, checkout
    `repository:` override) survive; the 2 false positives the OLD generic
    per-line scan produced (`name:` description, `run:` shell script both
    merely mentioning `campaign-dps`) are gone."""
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                'name: "Build campaign-dps artifact"',
                "on: push",
                "jobs:",
                "  call-shared:",
                "    uses: acme/campaign-dps/.github/workflows/build.yml@main",
                "  composite-step:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - uses: acme/campaign-dps/actions/setup@v1",
                "      - uses: actions/checkout@v4",
                "        with:",
                "          repository: acme/campaign-dps",
                '      - run: echo "deploying campaign-dps now"',
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    by_key = {(h.key, h.dst_repo_name) for h in hits}
    assert by_key == {
        ("jobs.call-shared.uses", "campaign-dps"),
        ("jobs.composite-step.steps[0].uses", "campaign-dps"),
        ("jobs.composite-step.steps[1].with.repository", "campaign-dps"),
    }
    assert not any(h.key == "name" for h in hits), "name: description false positive"
    assert not any(h.key == "- run" or h.key == "run" for h in hits), (
        "run: shell script false positive"
    )
    assert len(hits) == 3


def test_workflow_pattern_a_job_level_reusable_workflow(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  call-shared:",
                "    uses: acme/campaign-dps/.github/workflows/x.yml@main",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert len(hits) == 1
    assert hits[0].key == "jobs.call-shared.uses"
    assert hits[0].dst_repo_name == "campaign-dps"


def test_workflow_pattern_b_step_level_action_ref(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  build:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - uses: acme/campaign-dps/actions/setup@v1",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert len(hits) == 1
    assert hits[0].key == "jobs.build.steps[0].uses"
    assert hits[0].dst_repo_name == "campaign-dps"
    # never also matches pattern A's reusable-workflow shape
    assert "jobs.build.uses" not in {h.key for h in hits}


def test_workflow_pattern_b_excludes_local_and_docker_forms(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  build:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - uses: ./campaign-dps-local-action",
                "      - uses: docker://campaign-dps/image:latest",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert hits == []


def test_workflow_pattern_c_checkout_repository_override(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  build:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - uses: actions/checkout@v4",
                "        with:",
                "          repository: acme/campaign-dps",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert len(hits) == 1
    assert hits[0].key == "jobs.build.steps[0].with.repository"
    assert hits[0].dst_repo_name == "campaign-dps"


def test_workflow_pattern_c_absent_repository_key_is_not_a_hit(
    tmp_path: Path,
) -> None:
    """GitHub's default checkout (no `repository:` key) checks out the
    current repo — absence must never be treated as a hit."""
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  build:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - uses: actions/checkout@v4",
                "      - run: echo hi",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert hits == []


def test_workflow_pattern_c_unrelated_action_repository_key_ignored(
    tmp_path: Path,
) -> None:
    """A `repository:` key nested under an unrelated (non-checkout) action's
    `with:` block is a different input entirely — must not be misread as a
    checkout override. Same-step scoping, not just a positive-case check."""
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  build:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - uses: acme/some-custom-action@v1",
                "        with:",
                "          repository: acme/campaign-dps",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert hits == []


def test_workflow_self_reference_excluded(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  build:",
                "    uses: acme/binder/.github/workflows/x.yml@main",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert hits == []


def test_workflow_multi_job_multi_step_indices(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_workflow(
        root,
        "\n".join(
            [
                "jobs:",
                "  a:",
                "    runs-on: ubuntu-latest",
                "    steps:",
                "      - name: checkout",
                "        uses: actions/checkout@v4",
                "      - uses: acme/campaign-dps/setup@v2",
                "  b:",
                "    uses: acme/campaign-dps/.github/workflows/y.yaml@v1",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    by_key = {h.key for h in hits}
    assert by_key == {"jobs.a.steps[1].uses", "jobs.b.uses"}


def test_workflow_file_outside_github_workflows_dir_uses_generic_scan(
    tmp_path: Path,
) -> None:
    """A `.yml` file that merely lives near `.github/` but isn't directly
    under `.github/workflows/` must not be routed through the field-aware
    parser (which would silently under-extract non-`jobs:` YAML) — it keeps
    the existing generic per-line scan."""
    root = tmp_path / "binder"
    root.mkdir()
    (root / ".github").mkdir()
    (root / ".github" / "other.yml").write_text(
        "note: campaign-dps\n", encoding="utf-8"
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert len(hits) == 1
    assert hits[0].key == "note"
    assert hits[0].dst_repo_name == "campaign-dps"


def test_correlate_workflow_reusable_call_edge(tmp_path: Path) -> None:
    """End-to-end: a job-level reusable-workflow `uses:` produces a real
    config_reference edge through a real `correlate_group` run, with the
    existing confidence=1.0 convention (matching every other config_reference
    source, per ADR-0020's 'already-declared reference, not inference')."""
    db, groups, edges = _db(tmp_path)
    groups.create("polyglot")
    alpha = make_git_repo(tmp_path / "alpha")
    beta = make_git_repo(tmp_path / "beta")

    _write_workflow(
        alpha.path,
        "\n".join(
            [
                "jobs:",
                "  call-shared:",
                "    uses: acme/beta/.github/workflows/build.yml@main",
            ]
        ),
    )

    groups.add_member("polyglot", repo_key_for_path(alpha.path))
    groups.add_member("polyglot", repo_key_for_path(beta.path))

    summary = correlate_group(groups, edges, "polyglot", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))

    refs = [e for e in rows if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
    matches = [
        e
        for e in refs
        if Path(e.src_repo_key).name == "alpha"
        and Path(e.dst_repo_key).name == "beta"
        and "jobs.call-shared.uses" in e.src_ref
    ]
    assert len(matches) == 1
    assert matches[0].confidence == 1.0
    db.close()


def _write_k8s_manifest(root: Path, content: str, name: str = "deploy.yaml") -> None:
    d = root / "k8s"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(content, encoding="utf-8")


def test_k8s_investigation_044_fixture_no_false_positives(tmp_path: Path) -> None:
    """Investigation 044's exact real fixture: the one true positive
    (`image:`) survives; the false positives the OLD generic per-line scan
    produced (`command:` shell-arg array, `value:` env-var text) are gone,
    and `configMapRef.name` (never a hit even under the old path, due to
    its `-config` naming suffix breaking exact-token equality) stays absent."""
    root = tmp_path / "binder"
    root.mkdir()
    _write_k8s_manifest(
        root,
        "\n".join(
            [
                "apiVersion: apps/v1",
                "kind: Deployment",
                "metadata:",
                "  name: binder-campaign-dps-sync",
                "  labels:",
                "    app: binder",
                "spec:",
                "  template:",
                "    spec:",
                "      containers:",
                "        - name: binder",
                "          image: registry.example.com/acme/campaign-dps:1.4.2",
                '          command: ["./run.sh", "--upstream=campaign-dps"]',
                "          env:",
                "            - name: UPSTREAM_SERVICE",
                '              value: "campaign-dps"',
                "          envFrom:",
                "            - configMapRef:",
                "                name: campaign-dps-config",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert len(hits) == 1
    assert hits[0].key == "containers[0].image"
    assert hits[0].dst_repo_name == "campaign-dps"
    assert not any(h.key == "command" for h in hits), "command: false positive"
    assert not any(h.key == "value" for h in hits), "value: false positive"


def test_k8s_init_containers_and_multi_container_index(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_k8s_manifest(
        root,
        "\n".join(
            [
                "kind: Deployment",
                "spec:",
                "  template:",
                "    spec:",
                "      initContainers:",
                "        - name: init",
                "          image: campaign-dps-init-tool:1.0",
                "      containers:",
                "        - name: sidecar",
                "          image: envoy:v1",
                "        - name: main",
                "          image: acme/campaign-dps:2.0",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    # initContainers[0]'s image ("campaign-dps-init-tool") does not exact-
    # token-match "campaign-dps" (hyphen-joined suffix) — same accepted
    # naming-convention limitation as configMapRef names, not a bug.
    assert len(hits) == 1
    assert hits[0].key == "containers[1].image"
    assert hits[0].dst_repo_name == "campaign-dps"


def test_k8s_multi_document_no_state_leak(tmp_path: Path) -> None:
    """`---`-separated multi-document files must reset all tracked state —
    a second document's own containers list must not inherit the first
    document's item index or list-tracking state."""
    root = tmp_path / "binder"
    root.mkdir()
    _write_k8s_manifest(
        root,
        "\n".join(
            [
                "kind: Deployment",
                "spec:",
                "  template:",
                "    spec:",
                "      containers:",
                "        - name: a",
                "          image: nginx:latest",
                "        - name: b",
                "          image: campaign-dps:1.0",
                "---",
                "kind: Deployment",
                "spec:",
                "  template:",
                "    spec:",
                "      containers:",
                "        - name: c",
                "          image: campaign-dps:2.0",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    by_key = {h.key for h in hits}
    assert by_key == {"containers[1].image", "containers[0].image"}, (
        "second document's container must reset to index 0, not continue at 2"
    )


def test_k8s_unrelated_file_with_coincidental_containers_key(
    tmp_path: Path,
) -> None:
    """Accepted misclassification (Investigation 044): a non-K8s YAML file
    that happens to define its own top-level `containers:` key is still
    routed to the new parser — asserted explicitly so a future session
    doesn't 'fix' this by accident — and produces zero hits since it has no
    `image:` field for the parser to match."""
    root = tmp_path / "binder"
    root.mkdir()
    _write_k8s_manifest(
        root,
        "\n".join(["containers:", "  note: campaign-dps"]),
        name="unrelated.yaml",
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert hits == []


def test_k8s_self_reference_excluded(tmp_path: Path) -> None:
    root = tmp_path / "binder"
    root.mkdir()
    _write_k8s_manifest(
        root,
        "\n".join(
            [
                "kind: Deployment",
                "spec:",
                "  template:",
                "    spec:",
                "      containers:",
                "        - name: binder",
                "          image: acme/binder:1.0",
            ]
        ),
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert hits == []


def test_k8s_non_manifest_yaml_file_uses_generic_scan(tmp_path: Path) -> None:
    """A `.yaml` file with no `containers:`/`initContainers:` key at all
    must keep using the existing generic per-line scan unchanged."""
    root = tmp_path / "binder"
    root.mkdir()
    (root / "application.yaml").write_text(
        "supported:\n  clients: campaign-dps\n", encoding="utf-8"
    )
    hits = find_config_references(
        root, repo_name="binder", member_names=["binder", "campaign-dps"]
    )
    assert len(hits) == 1
    assert hits[0].key == "clients"
    assert hits[0].dst_repo_name == "campaign-dps"


def test_correlate_k8s_manifest_image_edge(tmp_path: Path) -> None:
    """End-to-end: a container's `image:` field produces a real
    config_reference edge through a real `correlate_group` run, with the
    existing confidence=1.0 convention."""
    db, groups, edges = _db(tmp_path)
    groups.create("polyglot")
    alpha = make_git_repo(tmp_path / "alpha")
    beta = make_git_repo(tmp_path / "beta")

    _write_k8s_manifest(
        alpha.path,
        "\n".join(
            [
                "kind: Deployment",
                "spec:",
                "  template:",
                "    spec:",
                "      containers:",
                "        - name: app",
                "          image: acme/beta:1.0",
            ]
        ),
    )

    groups.add_member("polyglot", repo_key_for_path(alpha.path))
    groups.add_member("polyglot", repo_key_for_path(beta.path))

    summary = correlate_group(groups, edges, "polyglot", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))

    refs = [e for e in rows if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
    matches = [
        e
        for e in refs
        if Path(e.src_repo_key).name == "alpha"
        and Path(e.dst_repo_key).name == "beta"
        and "containers[0].image" in e.src_ref
    ]
    assert len(matches) == 1
    assert matches[0].confidence == 1.0
    db.close()


def test_shared_dependency_pairs_stable_order() -> None:
    from workgraph.graph.models import DeclaredDependency

    a = DeclaredDependency("guava", "1", "pom.xml", "dependency")
    b = DeclaredDependency("guava", "2", "pom.xml", "dependency")
    pairs = shared_dependency_pairs({"zebra": [a], "alpha": [b]})
    assert len(pairs) == 1
    assert pairs[0][0] == "alpha"
    assert pairs[0][1] == "zebra"


def test_one_bad_manifest_does_not_fail_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, groups, edges = _db(tmp_path)
    groups.create("g")
    good = make_git_repo(tmp_path / "good")
    bad = make_git_repo(tmp_path / "bad")
    (good.path / "pom.xml").write_text(
        """<project>
          <dependencies>
            <dependency>
              <groupId>com.example</groupId>
              <artifactId>shared</artifactId>
              <version>1.0</version>
            </dependency>
          </dependencies>
        </project>""",
        encoding="utf-8",
    )
    (bad.path / "pom.xml").write_text("<project>not-used</project>", encoding="utf-8")
    (bad.path / "Cargo.toml").write_text(
        "[package\nthis is not valid toml",
        encoding="utf-8",
    )
    (good.path / "application.properties").write_text(
        "client=bad\n", encoding="utf-8"
    )
    groups.add_member("g", repo_key_for_path(good.path))
    groups.add_member("g", repo_key_for_path(bad.path))

    real = parse_repo_dependencies

    def flaky(path: Path) -> list:
        if path.resolve() == bad.path.resolve():
            raise RuntimeError("corrupt pom")
        return real(path)

    monkeypatch.setattr("workgraph.graph.correlate.parse_repo_dependencies", flaky)
    summary = correlate_group(groups, edges, "g", codegraph_client=False)
    assert any("corrupt pom" in e for e in summary["errors"])  # type: ignore[operator]
    rows = edges.list_for_group(str(summary["group_id"]))
    assert any(e.edge_type == EDGE_TYPE_CONFIG_REFERENCE for e in rows)
    assert any(e.dst_ref == "bad" for e in rows)
    db.close()


def test_corrupt_cargo_toml_parser_does_not_fail_group(tmp_path: Path) -> None:
    """Corrupt Cargo.toml returns [] from the parser; group correlate continues."""
    db, groups, edges = _db(tmp_path)
    groups.create("g")
    good = make_git_repo(tmp_path / "good")
    bad = make_git_repo(tmp_path / "bad")
    cargo = """
    [package]
    name = "shared-lib"
    version = "0.1.0"

    [dependencies]
    serde = "1.0"
    """
    (good.path / "Cargo.toml").write_text(cargo, encoding="utf-8")
    (bad.path / "Cargo.toml").write_text(
        "[package\nthis is not valid toml",
        encoding="utf-8",
    )
    (good.path / "application.properties").write_text(
        "client=bad\n", encoding="utf-8"
    )
    groups.add_member("g", repo_key_for_path(good.path))
    groups.add_member("g", repo_key_for_path(bad.path))

    assert parse_repo_dependencies(bad.path) == []
    summary = correlate_group(groups, edges, "g", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))
    assert any(e.edge_type == EDGE_TYPE_CONFIG_REFERENCE for e in rows)
    assert any(e.dst_ref == "bad" for e in rows)
    db.close()


def test_correlate_fixture_group_matches_manual_map(tmp_path: Path) -> None:
    """Integration: miniature Campaign-shaped group must match parser audit."""
    db, groups, edges = _db(tmp_path)
    groups.create("campaign")
    dps = make_git_repo(tmp_path / "campaign-dps")
    binder = make_git_repo(tmp_path / "binder")
    snack = make_git_repo(tmp_path / "datasnack")

    shared_pom = """
    <project>
      <parent>
        <groupId>org.springframework.boot</groupId>
        <artifactId>spring-boot-starter-parent</artifactId>
        <version>3.4.10</version>
      </parent>
      <dependencies>
        <dependency>
          <groupId>com.google.guava</groupId>
          <artifactId>guava</artifactId>
          <version>32.0.1-jre</version>
        </dependency>
      </dependencies>
    </project>
    """
    (dps.path / "pom.xml").write_text(shared_pom, encoding="utf-8")
    (binder.path / "pom.xml").write_text(shared_pom, encoding="utf-8")
    cfg = dps.path / "src" / "main" / "resources" / "stream"
    cfg.mkdir(parents=True)
    (cfg / "application-stream-prod.properties").write_text(
        "cable.configuration.gdc_stream.supported.clients=binder\n",
        encoding="utf-8",
    )
    (dps.path / "src" / "main" / "resources" / "application.properties").write_text(
        "DATASNACK_APOLLO_URL=https://example/apollo/datasnack\n",
        encoding="utf-8",
    )

    for repo in (dps, binder, snack):
        groups.add_member("campaign", repo_key_for_path(repo.path))

    members = ["campaign-dps", "binder", "datasnack"]
    paths = {
        "campaign-dps": dps.path,
        "binder": binder.path,
        "datasnack": snack.path,
    }
    expected_shared = {
        (a, b, da.coordinate, da.version, db.version)
        for a, b, da, db in shared_dependency_pairs(
            {n: parse_repo_dependencies(p) for n, p in paths.items()}
        )
    }
    expected_refs = {
        (h.src_repo_name, h.dst_repo_name, h.file_path, h.line, h.key)
        for n in members
        for h in find_config_references(paths[n], repo_name=n, member_names=members)
    }

    summary = correlate_group(groups, edges, "campaign", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))

    got_shared = set()
    got_refs = set()
    for e in rows:
        src = Path(e.src_repo_key).name
        dst = Path(e.dst_repo_key).name
        if e.edge_type == EDGE_TYPE_SHARED_DEPENDENCY:
            # src_ref = coord@version, dst_ref = coord@version
            sc, sv = e.src_ref.rsplit("@", 1)
            _dc, dv = e.dst_ref.rsplit("@", 1)
            got_shared.add((src, dst, sc, sv, dv))
        elif e.edge_type == EDGE_TYPE_CONFIG_REFERENCE:
            file_path, line_s, key = e.src_ref.split(":", 2)
            got_refs.add((src, dst, file_path, int(line_s), key))

    assert got_shared == expected_shared
    assert got_refs == expected_refs
    assert any(
        r[0] == "campaign-dps" and r[1] == "binder" and "supported.clients" in r[4]
        for r in got_refs
    )
    assert any(r[0] == "campaign-dps" and r[1] == "datasnack" for r in got_refs)
    assert len(got_shared) == 2  # parent + guava
    db.close()


def test_handler_and_enqueue(tmp_path: Path) -> None:
    db, groups, edges = _db(tmp_path)
    jobs = JobStore(db)
    groups.create("campaign")
    a = make_git_repo(tmp_path / "a")
    b = make_git_repo(tmp_path / "b")
    (a.path / "package.json").write_text(
        '{"dependencies":{"lodash":"1.0.0"}}', encoding="utf-8"
    )
    (b.path / "package.json").write_text(
        '{"dependencies":{"lodash":"2.0.0"}}', encoding="utf-8"
    )
    groups.add_member("campaign", repo_key_for_path(a.path))
    groups.add_member("campaign", repo_key_for_path(b.path))
    group = groups.get_by_name("campaign")
    assert group is not None

    enqueued = enqueue_correlate_for_repo(
        jobs=jobs, groups=groups, repo_path=a.path
    )
    assert group.id in enqueued
    job = jobs.claim_next()
    assert job is not None
    assert job.kind == JOB_KIND_GRAPH_CORRELATE
    assert job.coalesce_key == correlate_coalesce_key(group.id)

    handler = CorrelateHandler(groups=groups, edges=edges)
    handler(job)
    rows = edges.list_for_group(group.id)
    assert any(e.edge_type == EDGE_TYPE_SHARED_DEPENDENCY for e in rows)
    db.close()


def test_correlate_cargo_terraform_dockerfile_edges(tmp_path: Path) -> None:
    """End-to-end: Cargo + Terraform shared_dependency + Dockerfile config_ref."""
    db, groups, edges = _db(tmp_path)
    groups.create("polyglot")
    alpha = make_git_repo(tmp_path / "alpha")
    beta = make_git_repo(tmp_path / "beta")

    cargo = """
    [package]
    name = "svc"
    version = "0.1.0"

    [dependencies]
    serde = "1.0"
    """
    (alpha.path / "Cargo.toml").write_text(cargo, encoding="utf-8")
    (beta.path / "Cargo.toml").write_text(cargo, encoding="utf-8")

    tf = """
    terraform {
      required_providers {
        aws = {
          source  = "hashicorp/aws"
          version = "~> 5.0"
        }
      }
    }
    """
    (alpha.path / "versions.tf").write_text(tf, encoding="utf-8")
    (beta.path / "versions.tf").write_text(tf, encoding="utf-8")

    (alpha.path / "Dockerfile").write_text("FROM beta:latest\n", encoding="utf-8")

    groups.add_member("polyglot", repo_key_for_path(alpha.path))
    groups.add_member("polyglot", repo_key_for_path(beta.path))

    summary = correlate_group(groups, edges, "polyglot", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))

    shared = [e for e in rows if e.edge_type == EDGE_TYPE_SHARED_DEPENDENCY]
    coords = {e.src_ref.rsplit("@", 1)[0] for e in shared}
    assert "serde" in coords
    assert "hashicorp/aws" in coords
    assert len(shared) >= 2

    refs = [e for e in rows if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
    assert any(
        Path(e.src_repo_key).name == "alpha"
        and Path(e.dst_repo_key).name == "beta"
        and e.src_ref.startswith("Dockerfile:")
        for e in refs
    )
    db.close()


def test_correlate_compose_depends_on_edge(tmp_path: Path) -> None:
    """End-to-end: compose `depends_on:` produces a real config_reference edge
    with the compose-aware dotted key, through a real `correlate_group` run."""
    db, groups, edges = _db(tmp_path)
    groups.create("polyglot")
    alpha = make_git_repo(tmp_path / "alpha")
    beta = make_git_repo(tmp_path / "beta")

    (alpha.path / "docker-compose.yml").write_text(
        "\n".join(
            [
                "services:",
                "  app:",
                "    image: alpha:latest",
                "    depends_on:",
                "      - beta",
            ]
        ),
        encoding="utf-8",
    )

    groups.add_member("polyglot", repo_key_for_path(alpha.path))
    groups.add_member("polyglot", repo_key_for_path(beta.path))

    summary = correlate_group(groups, edges, "polyglot", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))

    refs = [e for e in rows if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
    assert any(
        Path(e.src_repo_key).name == "alpha"
        and Path(e.dst_repo_key).name == "beta"
        and e.src_ref.startswith("docker-compose.yml:")
        and "services.app.depends_on" in e.src_ref
        for e in refs
    )
    db.close()


def test_correlate_compose_depends_on_inline_form_edge(tmp_path: Path) -> None:
    """End-to-end: inline/flow-form `depends_on: [a, b]` (Investigation 034
    Gap 1) produces a real config_reference edge, same as block-list form."""
    db, groups, edges = _db(tmp_path)
    groups.create("polyglot")
    alpha = make_git_repo(tmp_path / "alpha")
    beta = make_git_repo(tmp_path / "beta")

    (alpha.path / "docker-compose.yml").write_text(
        "\n".join(
            [
                "services:",
                "  app:",
                "    image: alpha:latest",
                "    depends_on: [beta]",
            ]
        ),
        encoding="utf-8",
    )

    groups.add_member("polyglot", repo_key_for_path(alpha.path))
    groups.add_member("polyglot", repo_key_for_path(beta.path))

    summary = correlate_group(groups, edges, "polyglot", codegraph_client=False)
    assert summary["errors"] == []
    rows = edges.list_for_group(str(summary["group_id"]))

    refs = [e for e in rows if e.edge_type == EDGE_TYPE_CONFIG_REFERENCE]
    assert any(
        Path(e.src_repo_key).name == "alpha"
        and Path(e.dst_repo_key).name == "beta"
        and e.src_ref.startswith("docker-compose.yml:")
        and "services.app.depends_on" in e.src_ref
        for e in refs
    )
    db.close()
