# SPDX-License-Identifier: Apache-2.0
"""``workgraph.config``: placeholder expansion, every validation error of
the TOML mapping, env overrides and the layered loader."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from workgraph.config import (
    AppConfig,
    ConfigError,
    ConfigManager,
    SyncConfig,
    apply_env_overrides,
    config_from_mapping,
    effective_discovery_roots,
    expand_config_path,
    expand_config_string,
)

NOENV: dict[str, str] = {}


def test_placeholders(tmp_path: Path) -> None:
    env = {"WORKGRAPH_WORKSPACE": " ", "CURSOR_WORKSPACE": "/ws", "X": "1"}
    assert expand_config_string("${workspaceFolder}/a", env=env) == "/ws/a"
    assert expand_config_string("${workspaceFolder}", base_dir=tmp_path, env=NOENV) == (
        str(tmp_path)
    )
    with pytest.raises(ConfigError, match="workspaceFolder} is unset"):
        expand_config_string("${workspaceFolder}", env=NOENV)
    assert expand_config_string("${configDir}", base_dir=tmp_path, env=NOENV) == str(
        tmp_path
    )
    with pytest.raises(ConfigError, match="requires loading configuration"):
        expand_config_string("${configDir}", env=NOENV)
    assert expand_config_string("${env:X}", env=env) == "1"
    with pytest.raises(ConfigError, match="requires a variable name"):
        expand_config_string("${env:}", env=env)
    with pytest.raises(ConfigError, match="is not set"):
        expand_config_string("${env:NOPE}", env=env)
    with pytest.raises(ConfigError, match="Unknown config placeholder"):
        expand_config_string("${what}", env=env)
    assert (
        expand_config_path("rel", base_dir=tmp_path, env=NOENV)
        == (tmp_path / "rel").resolve()
    )
    assert expand_config_path("rel", env=NOENV) == Path("rel")


def test_discovery_roots_and_sync_timeouts(tmp_path: Path) -> None:
    assert effective_discovery_roots((tmp_path,)) == (tmp_path,)
    assert effective_discovery_roots(()) == (Path.home(),)
    sync = SyncConfig(repo_timeouts=((tmp_path, 5.0), (tmp_path / "a", 9.0)))
    assert sync.timeout_for(tmp_path / "a" / "b") == 9.0
    assert sync.timeout_for(tmp_path / "z") == 5.0
    assert sync.timeout_for(Path("/elsewhere")) is None


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"schema_version": 2}, "Unsupported schema_version"),
        ({"logging": 1}, "logging must be a table"),
        ({"workers": 1}, "workers must be a table"),
        ({"workers": {"max_workers": 0}}, "max_workers must be >= 1"),
        ({"scheduler": 1}, "scheduler must be a table"),
        ({"scheduler": {"tick_seconds": 0}}, "tick_seconds must be > 0"),
        ({"stats": 1}, "stats must be a table"),
        ({"stats": {"retention_days": 0}}, "retention_days must be > 0"),
        ({"stats": {"enabled": "yes"}}, "stats.enabled must be a boolean"),
        ({"plugins": {}}, "plugins must be an array"),
        ({"plugins": [1]}, "each plugins entry must be a table"),
        ({"plugins": [{"name": ""}]}, "plugin.name must be"),
        ({"plugins": [{"name": "p", "command": [1]}]}, "command must be a string"),
        (
            {"plugins": [{"name": "p", "command": "x", "enabled": "no"}]},
            "enabled must be a boolean",
        ),
        ({"self_update_source": ""}, "self_update_source must be"),
        ({"tools": 1}, "tools must be a table"),
        ({"tools": {"codegraph": 1}}, "tools.codegraph must be a table"),
        ({"tools": {"graphify": {"binary": ""}}}, "binary must be a non-empty"),
        (
            {"tools": {"codegraph": {"timeout_seconds": 0}}},
            "timeout_seconds must be > 0",
        ),
        ({"sync": 1}, "sync must be a table"),
        ({"sync": {"repo_timeouts": []}}, "repo_timeouts must be a table"),
        ({"sync": {"repo_timeouts": {"/a": True}}}, "must be a number"),
        ({"sync": {"repo_timeouts": {"/a": 0}}}, "must be > 0"),
        ({"discovery": 1}, "discovery must be a table"),
        ({"discovery": {"roots": "x"}}, "roots must be an array"),
        ({"discovery": {"exclude": [1]}}, "exclude must be an array"),
        ({"discovery": {"max_depth": -1}}, "max_depth must be >= 0"),
        ({"discovery": {"debounce_ms": -1}}, "debounce_ms must be >= 0"),
        ({"discovery": {"rescan_seconds": 0}}, "rescan_seconds must be > 0"),
    ],
)
def test_config_from_mapping_rejects(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        config_from_mapping(data, env=NOENV)


def test_config_from_mapping_full(tmp_path: Path) -> None:
    cfg = config_from_mapping(
        {
            "data_dir": "data",
            "logging": {"level": "DEBUG", "json": True},
            "workers": {"max_workers": 3},
            "scheduler": {"tick_seconds": 0.5},
            "stats": {"enabled": False, "retention_days": 7},
            "plugins": [
                {"name": "a", "command": "run-a"},
                {"name": "b", "command": ["run", "b"], "enabled": False},
            ],
            "tools": {
                "codegraph": {"binary": "bin/cg", "timeout_seconds": 5},
                "graphify": None,
            },
            "sync": {"repo_timeouts": {"repos": 30}},
            "discovery": {"roots": ["${configDir}/src"], "exclude": ["node_modules"]},
            "self_update_source": "git+https://example.invalid/wg",
        },
        base_dir=tmp_path,
        env=NOENV,
    )
    assert cfg.data_dir == (tmp_path / "data").resolve()
    assert cfg.logging.level == "DEBUG" and cfg.logging.json is True
    assert cfg.workers.max_workers == 3 and cfg.scheduler.tick_seconds == 0.5
    assert cfg.stats.enabled is False and cfg.stats.retention_days == 7
    assert [p.command for p in cfg.plugins] == [("run-a",), ("run", "b")]
    assert cfg.plugins[1].enabled is False
    assert cfg.tools.codegraph.binary == (tmp_path / "bin/cg").resolve()
    assert cfg.tools.codegraph.timeout_seconds == 5.0
    assert cfg.sync.repo_timeouts == (((tmp_path / "repos").resolve(), 30.0),)
    assert cfg.discovery.roots == ((tmp_path / "src").resolve(),)
    assert "node_modules" in cfg.discovery.exclude
    assert cfg.self_update_source == "git+https://example.invalid/wg"

    empty = config_from_mapping(
        {"tools": None, "sync": None, "discovery": None}, env=NOENV
    )
    assert empty.tools.codegraph.binary is None and empty.sync.repo_timeouts == ()


def test_env_overrides() -> None:
    env = {
        "workgraph_LOG_LEVEL": "WARNING",
        "workgraph_LOG_JSON": "yes",
        "workgraph_MAX_WORKERS": "4",
        "WORKGRAPH_DATA_DIR": "~/wgdata",
        "workgraph_CODEGRAPH_BINARY": "/opt/cg",
        "workgraph_CODEGRAPH_TIMEOUT": "7",
        "workgraph_GRAPHIFY_BINARY": "/opt/gf",
        "workgraph_GRAPHIFY_TIMEOUT": "8",
    }
    cfg = apply_env_overrides(AppConfig(), env=env)
    assert cfg.logging.level == "WARNING" and cfg.logging.json is True
    assert cfg.workers.max_workers == 4
    assert cfg.data_dir == Path("~/wgdata").expanduser()
    assert cfg.tools.codegraph.binary == Path("/opt/cg")
    assert cfg.tools.codegraph.timeout_seconds == 7.0
    assert cfg.tools.graphify.binary == Path("/opt/gf")
    assert cfg.tools.graphify.timeout_seconds == 8.0
    off = apply_env_overrides(AppConfig(), env={"workgraph_LOG_JSON": "off"})
    assert off.logging.json is False

    for key in ("workgraph_CODEGRAPH_TIMEOUT", "workgraph_GRAPHIFY_TIMEOUT"):
        with pytest.raises(ConfigError, match=f"{key} must be > 0"):
            apply_env_overrides(AppConfig(), env={key: "0"})
    with pytest.raises(ConfigError, match="Invalid boolean"):
        apply_env_overrides(AppConfig(), env={"workgraph_LOG_JSON": "maybe"})


def test_manager_file_defaults_and_layers(tmp_path: Path) -> None:
    mgr = ConfigManager()
    assert mgr.config == AppConfig()
    f = tmp_path / "wg.toml"
    f.write_text('[workers]\nmax_workers = 5\n[logging]\nlevel = "DEBUG"\n')
    cfg = mgr.load_file(f, env=NOENV)
    assert cfg.workers.max_workers == 5 and mgr.config is cfg
    assert (
        mgr.load_defaults(env={"workgraph_MAX_WORKERS": "2"}).workers.max_workers == 2
    )

    user = tmp_path / "user.toml"
    user.write_text(
        '[logging]\nlevel = "INFO"\njson = true\n[workers]\nmax_workers = 3\n'
    )
    project = tmp_path / "proj" / "wg.toml"
    project.parent.mkdir()
    project.write_text('data_dir = "d"\n[logging]\nlevel = "ERROR"\n')
    cfg = mgr.load_layered(project_path=project, user_config_path=user, env=NOENV)
    assert cfg.logging.level == "ERROR" and cfg.logging.json is True
    assert cfg.workers.max_workers == 3
    assert cfg.data_dir == (project.parent / "d").resolve()

    none = mgr.load_layered(
        project_path=tmp_path / "missing.toml",
        user_config_path=tmp_path / "missing-user.toml",
        env=NOENV,
    )
    assert none == AppConfig()


def test_default_user_config_path(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from workgraph.config import USER_CONFIG_FILENAME, default_user_config_path

    plat = SimpleNamespace(default_paths=lambda: SimpleNamespace(data_dir=tmp_path))
    assert default_user_config_path(plat) == tmp_path / USER_CONFIG_FILENAME  # type: ignore[arg-type]
