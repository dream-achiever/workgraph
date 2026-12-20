# SPDX-License-Identifier: Apache-2.0
"""macOS daemon lifecycle: LaunchAgent + status probe (M4a).

Daemon config path
------------------
``workgraph daemon install`` always bakes an **absolute** ``--config`` into the
LaunchAgent ``ProgramArguments``. It does not rely on ``WorkingDirectory`` or
CWD-relative ``./.workgraph.toml`` lookup (``load_watch_config``), which silently
falls through to empty plugins when the agent runs with ``WorkingDirectory`` set
to ``$HOME``.

Default location when the user does not pass ``--config``:

    ``<platform data_dir>/config.toml``

On macOS that is ``~/Library/Application Support/workgraph/config.toml``.

Why here (not ``~/.workgraph.toml`` or a project-local file):

- Same durable tree as the daemon SQLite / lock / logs — one place for
  daemonized state.
- Absolute and independent of launchd CWD.
- Distinct from ad-hoc ``workgraph watch`` (no ``--config``), which intentionally
  keeps empty ``[[plugins]]`` until the user opts in.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from workgraph import __version__ as __version__
from workgraph.config import AppConfig, ConfigManager
from workgraph.daemon_labels import LAUNCH_AGENT_LABEL as LAUNCH_AGENT_LABEL
from workgraph.daemon_labels import (
    UPDATE_LAUNCH_AGENT_LABEL as UPDATE_LAUNCH_AGENT_LABEL,
)
from workgraph.daemon_launchd import _PLIST_TEMPLATE as _PLIST_TEMPLATE
from workgraph.daemon_launchd import (
    _is_safe_daemon_state_dir as _is_safe_daemon_state_dir,
)
from workgraph.daemon_launchd import _launchctl_bootout as _launchctl_bootout
from workgraph.daemon_launchd import _launchctl_kickstart as _launchctl_kickstart
from workgraph.daemon_launchd import _wait_until_stopped as _wait_until_stopped
from workgraph.daemon_launchd import _xml_escape as _xml_escape
from workgraph.daemon_launchd import install_launch_agent as install_launch_agent
from workgraph.daemon_launchd import launch_agent_installed as launch_agent_installed
from workgraph.daemon_launchd import launch_agent_loaded as launch_agent_loaded
from workgraph.daemon_launchd import (
    remove_daemon_state_dirs as remove_daemon_state_dirs,
)
from workgraph.daemon_launchd import render_plist as render_plist
from workgraph.daemon_launchd import start_daemon as start_daemon
from workgraph.daemon_launchd import stop_daemon as stop_daemon
from workgraph.daemon_launchd import uninstall_daemon as uninstall_daemon
from workgraph.daemon_launchd import uninstall_launch_agent as uninstall_launch_agent
from workgraph.daemon_update import _CODEGRAPH_UPGRADE_CMD as _CODEGRAPH_UPGRADE_CMD
from workgraph.daemon_update import _EXTERNAL_TOOL_BINARIES as _EXTERNAL_TOOL_BINARIES
from workgraph.daemon_update import (
    _EXTERNAL_TOOL_UPGRADE_TIMEOUT as _EXTERNAL_TOOL_UPGRADE_TIMEOUT,
)
from workgraph.daemon_update import (
    _EXTERNAL_TOOL_VERSION_TIMEOUT as _EXTERNAL_TOOL_VERSION_TIMEOUT,
)
from workgraph.daemon_update import _GRAPHIFY_UPGRADE_CMD as _GRAPHIFY_UPGRADE_CMD
from workgraph.daemon_update import _SELF_UPDATE_INSTALL_CMD as _SELF_UPDATE_INSTALL_CMD
from workgraph.daemon_update import (
    _SELF_UPDATE_INSTALL_TIMEOUT as _SELF_UPDATE_INSTALL_TIMEOUT,
)
from workgraph.daemon_update import _UV_TOOL_SKIP_EXTRAS as _UV_TOOL_SKIP_EXTRAS
from workgraph.daemon_update import ExternalToolUpdateResult as ExternalToolUpdateResult
from workgraph.daemon_update import SelfUpdateResult as SelfUpdateResult
from workgraph.daemon_update import _ensure_uv_tool as _ensure_uv_tool
from workgraph.daemon_update import (
    _git_url_to_uv_install_source as _git_url_to_uv_install_source,
)
from workgraph.daemon_update import _read_fresh_version as _read_fresh_version
from workgraph.daemon_update import (
    check_and_apply_self_update as check_and_apply_self_update,
)
from workgraph.daemon_update import local_install_is_newer as local_install_is_newer
from workgraph.daemon_update import read_tool_version as read_tool_version
from workgraph.daemon_update import (
    resolve_self_update_source as resolve_self_update_source,
)
from workgraph.daemon_update import update_external_tools as update_external_tools
from workgraph.framework import resolve_data_dir as resolve_data_dir
from workgraph.instance import lock_path_for, pid_is_alive, read_lock_pid
from workgraph.ipc import ipc_path_for, ping_request, send_request
from workgraph.log import get_logger
from workgraph.platform import Platform, get_platform
from workgraph.platform import PlatformPaths as PlatformPaths
from workgraph.state import write_text_atomic

logger = get_logger(__name__)

PLIST_FILENAME = f"{LAUNCH_AGENT_LABEL}.plist"
DAEMON_CONFIG_FILENAME = "config.toml"

UPDATE_CHECK_INTERVAL_SECONDS = 24 * 60 * 60


# Per-repo bound for a forced full rebuild; large repos take minutes.
_REINDEX_TIMEOUT = 1800.0
# launchctl answers in well under a second; a hung launchd must not hang us
LAUNCHCTL_TIMEOUT_S = 30.0

_DEFAULT_DAEMON_CONFIG_HEADER = """\
# Generated by `workgraph daemon install`.
# Edit to narrow discovery.roots / exclude, or to disable plugins.
# Ad-hoc `workgraph watch` without --config does NOT load this file.
schema_version = 1
"""

_DEFAULT_DAEMON_CONFIG_PLUGINS = """\
[[plugins]]
name = "codegraph"
command = ["codegraph"]
enabled = true

