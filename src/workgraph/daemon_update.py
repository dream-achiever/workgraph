# SPDX-License-Identifier: Apache-2.0
"""Self-update of workgraph and its external tools (uv tool installs), checked by
the update LaunchAgent

Split out of :mod:`workgraph.daemon` (ADR-0105): it reads that module's names
at call time (``_base.X``), so a patch of ``daemon.X`` reaches this code too."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from workgraph import __version__
from workgraph.daemon_labels import LAUNCH_AGENT_LABEL
from workgraph.framework import resolve_data_dir

# The default source. check_and_apply_self_update runs it through the
# self-install script (ADR-0108): a plain `uv tool install --force` rewrites
# the tool folder in place, under every running workgraph process.
_SELF_UPDATE_INSTALL_CMD: tuple[str, ...] = (
    "uv",
    "tool",
    "install",
    "--force",
    "git+https://github.com/dream-achiever/workgraph",
)


_SELF_UPDATE_INSTALL_TIMEOUT = 300.0
# what the script may spend inside that limit: waiting for a hook's install,
# then uv itself (it stops uv and removes the half-built folder on its own)
_SCRIPT_WAIT_S = 30
_SCRIPT_INSTALL_S = 240


def self_install_script() -> Path | None:
    """The version-folder install script: shipped in the wheel, or this
    checkout's own copy when running from source (ADR-0108)."""
    here = Path(__file__).resolve()
    for path in (
        here.parent / "_self_install.sh",
        here.parents[2] / "scripts/git-hooks/workgraph-self-install.sh",
    ):
        if path.is_file():
            return path
    return None


def versioned_install_argv(argv: list[str]) -> list[str]:
    """``uv tool install --force <source>`` as an install into a version
    folder plus an atomic switch (ADR-0108), so a running job, MCP session or
    daemon keeps the files it started from. Any other argv, no POSIX shell or
    no script: ``argv`` unchanged (today's in-place install)."""
    script = self_install_script()
    if (
        len(argv) != 5
        or argv[:4] != ["uv", "tool", "install", "--force"]
        or os.name != "posix"
        or script is None
        or shutil.which("sh") is None
    ):
        return argv
    return [
        "env",
        "WORKGRAPH_SELF_INSTALL_SYNC=1",
        "WORKGRAPH_SELF_INSTALL_NO_RESTART=1",  # restarted below iff it changed
        f"WORKGRAPH_SELF_INSTALL_SOURCE={argv[4]}",
        f"WORKGRAPH_SELF_INSTALL_WAIT_S={_SCRIPT_WAIT_S}",
        f"WORKGRAPH_SELF_INSTALL_TIMEOUT_S={_SCRIPT_INSTALL_S}",
        "sh",
        str(script),
        "update",
    ]


# The two first-party tools workgraph orchestrates (EXTERNAL_DEPENDENCIES.md)
# each ship their own self-update path. codegraph's `upgrade` repoints its
# versioned symlink (R28-safe here specifically because workgraph pins the
# stable symlink, not the resolved target — see `default_daemon_config_text`).
# graphify has no such subcommand; `uv tool upgrade` is the documented path
# (README.md) and rewrites its non-versioned install dir in place, same
# safety shape as workgraph's own `_SELF_UPDATE_INSTALL_CMD` above. Neither
# needs a workgraph daemon restart to take effect: both are invoked fresh as
# a subprocess on every `repo.sync` (plugins/codegraph.py, plugins/
# graphify.py), unlike workgraph's own long-running daemon process.
_CODEGRAPH_UPGRADE_CMD: tuple[str, ...] = ("codegraph", "upgrade")


_GRAPHIFY_UPGRADE_CMD: tuple[str, ...] = ("uv", "tool", "upgrade", "graphifyy")


_EXTERNAL_TOOL_UPGRADE_TIMEOUT = 120.0


