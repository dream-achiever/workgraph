# SPDX-License-Identifier: Apache-2.0
"""Tests for configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from workgraph.config import (
    ConfigError,
    ConfigManager,
    config_from_mapping,
    default_user_config_path,
    effective_discovery_roots,
    expand_config_path,
    expand_config_string,
)
from workgraph.platform import PosixPlatform


def test_defaults() -> None:
    cfg = ConfigManager().load_defaults()
    assert cfg.schema_version == 1
    assert cfg.workers.max_workers == 2
    assert cfg.discovery.roots == ()
    assert effective_discovery_roots(cfg.discovery.roots) == (Path.home(),)
    assert "Library" in cfg.discovery.exclude
    assert "node_modules" in cfg.discovery.exclude
    assert cfg.discovery.rescan_seconds == 300.0
    # ADR-0033: on by default, ~90-day retention.
    assert cfg.stats.enabled is True
    assert cfg.stats.retention_days == 90


def test_stats_parsed_from_mapping() -> None:
    cfg = config_from_mapping({"stats": {"enabled": False, "retention_days": 30}})
    assert cfg.stats.enabled is False
    assert cfg.stats.retention_days == 30


def test_stats_invalid_enabled_type_errors() -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"stats": {"enabled": "yes"}})


def test_stats_non_positive_retention_days_errors() -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"stats": {"retention_days": 0}})


def test_self_update_source_defaults_to_none() -> None:
    cfg = ConfigManager().load_defaults()
    assert cfg.self_update_source is None


def test_self_update_source_parsed_from_mapping() -> None:
    cfg = config_from_mapping(
        {"self_update_source": "git+ssh://git@github.com/o/r.git"}
    )
    assert cfg.self_update_source == "git+ssh://git@github.com/o/r.git"


def test_self_update_source_empty_string_errors() -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"self_update_source": ""})


def test_self_update_source_non_string_errors() -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"self_update_source": 123})


def test_discovery_explicit_roots_replace_home_default() -> None:
    cfg = config_from_mapping(
        {
            "schema_version": 1,
            "discovery": {"roots": ["~/src", "~/work"]},
        }
    )
    assert cfg.discovery.roots == (
        Path("~/src").expanduser(),
        Path("~/work").expanduser(),
    )
    assert effective_discovery_roots(cfg.discovery.roots) == cfg.discovery.roots


def test_discovery_exclude_merges_defaults() -> None:
    cfg = config_from_mapping(
        {
            "schema_version": 1,
            "discovery": {"exclude": ["my-scratch"]},
        }
    )
    assert "my-scratch" in cfg.discovery.exclude
    assert "Library" in cfg.discovery.exclude
    assert cfg.discovery.exclude.index("Library") < cfg.discovery.exclude.index(
        "my-scratch"
    )


def test_load_toml_file(tmp_path: Path) -> None:
    path = tmp_path / "workgraph.toml"
    path.write_text(
        """
schema_version = 1
data_dir = "~/data"

[logging]
level = "DEBUG"
json = true

[workers]
max_workers = 4

[discovery]
roots = ["~/src"]
debounce_ms = 1500
max_depth = 4

[tools.codegraph]
binary = "~/bin/codegraph"
timeout_seconds = 120.0

[tools.graphify]
binary = "~/bin/graphify"
timeout_seconds = 300.0

[[plugins]]
name = "graphify"
command = ["graphify", "update"]
enabled = true
""",
        encoding="utf-8",
    )
    cfg = ConfigManager().load_file(path)
    assert cfg.logging.level == "DEBUG"
    assert cfg.logging.json is True
    assert cfg.workers.max_workers == 4
    assert cfg.discovery.debounce_ms == 1500
    assert cfg.discovery.max_depth == 4
    assert cfg.tools.codegraph.timeout_seconds == 120.0
    assert cfg.tools.codegraph.binary == Path("~/bin/codegraph").expanduser()
    assert cfg.tools.graphify.timeout_seconds == 300.0
    assert cfg.tools.graphify.binary == Path("~/bin/graphify").expanduser()
    assert cfg.plugins[0].name == "graphify"
    assert cfg.plugins[0].command == ("graphify", "update")


def test_env_overrides(tmp_path: Path) -> None:
    cfg = ConfigManager().load_defaults(
        env={
            "workgraph_LOG_LEVEL": "WARNING",
            "workgraph_LOG_JSON": "true",
            "workgraph_MAX_WORKERS": "8",
            "WORKGRAPH_DATA_DIR": str(tmp_path / "x"),
            "workgraph_CODEGRAPH_BINARY": str(tmp_path / "cg"),
            "workgraph_CODEGRAPH_TIMEOUT": "90",
            "workgraph_GRAPHIFY_BINARY": str(tmp_path / "gy"),
            "workgraph_GRAPHIFY_TIMEOUT": "180",
        }
    )
    assert cfg.logging.level == "WARNING"
    assert cfg.logging.json is True
    assert cfg.workers.max_workers == 8
    assert cfg.data_dir == tmp_path / "x"
    assert cfg.tools.codegraph.binary == tmp_path / "cg"
    assert cfg.tools.codegraph.timeout_seconds == 90.0
    assert cfg.tools.graphify.binary == tmp_path / "gy"
    assert cfg.tools.graphify.timeout_seconds == 180.0


def test_invalid_schema() -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"schema_version": 99})


def test_invalid_plugin() -> None:
    with pytest.raises(ConfigError):
        config_from_mapping({"plugins": [{"name": "x"}]})


def test_expand_workspace_folder_from_env() -> None:
    out = expand_config_string(
        "${workspaceFolder}/.workgraph-data",
        env={"WORKGRAPH_WORKSPACE": "/repos/workgraph"},
    )
    assert out == "/repos/workgraph/.workgraph-data"


def test_expand_workspace_folder_falls_back_to_config_dir(tmp_path: Path) -> None:
    out = expand_config_string(
        "${workspaceFolder}/src",
        base_dir=tmp_path,
        env={},
    )
    assert out == f"{tmp_path}/src"


def test_expand_config_dir(tmp_path: Path) -> None:
    assert expand_config_string("${configDir}", base_dir=tmp_path) == str(tmp_path)


def test_expand_env_placeholder() -> None:
    assert expand_config_string("${env:MY_ROOT}/x", env={"MY_ROOT": "/opt"}) == "/opt/x"


def test_expand_unknown_placeholder_errors() -> None:
    with pytest.raises(ConfigError, match="Unknown config placeholder"):
        expand_config_string("${nope}")


def test_expand_workspace_folder_unset_errors() -> None:
    with pytest.raises(ConfigError, match="WORKGRAPH_WORKSPACE"):
        expand_config_string("${workspaceFolder}", env={})


def test_load_file_resolves_relative_paths_against_config_dir(tmp_path: Path) -> None:
    path = tmp_path / "proj" / ".workgraph.toml"
    path.parent.mkdir()
    path.write_text(
        """