[[plugins]]
name = "graphify"
command = ["graphify"]
enabled = true
"""


def tool_path_dirs(home: Path | None = None) -> list[str]:
    """Folders where uv, codegraph, graphify and workgraph usually live.

    LaunchAgents start with a minimal PATH (``/usr/bin:/bin:/usr/sbin:/sbin``),
    so a scheduled ``workgraph update`` could not find ``uv`` or ``codegraph``
    and every scheduled update failed silently in ``update.err.log``.
    """
    base = home or Path.home()
    return [
        str(base / ".local/bin"),
        str(base / ".cargo/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]


def ensure_tool_path(home: Path | None = None) -> str:
    """Add :func:`tool_path_dirs` to this process's PATH (existing entries
    first, no duplicates) and return the new value. Child processes started
    afterwards (``uv``, ``codegraph``, ``git``) inherit it."""
    current = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    merged = os.pathsep.join(dict.fromkeys([*current, *tool_path_dirs(home)]))
    os.environ["PATH"] = merged
    return merged


def default_daemon_config_text(*, self_update_source: str | None = None) -> str:
    """TOML for a new daemon config, with tool binaries resolved when on PATH.

    ``self_update_source`` (typically :func:`resolve_self_update_source`,
    resolved by the caller from wherever ``workgraph setup``/``daemon
    install`` was run) is persisted as a top-level ``self_update_source``
    key when given, so the update-checker LaunchAgent — which runs
    completely independently of any cwd — can still use it later
    (ADR-0040). ``None`` means "leave the hardcoded public default in
    place", not "no self-update" — self-update itself is unaffected either
    way.
    """
    parts = [_DEFAULT_DAEMON_CONFIG_HEADER]
    codegraph = shutil.which("codegraph")
    graphify = shutil.which("graphify")
    # LaunchAgents often lack ~/.local/bin on PATH; pin absolute binaries now.
    # os.path.abspath (not Path.resolve()) so a stable symlink like
    # ~/.local/bin/codegraph is pinned as-is, not dereferenced to its current
    # versioned target — resolving here bakes in a path that breaks the next
    # time the tool self-updates and repoints the symlink.
    if codegraph:
        parts.append(f'\n[tools.codegraph]\nbinary = "{os.path.abspath(codegraph)}"\n')
    if graphify:
        parts.append(f'\n[tools.graphify]\nbinary = "{os.path.abspath(graphify)}"\n')
    if self_update_source:
        parts.append(f'\nself_update_source = "{self_update_source}"\n')
    parts.append("\n")
    parts.append(_DEFAULT_DAEMON_CONFIG_PLUGINS)
    return "".join(parts)


# Back-compat alias for tests / imports that expect a constant string template.
DEFAULT_DAEMON_CONFIG_TOML = (
    _DEFAULT_DAEMON_CONFIG_HEADER + "\n" + _DEFAULT_DAEMON_CONFIG_PLUGINS
)


class DaemonState(StrEnum):
    """Process/lock status for ``workgraph daemon status``.

    LaunchAgent install/load is reported separately via
    :attr:`DaemonStatus.installed` / :attr:`DaemonStatus.loaded`.
    """

    NOT_RUNNING = "not_running"
    RUNNING = "running"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class DaemonStatus:
    """Structured daemon status probe result."""

    state: DaemonState
    data_dir: Path
    lock_path: Path
    socket_path: Path
    pid: int | None
    responsive: bool
    detail: str
    installed: bool = False
    loaded: bool = False
    data_dir_exists: bool = False


def launch_agents_dir(home: Path | None = None) -> Path:
    """``~/Library/LaunchAgents``."""
    h = home or Path.home()
    return h / "Library" / "LaunchAgents"


def plist_path(home: Path | None = None, *, label: str = LAUNCH_AGENT_LABEL) -> Path:
    """Installed LaunchAgent plist path for ``label``."""
    return launch_agents_dir(home) / f"{label}.plist"


def default_daemon_config_path(platform: Platform | None = None) -> Path:
    """Absolute default config for the LaunchAgent (``<data_dir>/config.toml``)."""
    plat = platform or get_platform()
    return plat.default_paths().data_dir / DAEMON_CONFIG_FILENAME


def resolve_daemon_config_path(
    config_path: Path | None,
    *,
    platform: Platform | None = None,
) -> Path:
    """Absolute config path: explicit ``--config``, else default daemon path."""
    if config_path is not None:
        return config_path.expanduser().resolve()
    return default_daemon_config_path(platform).expanduser().resolve()


def ensure_daemon_config(path: Path, *, self_update_source: str | None = None) -> bool:
    """Create a default daemon config with both plugins if ``path`` is missing.

    Returns True when a new file was written. Never overwrites an existing file
    — ``self_update_source`` (see :func:`default_daemon_config_text`) only
    ever lands in a freshly-created config, same as the codegraph/graphify
    binary pins it's written alongside.
    """
    path = path.expanduser()
    if path.is_file():
        logger.info("using existing daemon config %s", path)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        path, default_daemon_config_text(self_update_source=self_update_source)
    )
    logger.info(
        "wrote default daemon config with codegraph+graphify plugins: %s",
        path,
    )
    return True


def provision_daemon_config(
    config_path: Path | None = None,
    *,
    platform: Platform | None = None,
    self_update_source: str | None = None,
) -> tuple[AppConfig, Path]:
    """Resolve path, create default if absent, load TOML; return (config, abs path)."""
    resolved = resolve_daemon_config_path(config_path, platform=platform)
    ensure_daemon_config(resolved, self_update_source=self_update_source)
    config = ConfigManager().load_file(resolved)
    return config, resolved


def load_daemon_cli_config(
    config_path: Path | None = None,
    *,
    platform: Platform | None = None,
) -> tuple[AppConfig, Path | None]:
    """Load config for ``daemon status`` / ``daemon stop`` (not ad-hoc watch).

    Resolution order (does **not** use cwd ``.workgraph.toml`` — that file is for
    foreground ``workgraph watch`` only and would point status at the wrong
    ``data_dir`` while LaunchAgent uses ``<platform-data-dir>/config.toml``):

    1. Explicit ``--config`` path (must exist).
    2. Existing :func:`default_daemon_config_path` (same file install bakes into
       the LaunchAgent).
    3. Empty defaults → platform default data dir.
    """
    plat = platform or get_platform()
    if config_path is not None:
        resolved = config_path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"daemon config missing: {resolved}")
        return ConfigManager().load_file(resolved), resolved

    default_path = default_daemon_config_path(plat).expanduser().resolve()
    if default_path.is_file():
        return ConfigManager().load_file(default_path), default_path

    return ConfigManager().load_defaults(), None


def resolve_workgraph_executable() -> list[str]:
    """Leading argv for invoking ``workgraph`` as actually installed here.

    Prefer ``shutil.which("workgraph")`` unless it resolves inside a project
    ``.venv`` (disposable, not a stable install — common when install was
    done via ``uv run``/``uv sync`` from a project checkout), in which case
    fall back to an absolute-interpreter ``python -m workgraph`` invocation
    so callers do not depend on a fleeting ``PATH`` entry for the console
    script. Returns only the leading command tokens (e.g. ``["/abs/path"]``
    or ``[sys.executable, "-m", "workgraph"]``) — callers append their own
    subcommand/flags (see :func:`watch_program_argv`, and the ``mcp-init``
    generator subcommand in ``workgraph.mcp_init``, both of which share this
    exact resolution rule rather than re-deriving it — Investigation 025).

    This has the same ``shutil.which()`` -> ``.resolve()`` shape as R28's
    ``default_daemon_config_text()`` bug, but is confirmed *not* the same
    failure: `workgraph`'s own install path (``uv tool install``, per
    Investigation 025) places the console-script shim in a name-keyed,
    non-versioned directory (``~/.local/share/uv/tools/<name>/bin/<name>``)
    that a real install/upgrade cycle reuses in place — unlike codegraph's
    ``~/.codegraph/versions/vX.Y.Z/bin/codegraph`` scheme, there is no
    versioned target for ``.resolve()`` to bake in and no old-version
    deletion to break it. Verified 2026-07-31 against a real
    ``uv tool install``/``--reinstall --force`` cycle (see R28's residual
    item (2) in docs/architecture/RISKS.md).
    """
    exe = shutil.which("workgraph")
    if exe is not None:
        exe_path = Path(exe).resolve()  # resolve-ok: uv tool non-versioned (R28)
        # Prefer a user/global install over a disposable project .venv shim.
        if ".venv" not in exe_path.parts:
            return [str(exe_path)]
    return [sys.executable, "-m", "workgraph"]


def watch_program_argv(config_path: Path) -> list[str]:
    """Build ProgramArguments with an explicit absolute ``--config``.

    ``config_path`` is required: LaunchAgent must never depend on CWD lookup.
    Always passes ``--background`` (ADR-0010): this is the one real
    process-level signal that distinguishes the LaunchAgent-managed daemon
    from an ad-hoc foreground ``workgraph watch`` invocation, which never
    passes it — both otherwise run the identical CLI command.
    """
    resolved = config_path.expanduser().resolve()
    return [
        *resolve_workgraph_executable(),
        "watch",
        "--config",
        str(resolved),
        "--background",
    ]


def update_check_program_argv() -> list[str]:
    """Build ``ProgramArguments`` for the update-checker LaunchAgent.

    No ``--config``/data_dir dependency (unlike :func:`watch_program_argv`):
    ``workgraph update`` only re-runs the install command and, on a version
    change, restarts the *watch* daemon via its own config resolution.
    """
    return [*resolve_workgraph_executable(), "update"]


def install_update_checker_launch_agent(
    *,
    platform: Platform | None = None,
    home: Path | None = None,
    label: str = UPDATE_LAUNCH_AGENT_LABEL,
    interval_seconds: int = UPDATE_CHECK_INTERVAL_SECONDS,
    load: bool = False,
) -> Path:
    """Write (and optionally bootstrap) the update-checker LaunchAgent.

    ``StartInterval`` (not ``KeepAlive``): runs ``workgraph update`` every
    ``interval_seconds`` and lets it exit normally between runs — this is
    periodic background maintenance, not a process to keep alive (ADR-0038).
    ``label`` defaults to the production update-checker label; tests should
    pass a distinct one so they never touch a real, possibly-scheduled job.
    """
    plat = platform or get_platform()
    if plat.name != "darwin":
        raise RuntimeError(
            "update-checker LaunchAgent install is macOS-only "
            f"(this platform is {plat.name!r})"
        )
    paths = plat.default_paths()
    paths.log_dir.mkdir(parents=True, exist_ok=True)

    agents = launch_agents_dir(home)
    agents.mkdir(parents=True, exist_ok=True)
    dest = plist_path(home, label=label)
    argv = update_check_program_argv()
    program = Path(argv[0])
    if not program.is_file():
        raise RuntimeError(
            f"update-checker LaunchAgent program not found: {program}. "
            "Install workgraph into a stable environment "
            "(e.g. `uv tool install` / `pip install`) before "
            "`workgraph setup`, or ensure the active interpreter "
            "can run `python -m workgraph`."
        )
    write_text_atomic(
        dest,
        render_plist(
            program_argv=argv,
            stdout_path=paths.log_dir / "update.out.log",
            stderr_path=paths.log_dir / "update.err.log",
            workdir=paths.log_dir,
            label=label,
            keep_alive=False,
            run_at_load=True,
            start_interval_seconds=interval_seconds,
            environment={"PATH": os.pathsep.join(tool_path_dirs(home))},
        ),
    )
    logger.info(
        "wrote update-checker LaunchAgent %s (interval=%ss)",
        dest,
        interval_seconds,
    )
    if load:
        _launchctl_bootstrap(dest, label=label)
    return dest


@dataclass(frozen=True, slots=True)
class ReindexResult:
    """Outcome of one forced rebuild in :func:`reindex_repos` (ADR-0041)."""

    tool_name: str
    repo_path: Path
    ok: bool
    detail: str


def _reindex_argv(tool_name: str, repo_path: Path) -> list[str] | None:
    """Forced full-rebuild argv for ``repo_path``, or ``None`` if not indexed.

    Only repos that already carry the tool's on-disk index are rebuilt:
    first-time indexing stays the watch daemon's job (``ensure_indexed``),
    so this never creates an index the developer did not already have.
    """
    if tool_name == "codegraph":
        from workgraph.plugins.codegraph import INDEX_BROKEN, INDEX_MISSING, index_state

        state = index_state(repo_path)
        if state == INDEX_MISSING:
            return None
        if state == INDEX_BROKEN:
            # `index` refuses a folder without a database ("not initialized")
            # and points at a parent project; `init` rebuilds this repo's own.
            return ["codegraph", "init", str(repo_path)]
        return ["codegraph", "index", "-f", "-q", str(repo_path)]
    if tool_name == "graphify":
        if not (repo_path / "graphify-out" / "graph.json").is_file():
            return None
        return ["graphify", "update", str(repo_path), "--force"]
    return None


def reindex_repos(
    tool_name: str,
    repo_paths: list[Path],
    *,
    timeout: float = _REINDEX_TIMEOUT,
    on_result: Callable[[ReindexResult], None] | None = None,
) -> tuple[ReindexResult, ...]:
    """Force-rebuild ``tool_name``'s index in every indexed repo (ADR-0041).

    Runs sequentially (a laptop-wide parallel rebuild would starve the
    machine), best-effort per repo, and never raises. Repos without that
    tool's index, or whose path no longer exists, are skipped silently.
    ``on_result`` is called after each repo, for live progress output.
    """
    results: list[ReindexResult] = []

    def _record(result: ReindexResult) -> None:
        results.append(result)
        if on_result is not None:
            on_result(result)

    for repo_path in repo_paths:
        if not repo_path.is_dir():
            continue
        argv = _reindex_argv(tool_name, repo_path)
        if argv is None:
            continue
        try:
            proc = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=repo_path,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = f"reindex failed to run ({' '.join(argv)}): {exc}"
            logger.warning("reindex: %s: %s: %s", tool_name, repo_path, detail)
            _record(ReindexResult(tool_name, repo_path, False, detail))
            continue
        if proc.returncode != 0:
            detail = (
                f"exited {proc.returncode}: "
                f"{(proc.stderr or proc.stdout).strip()[:500]}"
            )
            logger.warning("reindex: %s: %s: %s", tool_name, repo_path, detail)
            _record(ReindexResult(tool_name, repo_path, False, detail))
            continue
        logger.info("reindex: %s: %s: ok", tool_name, repo_path)
        _record(ReindexResult(tool_name, repo_path, True, "reindexed"))
    return tuple(results)


REINDEX_PID_FILENAME = "reindex.pid"
REINDEX_LOG_FILENAME = "reindex.log"


def reindex_pid_path(data_dir: Path) -> Path:
    """Pidfile that marks a running ``workgraph reindex`` (ADR-0041)."""
    return data_dir.expanduser() / REINDEX_PID_FILENAME


def running_reindex_pid(data_dir: Path) -> int | None:
    """Pid of a live ``workgraph reindex`` for ``data_dir``, else ``None``."""
    pid = read_lock_pid(reindex_pid_path(data_dir))
    if pid is not None and pid != os.getpid() and pid_is_alive(pid):
        return pid
    return None


def spawn_background_reindex(
    tools: list[str],
    *,
    log_path: Path,
    config_path: Path | None = None,
) -> int:
    """Start ``workgraph reindex`` detached and return its pid (ADR-0041).

    The child gets its own session (``start_new_session``), so it outlives
    the caller: a terminal closing, or the ``com.workgraph.update``
    LaunchAgent job exiting (launchd only reaps the job's own process
    group), does not stop it. Output is appended to ``log_path``.
    """
    argv = [sys.executable, "-m", "workgraph", "reindex", "--tools", *tools]
    if config_path is not None:
        argv += ["--config", str(config_path)]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    return proc.pid


def probe_status(
    data_dir: Path,
    *,
    ping_timeout: float = 2.0,
    config_path: Path | None = None,
    home: Path | None = None,
    label: str = LAUNCH_AGENT_LABEL,
) -> DaemonStatus:
    """Classify not_running / running (responsive) / stale.

    Also reports LaunchAgent plist presence (``installed``) and whether the
    job is currently loaded in the user gui domain (``loaded``). After an
    intentional ``daemon stop`` (bootout), expect ``installed=True``,
    ``loaded=False``, ``state=not_running``.
    """
    data = data_dir.expanduser().resolve()
    lock = lock_path_for(data)
    sock = ipc_path_for(data)
    lock_exists = lock.is_file()
    sock_exists = sock.exists()
    data_exists = data.is_dir()
    pid = read_lock_pid(lock) if lock_exists else None
    installed = launch_agent_installed(home=home, label=label)
    loaded = launch_agent_loaded(label=label) if installed else False

    logger.info(
        "STATUS_PROBE config=%s data_dir=%s exists=%s lock=%s exists=%s "
        "sock=%s exists=%s pid=%s installed=%s loaded=%s",
        config_path if config_path is not None else "-",
        data,
        data_exists,
        lock,
        lock_exists,
        sock,
        sock_exists,
        pid if pid is not None else "-",
        installed,
        loaded,
    )

    def _status(
        *,
        state: DaemonState,
        pid_value: int | None,
        responsive: bool,
        detail: str,
    ) -> DaemonStatus:
        status = DaemonStatus(
            state=state,
            data_dir=data,
            lock_path=lock,
            socket_path=sock,
            pid=pid_value,
            responsive=responsive,
            detail=detail,
            installed=installed,
            loaded=loaded,
            data_dir_exists=data_exists,
        )
        logger.info(
            "STATUS_PROBE result state=%s installed=%s loaded=%s responsive=%s "
            "detail=%s",
            status.state,
            status.installed,
            status.loaded,
            status.responsive,
            status.detail,
        )
        return status

    if pid is None and not lock_exists:
        if not installed and not data_exists:
            clean_detail = "clean (not installed; no state on disk)"
        elif not installed:
            clean_detail = "not installed"
        else:
            clean_detail = "no instance lock"
        return _status(
            state=DaemonState.NOT_RUNNING,
            pid_value=None,
            responsive=False,
            detail=clean_detail,
        )

    if pid is None:
        return _status(
            state=DaemonState.STALE,
            pid_value=None,
            responsive=False,
            detail="lock file present but pid unreadable",
        )

    if not pid_is_alive(pid):
        return _status(
            state=DaemonState.STALE,
            pid_value=pid,
            responsive=False,
            detail=f"pid {pid} is not running (stale lock)",
        )

    if not sock_exists:
        return _status(
            state=DaemonState.RUNNING,
            pid_value=pid,
            responsive=False,
            detail=f"pid {pid} alive but IPC socket missing",
        )

    try:
        resp = send_request(sock, ping_request(), timeout=ping_timeout)
        ok = bool(resp.get("ok"))
        logger.info(
            "STATUS_PROBE ping ok=%s resp=%s",
            ok,
            {k: resp.get(k) for k in ("ok", "op", "pid", "error") if k in resp},
        )
    except OSError as exc:
        return _status(
            state=DaemonState.RUNNING,
            pid_value=pid,
            responsive=False,
            detail=f"pid {pid} alive but IPC ping failed: {exc}",
        )

    if ok:
        return _status(
            state=DaemonState.RUNNING,
            pid_value=pid,
            responsive=True,
            detail=f"pid {pid} responsive",
        )
    return _status(
        state=DaemonState.RUNNING,
        pid_value=pid,
        responsive=False,
        detail=f"pid {pid} answered but ok=false: {resp}",
    )


def _settle_loaded(*, label: str, timeout: float = 1.0, poll: float = 0.1) -> bool:
    """Poll ``launch_agent_loaded`` for up to ``timeout``; return the settled value.

    ``launchctl print`` (and ``launchctl kickstart``, which can report success
    against it) can both report ``loaded=True`` for a brief window — observed
    up to ~0.5s — after a ``bootout`` of the same label has already returned,
    while launchd asynchronously finishes tearing the old registration down.
    A single snapshot right after any recent ``bootout`` of this label is not
    trustworthy. Returns as soon as ``False`` is observed (the common case:
    never loaded, or a stale ``True`` clearing quickly); only spends the full
    budget when the state stays ``True`` throughout, i.e. it's genuinely
    loaded.
    """
    deadline = time.monotonic() + timeout
    loaded = launch_agent_loaded(label=label)
    while loaded and time.monotonic() < deadline:
        time.sleep(poll)
        loaded = launch_agent_loaded(label=label)
    return loaded


def _gui_domain() -> str:
    return f"gui/{os.getuid()}"


def _service_target(*, label: str = LAUNCH_AGENT_LABEL) -> str:
    return f"{_gui_domain()}/{label}"


def _launchctl_enable(*, label: str = LAUNCH_AGENT_LABEL) -> None:
    subprocess.run(
        ["launchctl", "enable", _service_target(label=label)],
        check=False,
        capture_output=True,
        text=True,
        timeout=LAUNCHCTL_TIMEOUT_S,
    )


def _launchctl_bootstrap(plist: Path, *, label: str = LAUNCH_AGENT_LABEL) -> None:
    domain = _gui_domain()
    target = _service_target(label=label)
    # bootout first so reinstall/start is idempotent (ignore "not loaded")
    bootout = subprocess.run(
        ["launchctl", "bootout", target],
        check=False,
        capture_output=True,
        text=True,
        timeout=LAUNCHCTL_TIMEOUT_S,
    )
    if bootout.returncode not in (0, 3):
        logger.debug(
            "launchctl bootout rc=%s stderr=%s",
            bootout.returncode,
            (bootout.stderr or bootout.stdout).strip(),
        )
    # launchd tears the old registration down asynchronously; bootstrapping
    # too soon after bootout fails with EIO (rc=5) — wait for it to actually
    # clear (bounded) before attempting bootstrap. See Investigation 018.
    _settle_loaded(label=label, timeout=1.0)

    _launchctl_enable(label=label)
    result = subprocess.run(
        ["launchctl", "bootstrap", domain, str(plist)],
        check=False,
        capture_output=True,
        text=True,
        timeout=LAUNCHCTL_TIMEOUT_S,
    )
    if result.returncode == 0:
        return

    # Error 5 (EIO) commonly means the job is still loaded after a failed bootout
    # (stale agent / race). Retry bootout once, then bootstrap again.
    err = (result.stderr or result.stdout or "").strip()
    logger.warning(
        "launchctl bootstrap failed rc=%s (%s); retrying after bootout",
        result.returncode,
        err or "no stderr",
    )
    subprocess.run(
        ["launchctl", "bootout", target],
        check=False,
        capture_output=True,
        text=True,
        timeout=LAUNCHCTL_TIMEOUT_S,
    )
    _settle_loaded(label=label, timeout=1.0)
    _launchctl_enable(label=label)
    retry = subprocess.run(
        ["launchctl", "bootstrap", domain, str(plist)],
        check=False,
        capture_output=True,
        text=True,
        timeout=LAUNCHCTL_TIMEOUT_S,
    )
    if retry.returncode == 0:
        return
    retry_err = (retry.stderr or retry.stdout or "").strip()
    raise RuntimeError(
        f"launchctl bootstrap failed: {retry_err or err or f'rc={retry.returncode}'} "
        f"(domain={domain}, plist={plist}). "
        "If a foreground `workgraph watch` holds the data-dir lock, stop it first; "
        "then retry `workgraph daemon install` or `workgraph daemon start`."
    )
