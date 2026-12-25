# SPDX-License-Identifier: Apache-2.0
"""Application configuration models and loader."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from workgraph.platform import Platform, get_platform

# Cursor/VS Code-style placeholders in TOML path strings.
# ``${workspaceFolder}`` resolves from WORKGRAPH_WORKSPACE (or siblings), else
# the config file directory when loading from disk.
_CONFIG_PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")
_WORKSPACE_ENV_KEYS = (
    "WORKGRAPH_WORKSPACE",
    "CURSOR_WORKSPACE",
    "workspaceFolder",
)


class ConfigError(ValueError):
    """Invalid or unsupported configuration."""


# Per-user config file (ADR-0009's five-tier precedence, completed
# 2026-08-07): lives at the same platform-appropriate data directory
# already used for data_dir resolution (:func:`workgraph.framework.
# resolve_data_dir`, :class:`~workgraph.platform.PlatformPaths`), reusing
# that convention rather than inventing a second one. A distinct filename
# from ``daemon.py``'s ``DAEMON_CONFIG_FILENAME`` ("config.toml") is
# deliberate: that file is the daemon's own already-decided, already-tested
# config (ad-hoc ``workgraph watch`` intentionally does not read it — see
# ``daemon.py``'s module docstring), a different, pre-existing contract
# this task must not silently change. This file is new and additive: it is
# absent on every real machine today, so no existing install's behavior
# changes until a user deliberately creates one.
USER_CONFIG_FILENAME = "user_config.toml"


def default_user_config_path(platform: Platform | None = None) -> Path:
    """Per-user config file: ``<platform data_dir>/user_config.toml``."""
    plat = platform or get_platform()
    return plat.default_paths().data_dir / USER_CONFIG_FILENAME


def _deep_merge_mapping(
    base: Mapping[str, Any], override: Mapping[str, Any]
) -> dict[str, Any]:
    """Recursively merge ``override`` onto ``base``; ``override`` wins per-key.

    Nested tables merge key-by-key (so an unset table in the higher-precedence
    source doesn't erase sibling keys set only in the lower-precedence one).
    Non-table values (including lists, e.g. ``discovery.roots``) are replaced
    wholesale, matching this module's existing "no merge, explicit replace"
    convention for list-typed fields.
    """
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            merged[key] = _deep_merge_mapping(existing, value)
        else:
            merged[key] = value
    return merged


def expand_config_string(
    raw: str,
    *,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Expand ``${workspaceFolder}``, ``${configDir}``, and ``${env:NAME}``.

    Unknown placeholders raise :class:`ConfigError`. Strings without ``${…}``
    are returned unchanged (callers still apply ``expanduser`` / path resolve).
    """
    environ = os.environ if env is None else env

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key == "workspaceFolder":
            for name in _WORKSPACE_ENV_KEYS:
                value = environ.get(name, "").strip()
                if value:
                    return value
            if base_dir is not None:
                return str(base_dir)
            raise ConfigError(
                "${workspaceFolder} is unset; set WORKGRAPH_WORKSPACE "
                "or load a config file (falls back to ${configDir})"
            )
        if key == "configDir":
            if base_dir is None:
                raise ConfigError(
                    "${configDir} requires loading configuration from a file"
                )
            return str(base_dir)
        if key.startswith("env:"):
            var = key[4:]
            if not var:
                raise ConfigError("${env:} requires a variable name")
            if var not in environ:
                raise ConfigError(f"${{env:{var}}} is not set")
            return environ[var]
        raise ConfigError(f"Unknown config placeholder: ${{{key}}}")

    return _CONFIG_PLACEHOLDER.sub(_replace, raw)


def expand_config_path(
    raw: str,
    *,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Expand placeholders, ``~``, and resolve relatives against ``base_dir``.

    When ``base_dir`` is set (file load), relative paths are anchored to the
    config file's directory so MCP/cwd do not change meaning. Without
    ``base_dir``, relatives stay unresolved (process CWD when later used).
    """
    expanded = expand_config_string(raw, base_dir=base_dir, env=env)
    path = Path(expanded).expanduser()
    if not path.is_absolute() and base_dir is not None:
        return (base_dir / path).resolve()
    return path


@dataclass(frozen=True, slots=True)
class PluginConfig:
    """Declarative plugin entry from config."""

    name: str
    command: tuple[str, ...]
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class WorkerConfig:
    """Worker pool settings."""

    max_workers: int = 2


@dataclass(frozen=True, slots=True)
class SchedulerConfig:
    """Scheduler loop settings."""

    tick_seconds: float = 1.0


# Directory basenames skipped during home-scale discovery walks.
# ``Library`` is macOS system/app-support; do not scan it by default.
DEFAULT_DISCOVERY_EXCLUDE: tuple[str, ...] = (
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    "vendor",
    ".tox",
    ".cache",
    ".npm",
    ".cargo",
    ".rustup",
    ".gem",
    ".docker",
    ".Trash",
    "Library",
    # Tooling trees under $HOME that are git checkouts but not user projects.
    ".cursor",
    ".nvm",
)


def effective_discovery_roots(roots: tuple[Path, ...]) -> tuple[Path, ...]:
    """Resolve scan roots: empty means the user's home directory."""
    if roots:
        return roots
    return (Path.home(),)


def merge_discovery_exclude(
    extra: tuple[str, ...] | list[str] = (),
) -> tuple[str, ...]:
    """Defaults first, then any extra patterns (deduped, order preserved)."""
    seen: set[str] = set()
    out: list[str] = []
    for pattern in (*DEFAULT_DISCOVERY_EXCLUDE, *extra):
        if pattern in seen:
            continue
        seen.add(pattern)
        out.append(pattern)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class DiscoveryConfig:
    """Repository discovery and FS change-detection settings.

    Empty ``roots`` means scan ``$HOME`` (see :func:`effective_discovery_roots`).
    Explicit ``roots`` in config replace that default entirely (no merge).
    """

    roots: tuple[Path, ...] = ()
    exclude: tuple[str, ...] = field(default_factory=merge_discovery_exclude)
    max_depth: int = 6
    debounce_ms: int = 2000
    # Full re-walk of roots on this interval. At $HOME scale, prefer minutes
    # over a 60s default — FS watches cover live changes between rescans.
    rescan_seconds: float = 300.0


@dataclass(frozen=True, slots=True)
class LoggingConfig:
    """Logging settings."""

    level: str = "INFO"
    json: bool = False


@dataclass(frozen=True, slots=True)
class StatsConfig:
    """Local-only tool-call logging settings (ADR-0033).

    On by default: the logged fields exclude query/response content and are
    never transmitted, so there is no "did we look" reason to default this
    off — an opt-out default here would leave most installs with nothing to
    report on. ``retention_days`` bounds `tool_call_log` growth (opportunistic
    time-based prune, not unbounded).
    """

    enabled: bool = True
    retention_days: int = 90


@dataclass(frozen=True, slots=True)
class ToolConfig:
    """Settings for an external CLI tool invoked by a first-party plugin."""

    binary: Path | None = None
    timeout_seconds: float = 600.0


@dataclass(frozen=True, slots=True)
class ToolsConfig:
    """Per-tool binary path overrides and timeouts."""

    codegraph: ToolConfig = field(default_factory=ToolConfig)
    graphify: ToolConfig = field(default_factory=ToolConfig)


@dataclass(frozen=True, slots=True)
class SyncConfig:
    """Per-repo index timeouts (plan v3 V2-1).

    ``repo_timeouts`` maps a repo folder to the seconds one ``repo.sync`` may
    take per plugin. The longest matching folder wins (a repo or any parent).
    Repos with no match keep ``tools.<plugin>.timeout_seconds``.
    """

    repo_timeouts: tuple[tuple[Path, float], ...] = ()

    def timeout_for(self, repo: Path) -> float | None:
        best: tuple[int, float] | None = None
        for folder, seconds in self.repo_timeouts:
            if repo == folder or folder in repo.parents:
                depth = len(folder.parts)
                if best is None or depth > best[0]:
                    best = (depth, seconds)
        return best[1] if best else None


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Root configuration document (schema_version must be 1)."""

    schema_version: int = 1
    data_dir: Path | None = None
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    workers: WorkerConfig = field(default_factory=WorkerConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    tools: ToolsConfig = field(default_factory=ToolsConfig)
    stats: StatsConfig = field(default_factory=StatsConfig)
    plugins: tuple[PluginConfig, ...] = ()
    sync: SyncConfig = field(default_factory=SyncConfig)
    # ADR-0040: a `uv tool install`-compatible source (typically resolved
    # from the installing checkout's own `git remote get-url origin` at
    # `workgraph setup`/`daemon install` time — see
    # `daemon.py::resolve_self_update_source`), overriding the hardcoded
    # public default in `daemon.py::_SELF_UPDATE_INSTALL_CMD`. None means
    # "use that default", not "no self-update".
    self_update_source: str | None = None


def _as_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"Invalid boolean value: {value!r}")


def _parse_plugin(raw: Mapping[str, Any]) -> PluginConfig:
    name = raw.get("name")
    command = raw.get("command")
    if not isinstance(name, str) or not name:
        raise ConfigError("plugin.name must be a non-empty string")
    if isinstance(command, str):
        cmd: tuple[str, ...] = (command,)
    elif (
        isinstance(command, list)
        and command
        and all(isinstance(c, str) for c in command)
    ):
        cmd = tuple(command)
    else:
        raise ConfigError(
            f"plugin {name!r} command must be a string or list of strings"
        )
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(f"plugin {name!r} enabled must be a boolean")
    return PluginConfig(name=name, command=cmd, enabled=enabled)


def config_from_mapping(
    data: Mapping[str, Any],
    *,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> AppConfig:
    """Build :class:`AppConfig` from a TOML-shaped mapping.

    When ``base_dir`` is provided (typically the config file's parent), path
    fields expand ``${workspaceFolder}`` / ``${configDir}`` / ``${env:NAME}``
    and relative paths resolve against that directory.
    """
    schema_version = data.get("schema_version", 1)
    if schema_version != 1:
        raise ConfigError(f"Unsupported schema_version: {schema_version!r}")

    data_dir_raw = data.get("data_dir")
    if isinstance(data_dir_raw, str):
        data_dir = expand_config_path(data_dir_raw, base_dir=base_dir, env=env)
    else:
        data_dir = None

    log_raw = data.get("logging", {})
    if not isinstance(log_raw, dict):
        raise ConfigError("logging must be a table")
    logging = LoggingConfig(
        level=str(log_raw.get("level", "INFO")),
        json=bool(log_raw.get("json", False)),
    )

    workers_raw = data.get("workers", {})
    if not isinstance(workers_raw, dict):
        raise ConfigError("workers must be a table")
    max_workers = int(workers_raw.get("max_workers", 2))
    if max_workers < 1:
        raise ConfigError("workers.max_workers must be >= 1")
    workers = WorkerConfig(max_workers=max_workers)

    sched_raw = data.get("scheduler", {})
    if not isinstance(sched_raw, dict):
        raise ConfigError("scheduler must be a table")
    tick_seconds = float(sched_raw.get("tick_seconds", 1.0))
    if tick_seconds <= 0:
        raise ConfigError("scheduler.tick_seconds must be > 0")
    scheduler = SchedulerConfig(tick_seconds=tick_seconds)

    discovery = _parse_discovery(data.get("discovery", {}), base_dir=base_dir, env=env)
    tools = _parse_tools(data.get("tools", {}), base_dir=base_dir, env=env)

    stats_raw = data.get("stats", {})
    if not isinstance(stats_raw, dict):
        raise ConfigError("stats must be a table")
    retention_days = int(stats_raw.get("retention_days", 90))
    if retention_days <= 0:
        raise ConfigError("stats.retention_days must be > 0")
    enabled = stats_raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("stats.enabled must be a boolean")
    stats = StatsConfig(enabled=enabled, retention_days=retention_days)

    plugins_raw = data.get("plugins", [])
    if not isinstance(plugins_raw, list):
        raise ConfigError("plugins must be an array of tables")
    plugins = tuple(_parse_plugin(p) for p in plugins_raw if isinstance(p, dict))
    if len(plugins) != len(plugins_raw):
        raise ConfigError("each plugins entry must be a table")

    sync = _parse_sync(data.get("sync", {}), base_dir=base_dir, env=env)

    self_update_source_raw = data.get("self_update_source")
    if self_update_source_raw is None:
        self_update_source: str | None = None
    elif isinstance(self_update_source_raw, str) and self_update_source_raw:
        self_update_source = self_update_source_raw
    else:
        raise ConfigError("self_update_source must be a non-empty string")

    return AppConfig(
        schema_version=1,
        data_dir=data_dir,
        logging=logging,
        workers=workers,
        scheduler=scheduler,
        discovery=discovery,
        tools=tools,
        stats=stats,
        sync=sync,
        plugins=plugins,
        self_update_source=self_update_source,
    )


def _parse_tool(
    raw: Any,
    *,
    name: str,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ToolConfig:
    if raw is None:
        return ToolConfig()
    if not isinstance(raw, dict):
        raise ConfigError(f"tools.{name} must be a table")
    binary_raw = raw.get("binary")
    if binary_raw is None:
        binary: Path | None = None
    elif isinstance(binary_raw, str) and binary_raw:
        binary = expand_config_path(binary_raw, base_dir=base_dir, env=env)
    else:
        raise ConfigError(f"tools.{name}.binary must be a non-empty string")
    timeout = float(raw.get("timeout_seconds", 600.0))
    if timeout <= 0:
        raise ConfigError(f"tools.{name}.timeout_seconds must be > 0")
    return ToolConfig(binary=binary, timeout_seconds=timeout)


def _parse_tools(
    raw: Any,
    *,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ToolsConfig:
    if raw is None:
        return ToolsConfig()
    if not isinstance(raw, dict):
        raise ConfigError("tools must be a table")
    return ToolsConfig(
        codegraph=_parse_tool(
            raw.get("codegraph"), name="codegraph", base_dir=base_dir, env=env
        ),
        graphify=_parse_tool(
            raw.get("graphify"), name="graphify", base_dir=base_dir, env=env
        ),
    )


def _parse_sync(
    raw: Any,
    *,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> SyncConfig:
    if raw is None:
        return SyncConfig()
    if not isinstance(raw, dict):
        raise ConfigError("sync must be a table")
    table = raw.get("repo_timeouts", {})
    if not isinstance(table, dict):
        raise ConfigError("sync.repo_timeouts must be a table of folder = seconds")
    out: list[tuple[Path, float]] = []
    for folder, seconds in table.items():
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ConfigError(f"sync.repo_timeouts[{folder!r}] must be a number")
        if seconds <= 0:
            raise ConfigError(f"sync.repo_timeouts[{folder!r}] must be > 0")
        path = expand_config_path(str(folder), base_dir=base_dir, env=env)
        out.append((path.resolve(), float(seconds)))
    return SyncConfig(repo_timeouts=tuple(out))


def _parse_discovery(
    raw: Any,
    *,
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> DiscoveryConfig:
    if raw is None:
        return DiscoveryConfig()
    if not isinstance(raw, dict):
        raise ConfigError("discovery must be a table")
    # Absent or empty roots → $HOME via effective_discovery_roots.
    # Non-empty roots replace the default entirely (no merge/append).
    if "roots" in raw:
        roots_raw = raw["roots"]
        if not isinstance(roots_raw, list) or not all(
            isinstance(r, str) for r in roots_raw
        ):
            raise ConfigError("discovery.roots must be an array of strings")
        roots = tuple(
            expand_config_path(r, base_dir=base_dir, env=env) for r in roots_raw
        )
    else:
        roots = ()
    exclude_raw = raw.get("exclude", [])
    if not isinstance(exclude_raw, list) or not all(
        isinstance(x, str) for x in exclude_raw
    ):
        raise ConfigError("discovery.exclude must be an array of strings")
    max_depth = int(raw.get("max_depth", 6))
    if max_depth < 0:
        raise ConfigError("discovery.max_depth must be >= 0")
    debounce_ms = int(raw.get("debounce_ms", 2000))
    if debounce_ms < 0:
        raise ConfigError("discovery.debounce_ms must be >= 0")
    rescan_seconds = float(raw.get("rescan_seconds", 300.0))
    if rescan_seconds <= 0:
        raise ConfigError("discovery.rescan_seconds must be > 0")
    return DiscoveryConfig(
        roots=roots,
        exclude=merge_discovery_exclude(tuple(exclude_raw)),
        max_depth=max_depth,
        debounce_ms=debounce_ms,
        rescan_seconds=rescan_seconds,
    )


def apply_env_overrides(
    config: AppConfig,
    env: Mapping[str, str] | None = None,
) -> AppConfig:
    """Apply ``workgraph_*`` environment overrides.

    ``WORKGRAPH_DATA_DIR`` (only) is upper-case: it is the one override the
    MCP surface also reads directly (``mcp/server.py``/``mcp/context.py``),
    and every real documented/deployed usage (a project's ``.cursor/mcp.json``)
    already uses upper-case — see Investigation 017. The other
    ``workgraph_*`` keys below have no such external counterpart and are
    unaffected by that fix.
    """
    env = os.environ if env is None else env
    logging = config.logging
    workers = config.workers
    data_dir = config.data_dir
    tools = config.tools

    if "workgraph_LOG_LEVEL" in env:
        logging = replace(logging, level=env["workgraph_LOG_LEVEL"])
    if "workgraph_LOG_JSON" in env:
        logging = replace(logging, json=_as_bool(env["workgraph_LOG_JSON"]))
    if "workgraph_MAX_WORKERS" in env:
        workers = replace(workers, max_workers=int(env["workgraph_MAX_WORKERS"]))
    if "WORKGRAPH_DATA_DIR" in env:
        data_dir = Path(env["WORKGRAPH_DATA_DIR"]).expanduser()

    codegraph = tools.codegraph
    if "workgraph_CODEGRAPH_BINARY" in env:
        codegraph = replace(
            codegraph, binary=Path(env["workgraph_CODEGRAPH_BINARY"]).expanduser()
        )
    if "workgraph_CODEGRAPH_TIMEOUT" in env:
        timeout = float(env["workgraph_CODEGRAPH_TIMEOUT"])
        if timeout <= 0:
            raise ConfigError("workgraph_CODEGRAPH_TIMEOUT must be > 0")
        codegraph = replace(codegraph, timeout_seconds=timeout)

    graphify = tools.graphify
    if "workgraph_GRAPHIFY_BINARY" in env:
        graphify = replace(
            graphify, binary=Path(env["workgraph_GRAPHIFY_BINARY"]).expanduser()
        )
    if "workgraph_GRAPHIFY_TIMEOUT" in env:
        timeout = float(env["workgraph_GRAPHIFY_TIMEOUT"])
        if timeout <= 0:
            raise ConfigError("workgraph_GRAPHIFY_TIMEOUT must be > 0")
        graphify = replace(graphify, timeout_seconds=timeout)

    if codegraph is not tools.codegraph or graphify is not tools.graphify:
        tools = replace(tools, codegraph=codegraph, graphify=graphify)

    return replace(
        config, logging=logging, workers=workers, data_dir=data_dir, tools=tools
    )


class ConfigManager:
    """Load and hold the active :class:`AppConfig`."""

    def __init__(self, config: AppConfig | None = None) -> None:
        self._config = config if config is not None else AppConfig()

    @property
    def config(self) -> AppConfig:
        """Current immutable configuration snapshot."""
        return self._config

    def load_file(
        self,
        path: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> AppConfig:
        """Load TOML from ``path``, apply env overrides, and store the result.

        Path fields are resolved relative to the config file's parent directory
        and may use ``${workspaceFolder}``, ``${configDir}``, or ``${env:NAME}``.
        """
        resolved = path.expanduser()
        raw = resolved.read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
        base_dir = resolved.parent.resolve()
        config = apply_env_overrides(
            config_from_mapping(data, base_dir=base_dir, env=env),
            env=env,
        )
        self._config = config
        return config

    def load_defaults(self, *, env: Mapping[str, str] | None = None) -> AppConfig:
        """Load defaults with optional env overrides."""
        config = apply_env_overrides(AppConfig(), env=env)
        self._config = config
        return config

    def load_layered(
        self,
        *,
        project_path: Path | None = None,
        user_config_path: Path | None = None,
        platform: Platform | None = None,
        env: Mapping[str, str] | None = None,
    ) -> AppConfig:
        """Full precedence chain: defaults -> user config -> project config -> env.

        ADR-0009's five-tier precedence, completed 2026-08-07 (CLI-flag
        overrides are the caller's responsibility, applied on top of this
        result — see ``workgraph.watch.load_watch_config`` callers' existing
        ``--log-level`` pattern for the established shape). Missing files at
        either the user or project layer are not errors; the chain simply
        degrades to whichever layers exist. Path fields
        (``${workspaceFolder}``/``${configDir}``/``${env:NAME}``) resolve
        against the *higher-precedence* loaded file's directory when both
        exist, unchanged from :func:`config_from_mapping`'s existing
        single-``base_dir`` contract — not touched by this method.
        """
        resolved_user_path = (
            user_config_path
            if user_config_path is not None
            else default_user_config_path(platform)
        ).expanduser()

        merged: dict[str, Any] = {}
        base_dir: Path | None = None

        if resolved_user_path.is_file():
            user_data = tomllib.loads(resolved_user_path.read_bytes().decode("utf-8"))
            merged = _deep_merge_mapping(merged, user_data)
            base_dir = resolved_user_path.parent.resolve()

        if project_path is not None:
            resolved_project_path = project_path.expanduser()
            if resolved_project_path.is_file():
                project_data = tomllib.loads(
                    resolved_project_path.read_bytes().decode("utf-8")
                )
                merged = _deep_merge_mapping(merged, project_data)
                base_dir = resolved_project_path.parent.resolve()

        if not merged:
            config = apply_env_overrides(AppConfig(), env=env)
        else:
            config = apply_env_overrides(
                config_from_mapping(merged, base_dir=base_dir, env=env), env=env
            )
        self._config = config
        return config