schema_version = 1
data_dir = "./.workgraph-data"

[discovery]
roots = ["."]

[tools.codegraph]
binary = "./bin/codegraph"
""",
        encoding="utf-8",
    )
    cfg = ConfigManager().load_file(path)
    assert cfg.data_dir == (tmp_path / "proj" / ".workgraph-data").resolve()
    assert cfg.discovery.roots == ((tmp_path / "proj").resolve(),)
    assert (
        cfg.tools.codegraph.binary
        == (tmp_path / "proj" / "bin" / "codegraph").resolve()
    )


def test_load_file_expands_workspace_folder(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    path = workspace / ".workgraph.toml"
    path.write_text(
        """
schema_version = 1
data_dir = "${workspaceFolder}/.workgraph-data"

[discovery]
roots = ["${workspaceFolder}"]
""",
        encoding="utf-8",
    )
    cfg = ConfigManager().load_file(
        path,
        env={"WORKGRAPH_WORKSPACE": str(workspace)},
    )
    assert cfg.data_dir == (workspace / ".workgraph-data").resolve()
    assert cfg.discovery.roots == (workspace.resolve(),)


def test_expand_config_path_without_base_keeps_relative() -> None:
    assert expand_config_path("./data") == Path("./data")


def test_default_user_config_path_reuses_platform_data_dir(tmp_path: Path) -> None:
    """ADR-0009: user config lives beside data_dir, same platform convention."""
    home = tmp_path / "home"
    plat = PosixPlatform("darwin", env={"HOME": str(home)})
    expected = plat.default_paths().data_dir / "user_config.toml"
    assert default_user_config_path(plat) == expected


def test_load_layered_with_no_files_matches_defaults(tmp_path: Path) -> None:
    """Absent user config must not error — chain degrades to defaults."""
    missing_user = tmp_path / "does-not-exist" / "user_config.toml"
    cfg = ConfigManager().load_layered(project_path=None, user_config_path=missing_user)
    assert cfg == ConfigManager().load_defaults()


def test_load_layered_user_config_applies_when_project_config_absent(
    tmp_path: Path,
) -> None:
    user_config = tmp_path / "user_config.toml"
    user_config.write_text(
        'schema_version = 1\n[logging]\nlevel = "DEBUG"\n', encoding="utf-8"
    )
    cfg = ConfigManager().load_layered(project_path=None, user_config_path=user_config)
    assert cfg.logging.level == "DEBUG"


def test_load_layered_project_config_overrides_user_config(tmp_path: Path) -> None:
    """Higher-precedence project config wins over user config on the same key."""
    user_config = tmp_path / "user_config.toml"
    user_config.write_text(
        'schema_version = 1\n[logging]\nlevel = "DEBUG"\n', encoding="utf-8"
    )
    project_config = tmp_path / "project.toml"
    project_config.write_text(
        'schema_version = 1\n[logging]\nlevel = "WARNING"\n', encoding="utf-8"
    )
    cfg = ConfigManager().load_layered(
        project_path=project_config, user_config_path=user_config
    )
    assert cfg.logging.level == "WARNING"


def test_load_layered_merges_per_key_not_whole_file(tmp_path: Path) -> None:
    """Project config overriding one key must not erase a sibling key the
    user config set and the project config never mentions — proves a real
    per-key merge, not "whichever file loaded last wins entirely"."""
    user_config = tmp_path / "user_config.toml"
    user_config.write_text(
        "schema_version = 1\n"
        '[logging]\nlevel = "DEBUG"\n'
        "[workers]\nmax_workers = 5\n",
        encoding="utf-8",
    )
    project_config = tmp_path / "project.toml"
    project_config.write_text(
        'schema_version = 1\n[logging]\nlevel = "WARNING"\n', encoding="utf-8"
    )
    cfg = ConfigManager().load_layered(
        project_path=project_config, user_config_path=user_config
    )
    assert cfg.logging.level == "WARNING"  # project wins on the key it sets
    assert cfg.workers.max_workers == 5  # inherited from user config untouched


def test_load_layered_env_overrides_project_config(tmp_path: Path) -> None:
    project_config = tmp_path / "project.toml"
    project_config.write_text(
        'schema_version = 1\n[logging]\nlevel = "WARNING"\n', encoding="utf-8"
    )
    cfg = ConfigManager().load_layered(
        project_path=project_config,
        user_config_path=tmp_path / "no-user-config.toml",
        env={"workgraph_LOG_LEVEL": "ERROR"},
    )
    assert cfg.logging.level == "ERROR"