# Extras `workgraph update` installs: every one the tool offers except these.
# graphify's cloud-model SDK extras are skipped: workgraph uses local models
# only (ADR-0092); `all` would pull them in too. `ollama` is a local model.
_UV_TOOL_SKIP_EXTRAS: dict[str, tuple[str, ...]] = {
    "graphifyy": ("all", "anthropic", "bedrock", "gemini", "kimi", "openai"),
}


# ADR-0041: the binary whose `--version` is read before/after each upgrade
# (graphify's upgrade runs through `uv`, so argv[0] is not the tool itself).
_EXTERNAL_TOOL_BINARIES: dict[str, str] = {
    "codegraph": "codegraph",
    "graphify": "graphify",
}


_EXTERNAL_TOOL_VERSION_TIMEOUT = 15.0


def local_install_is_newer(home: Path | None = None) -> str | None:
    """Why a remote reinstall would replace newer local code, or None.

    Developers of workgraph install it from their checkout (the git hooks run
    ``uv tool install <checkout>``). If that checkout has uncommitted changes
    or commits its upstream does not have yet, a scheduled ``workgraph
    update`` that installs the remote source would silently put older code
    back (seen in the field right after a large uncommitted change). Only
    local git calls are made; nothing is fetched.
    """
    import tomllib

    base = home or Path.home()
    receipt = base / ".local/share/uv/tools/workgraph/uv-receipt.toml"
    override = os.environ.get("WORKGRAPH_UV_RECEIPT")
    if home is None and override:  # tests: never read this machine's install
        receipt = Path(override)
    try:
        data = tomllib.loads(receipt.read_text(encoding="utf-8"))
        requirement = data["tool"]["requirements"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    directory = requirement.get("directory") if isinstance(requirement, dict) else None
    if not directory or not (Path(directory) / ".git").exists():
        return None

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    try:
        dirty = git("status", "--porcelain", "--untracked-files=no").stdout.strip()
        if dirty:
            return f"installed from {directory}, which has uncommitted changes"
        head = git("rev-parse", "HEAD").stdout.strip()
        upstream = git("rev-parse", "@{u}").stdout.strip()
        if head and upstream and head != upstream:
            ahead = git("merge-base", "--is-ancestor", upstream, head).returncode == 0
            if ahead:
                return f"installed from {directory}, which is ahead of its upstream"
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def _git_url_to_uv_install_source(url: str) -> str:
    """Convert a ``git remote get-url origin`` value into a ``uv tool
    install``-compatible ``git+<url>`` source.

    ``uv`` does not accept the scp-like shorthand (``user@host:path``) with
    a ``git+`` prefix — confirmed empirically: ``uv tool install
    "git+user@host:path"`` fails to parse (treated as a plain file path, not
    a git URL). Rewritten to the equivalent ``ssh://`` form, which ``uv``
    does accept (confirmed empirically against a real private-repo SSH host
    alias, including a custom (non-``github.com``) alias resolved via
    ``~/.ssh/config``).
    """
    if url.startswith(("http://", "https://", "ssh://", "git://")):
        return f"git+{url}"
    match = re.match(r"^([^@\s]+@[^:\s]+):(.+)$", url)
    if match:
        user_host, path = match.groups()
        return f"git+ssh://{user_host}/{path}"
    return f"git+{url}"


def resolve_self_update_source(
    cwd: Path | None = None, *, timeout: float = 10.0
) -> str | None:
    """Best-effort: a ``uv tool install``-compatible source for the git
    checkout at ``cwd`` (default: the process's own cwd), or ``None``.

    ADR-0040: the default self-update source (``_SELF_UPDATE_INSTALL_CMD``)
    is a fixed public URL — wrong for a developer who installed from their
    own (possibly private/forked) checkout, exactly the failure mode
    confirmed live: ``uv tool install --force
    git+https://github.com/workgraph/workgraph`` fails with "Repository not
    found" against a real private fork whose actual remote is an SSH URL.
    Resolving from the checkout's own ``origin`` at provisioning time (only
    — see ``default_daemon_config_text``) fixes it without hardcoding any
    one developer's remote into shared source.

    ``None`` whenever this can't be determined confidently (not a git
    checkout, no ``origin`` remote, ``git`` missing/times out) — callers
    must fall back to the public default, never persist ``None`` as if it
    were a deliberate override.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd or Path.cwd()), "remote", "get-url", "origin"],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _base().logger.info("resolve_self_update_source: could not run git: %s", exc)
        return None
    if result.returncode != 0:
        _base().logger.info(
            "resolve_self_update_source: no origin remote at %s: %s",
            cwd or Path.cwd(),
            result.stderr.strip(),
        )
        return None
    url = result.stdout.strip()
    if not url:
        return None
    return cast("str | None", _base()._git_url_to_uv_install_source(url))


@dataclass(frozen=True, slots=True)
class SelfUpdateResult:
    """Outcome of one :func:`check_and_apply_self_update` run."""

    updated: bool
    previous_version: str
    new_version: str | None
    detail: str
    restarted: bool = False


@dataclass(frozen=True, slots=True)
class ExternalToolUpdateResult:
    """Outcome of one tool's upgrade attempt in :func:`update_external_tools`."""

    tool_name: str
    ok: bool
    detail: str
    previous_version: str | None = None
    new_version: str | None = None

    @property
    def version_changed(self) -> bool:
        """True only when both versions were read and they differ (ADR-0041).

        An unreadable version on either side is treated as "no change", so a
        broken ``--version`` never triggers a laptop-wide reindex.
        """
        return (
            self.previous_version is not None
            and self.new_version is not None
            and self.previous_version != self.new_version
        )


def read_tool_version(
    binary: str, *, timeout: float = _EXTERNAL_TOOL_VERSION_TIMEOUT
) -> str | None:
    """First line of ``<binary> --version``, or ``None`` if unreadable."""
    if shutil.which(binary) is None:
        return None
    try:
        proc = subprocess.run(
            [binary, "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    lines = (proc.stdout or "").strip().splitlines()
    return lines[0].strip() if lines and lines[0].strip() else None


def _ensure_uv_tool(
    package: str, upgrade: subprocess.CompletedProcess[str], timeout: float
) -> tuple[bool, str] | None:
    """``None`` when ``uv tool upgrade`` left ``package`` current with every
    wanted extra; else ``(ok, detail)`` of reinstalling it at its latest
    release with them (``uv_tool_pin``): an old pin never hides new releases
    and new optional readers (extras) are installed too."""
    from workgraph import uv_tool_pin

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv, check=False, capture_output=True, text=True, timeout=timeout
        )

    skip = _UV_TOOL_SKIP_EXTRAS.get(package, ())
    try:
        where = uv_tool_pin.tool_dir(run)
        pinned = uv_tool_pin.is_pinned(
            f"{upgrade.stdout or ''}\n{upgrade.stderr or ''}"
        )
        missing = uv_tool_pin.missing_extras(package, where, skip) if where else []
        if not pinned and not missing:
            return None
        extras = uv_tool_pin.wanted_extras(package, where, skip) if where else []
        done = uv_tool_pin.reinstall(package, extras, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{package}: reinstall at the latest failed to run: {exc}"
    why = "was pinned to an old release" if pinned else "lacked optional extras"
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip()[-500:]
        return False, f"{package} {why}; reinstall exited {done.returncode}: {tail}"
    added = f" (added extras: {', '.join(missing)})" if missing else ""
    return True, f"{package} {why}; reinstalled at the latest{added}"


def update_external_tools(
    *, timeout: float = _EXTERNAL_TOOL_UPGRADE_TIMEOUT
) -> tuple[ExternalToolUpdateResult, ...]:
    """Best-effort ``codegraph upgrade`` + ``uv tool upgrade graphifyy``.

    Unlike :func:`check_and_apply_self_update`, there is no "did the version
    actually change" gate here — codegraph's ``upgrade`` and ``uv tool
    upgrade`` are already no-ops when nothing new is available (confirmed
    behavior, not assumed), so re-running this on an interval is cheap even
    when both tools are already current.

    Never raises: each tool is attempted independently (a missing binary,
    an offline run, or an upgrade failure for one must never block the
    other), and every expected failure mode is caught and reported via
    :class:`ExternalToolUpdateResult` rather than propagated.
    """
    results: list[ExternalToolUpdateResult] = []
    for tool_name, argv in (
        ("codegraph", _CODEGRAPH_UPGRADE_CMD),
        ("graphify", _GRAPHIFY_UPGRADE_CMD),
    ):
        if shutil.which(argv[0]) is None:
            detail = f"{argv[0]!r} not found on PATH; skipped"
            _base().logger.info("external-tool-update: %s: %s", tool_name, detail)
            results.append(_base().ExternalToolUpdateResult(tool_name, False, detail))
            continue
        version_binary = _EXTERNAL_TOOL_BINARIES[tool_name]
        previous_version = _base().read_tool_version(version_binary)
        try:
            proc = subprocess.run(
                list(argv),
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = f"upgrade command failed to run ({' '.join(argv)}): {exc}"
            _base().logger.warning("external-tool-update: %s: %s", tool_name, detail)
            results.append(_base().ExternalToolUpdateResult(tool_name, False, detail))
            continue
        if proc.returncode != 0:
            detail = (
                f"upgrade command exited {proc.returncode}: "
                f"{(proc.stderr or proc.stdout).strip()[:500]}"
            )
            _base().logger.warning("external-tool-update: %s: %s", tool_name, detail)
            results.append(
                _base().ExternalToolUpdateResult(
                    tool_name, False, detail, previous_version, previous_version
                )
            )
            continue
        detail = (proc.stdout or proc.stderr).strip()[:500] or "upgrade succeeded"
        if argv[:3] == ("uv", "tool", "upgrade"):
            unpinned = _base()._ensure_uv_tool(argv[3], proc, timeout)
            if unpinned is not None:
                ok, detail = unpinned
                if not ok:
                    _base().logger.warning(
                        "external-tool-update: %s: %s", tool_name, detail
                    )
                    results.append(
                        _base().ExternalToolUpdateResult(
                            tool_name, False, detail, previous_version, previous_version
                        )
                    )
                    continue
        new_version = _base().read_tool_version(version_binary)
        _base().logger.info(
            "external-tool-update: %s: %s (%s -> %s)",
            tool_name,
            detail,
            previous_version,
            new_version,
        )
        results.append(
            _base().ExternalToolUpdateResult(
                tool_name, True, detail, previous_version, new_version
            )
        )
    return tuple(results)


def _read_fresh_version(*, timeout: float = 60.0) -> str | None:
    """Read the installed version in a **fresh subprocess**.

    The first start after ``uv tool install`` compiles every module again; on a
    busy Mac it took over 15 s (8 of 18 update errors to 2026-12-14), so the
    update was reported unconfirmed and the watch daemon kept the old code.

    This process already imported the pre-update ``workgraph.__version__``
    (see ``src/workgraph/__init__.py::_read_version``) — an in-process
    re-check would report the stale value even right after a real
    ``uv tool install --force`` rewrite. Returns ``None`` on any failure
    (missing binary, non-zero exit, timeout); callers must treat that as
    "could not confirm", not as "unchanged".
    """
    argv = [*_base().resolve_workgraph_executable(), "version"]
    try:
        result = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _base().logger.warning("self-update: failed to read fresh version: %s", exc)
        return None
    if result.returncode != 0:
        _base().logger.warning(
            "self-update: `workgraph version` exited %s: %s",
            result.returncode,
            (result.stderr or result.stdout).strip(),
        )
        return None
    return result.stdout.strip()


def check_and_apply_self_update(
    *,
    label: str = LAUNCH_AGENT_LABEL,
    home: Path | None = None,
    install_cmd: list[str] | None = None,
    install_timeout: float = _SELF_UPDATE_INSTALL_TIMEOUT,
) -> SelfUpdateResult:
    """Re-run the install command; restart the watch daemon iff it changed.

    Safety property (never violated): a failed or no-op update check never
    crashes and never restarts an already-healthy daemon. This function
    catches every expected failure mode itself (bad exit code, missing
    binary, timeout, unreadable fresh version) and reports it via
    :class:`SelfUpdateResult` rather than raising.

    1. Record ``__version__`` (already imported in this process — the
       *previous* install).
    2. Run ``install_cmd`` (default: ``uv tool install --force
       git+https://github.com/dream-achiever/workgraph``) via subprocess;
       a ``uv tool install --force <source>`` goes through the version-folder
       script (:func:`versioned_install_argv`, ADR-0108).
    3. On success, read the *new* version in a fresh subprocess
       (:func:`_read_fresh_version` — never trust the in-process value).
    4. If it changed: restart the watch LaunchAgent (stop, then start) so
       the new build actually takes effect, iff that LaunchAgent is
       installed. If it did not change, or the install failed: return
       without touching the running daemon.
    """
    argv = versioned_install_argv(
        list(install_cmd) if install_cmd is not None else list(_SELF_UPDATE_INSTALL_CMD)
    )
    previous_version = __version__
    _base().logger.info(
        "self-update: checking for a new build (current=%s)", previous_version
    )

    try:
        result = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=install_timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        detail = f"install command failed to run ({' '.join(argv)}): {exc}"
        _base().logger.warning("self-update: %s", detail)
        return cast(
            SelfUpdateResult,
            _base().SelfUpdateResult(
                updated=False,
                previous_version=previous_version,
                new_version=None,
                detail=detail,
            ),
        )

    if result.returncode != 0:
        detail = (
            f"install command exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:500]}"
        )
        _base().logger.warning("self-update: %s", detail)
        return cast(
            SelfUpdateResult,
            _base().SelfUpdateResult(
                updated=False,
                previous_version=previous_version,
                new_version=None,
                detail=detail,
            ),
        )

    new_version = _base()._read_fresh_version()
    if new_version is None:
        detail = "install command succeeded but could not confirm the new version"
        _base().logger.warning("self-update: %s", detail)
        return cast(
            SelfUpdateResult,
            _base().SelfUpdateResult(
                updated=False,
                previous_version=previous_version,
                new_version=None,
                detail=detail,
            ),
        )

    if new_version == previous_version:
        detail = f"already up to date ({previous_version})"
        _base().logger.info("self-update: %s", detail)
        return cast(
            SelfUpdateResult,
            _base().SelfUpdateResult(
                updated=False,
                previous_version=previous_version,
                new_version=new_version,
                detail=detail,
            ),
        )

    detail = f"updated {previous_version} -> {new_version}"
    _base().logger.info("self-update: %s", detail)

    restarted = False
    plat = _base().get_platform()
    if plat.name != "darwin":
        detail += " (restart skipped: daemon lifecycle is macOS-only)"
    else:
        try:
            if _base().launch_agent_installed(home=home, label=label):
                config, _config_path = _base().load_daemon_cli_config(
                    None, platform=plat
                )
                data_dir = resolve_data_dir(config, plat)
                _base().stop_daemon(data_dir, home=home, label=label)
                _base().start_daemon(home=home, label=label)
                restarted = True
                _base().logger.info("self-update: restarted daemon (label=%s)", label)
            else:
                _base().logger.info(
                    "self-update: no LaunchAgent installed under label=%s; "
                    "nothing to restart",
                    label,
                )
        except (RuntimeError, OSError) as exc:
            detail += f"; restart failed: {exc}"
            _base().logger.warning(
                "self-update: version changed but restart failed: %s", exc
            )

    return cast(
        SelfUpdateResult,
        _base().SelfUpdateResult(
            updated=True,
            previous_version=previous_version,
            new_version=new_version,
            detail=detail,
            restarted=restarted,
        ),
    )


def _base() -> Any:
    from workgraph import daemon as base

    return base
