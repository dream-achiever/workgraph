# SPDX-License-Identifier: Apache-2.0
"""Secret files at server launch (product plan B4.2).

Some MCP servers take a secret as a *file*: a TLS client certificate and key, a
CA bundle, a kubeconfig, a service-account JSON. ``env_from`` (ADR-0050) puts a
value in an environment variable; this module puts a value in a file and the
file's path in the environment variable.

A registry entry says::

    "files_from": {
        "MDB_MCP_TLS_CERT_FILE": "file:git:~/src/certs@v3:qa/client.pem",
        "KUBECONFIG": "file:keychain:kube/qa"
    }

References:

- ``file:git:<repo-path>@<ref>:<path-in-repo>`` — read with
  ``git -C <repo> show <ref>:<path>``. The working tree is never checked out
  or changed, so a branch switch in that repo cannot change what the server
  gets, and nothing is written into the repo.
- ``file:keychain:<service>/<account>`` — read through the built-in macOS
  Keychain provider (``secrets.resolve_reference``). ``security -w`` prints a
  value with line breaks as hex; that is decoded back.

:func:`materialise` writes each value to a ``0600`` file inside a private
``0700`` temporary folder (one per server start) and returns the environment
updates plus a ``cleanup`` callable. ``agents mcp run`` keeps the server
behind the in-process relay while files exist, so it can remove the folder
when the server exits. A folder left by a killed run is removed by the next
:func:`materialise` once its process is gone.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import resolve_reference

PREFIX = "file:"
DIR_PREFIX = "workgraph-mcp-"
_GIT_RE = re.compile(r"^git:(?P<repo>[^@]+)@(?P<ref>[^:]+):(?P<path>.+)$")
_KEYCHAIN_RE = re.compile(r"^keychain:(?P<service>[^/]+)(/(?P<account>.*))?$")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

BytesRunner = Callable[[list[str]], "subprocess.CompletedProcess[bytes]"]
TextRunner = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True, slots=True)
class FileRef:
    source: str  # "git" | "keychain"
    repo: str = ""
    ref: str = ""
    path: str = ""
    service: str = ""
    account: str = ""

    @property
    def basename(self) -> str:
        raw = Path(self.path).name if self.source == "git" else self.account
        return re.sub(r"[^A-Za-z0-9._-]+", "_", raw or self.service) or "value"


def is_file_reference(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def parse(ref: str) -> FileRef:
    """Parse a ``file:`` reference; raise ValueError naming the problem."""
    if not ref.startswith(PREFIX):
        raise ValueError(
            f"not a file reference: {ref!r} (file:git:... or file:keychain:...)"
        )
    body = ref[len(PREFIX) :]
    git = _GIT_RE.match(body)
    if git:
        repo, rev, path = git["repo"].strip(), git["ref"].strip(), git["path"].strip()
        if rev.startswith("-") or not re.fullmatch(r"[\w./@{}^~-]+", rev):
            raise ValueError(f"{ref}: unsafe git ref {rev!r}")
        if path.startswith("/") or ".." in Path(path).parts:
            raise ValueError(f"{ref}: path must be relative to the repo root")
        return FileRef("git", repo=repo, ref=rev, path=path)
    chain = _KEYCHAIN_RE.match(body)
    if chain:
        return FileRef(
            "keychain", service=chain["service"], account=chain["account"] or ""
        )
    raise ValueError(
        f"unsupported file reference {ref!r}: use file:git:<repo>@<ref>:<path> "
        "or file:keychain:<service>/<account>"
    )


def _run_bytes(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(argv, capture_output=True, check=False, timeout=60)


def _maybe_hex(value: str) -> bytes:
    """``security -w`` prints values with line breaks as hex digits."""
    text = value.strip()
    if len(text) % 2 == 0 and re.fullmatch(r"[0-9a-f]{16,}", text):
        try:
            raw = bytes.fromhex(text)
            decoded = raw.decode("utf-8")
        except ValueError:
            return value.encode()
        if "\n" in decoded:
            return raw
    return value.encode()


def read(
    paths: HubPaths,
    ref: str,
    *,
    run_bytes: BytesRunner = _run_bytes,
    run_text: TextRunner | None = None,
) -> bytes:
    """The content behind one reference. Errors never include the content."""
    parsed = parse(ref)
    if parsed.source == "git":
        repo = Path(parsed.repo).expanduser()
        if not repo.is_absolute():
            repo = paths.home / repo
        done = run_bytes(
            ["git", "-C", str(repo), "show", f"{parsed.ref}:{parsed.path}"]
        )
        if done.returncode != 0:
            lines = (done.stderr or b"").decode(errors="replace").strip().splitlines()
            reason = lines[0][:120] if lines else f"exit {done.returncode}"
            raise ValueError(f"file:git: {parsed.ref}:{parsed.path} ({reason})")
        return done.stdout
    spec = f"keychain:{parsed.service}" + (
        f"/{parsed.account}" if parsed.account else ""
    )
    value = (
        resolve_reference(paths, spec)
        if run_text is None
        else resolve_reference(paths, spec, run_text)
    )
    content = _maybe_hex(value)
    return content if content.endswith(b"\n") else content + b"\n"


def _sweep_stale(base: Path) -> None:
    """Remove folders left by runs whose process is gone (SIGKILL, crash)."""
    try:
        candidates = list(base.glob(f"{DIR_PREFIX}*"))
    except OSError:
        return
    for folder in candidates:
        match = re.match(rf"{DIR_PREFIX}(\d+)-", folder.name)
        try:
            mine = folder.is_dir() and folder.stat().st_uid == os.getuid()
        except OSError:
            continue
        if not match or not mine:
            continue
        pid = int(match.group(1))
        if pid == os.getpid() or _alive(pid):
            continue
        shutil.rmtree(folder, ignore_errors=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def materialise(
    paths: HubPaths,
    refs: Mapping[str, str],
    *,
    base_dir: Path | None = None,
    run_bytes: BytesRunner = _run_bytes,
    run_text: TextRunner | None = None,
) -> tuple[dict[str, str], Callable[[], None]]:
    """Write each reference to a 0600 file; return (env updates, cleanup).

    ``cleanup`` is idempotent. On any error the folder is removed before the
    ValueError propagates.
    """
    if not refs:
        return {}, lambda: None
    for var in refs:
        if not _ENV_RE.match(var):
            raise ValueError(f"files_from: {var!r} is not an environment variable name")
    base = base_dir or Path(tempfile.gettempdir())
    _sweep_stale(base)
    folder = Path(tempfile.mkdtemp(prefix=f"{DIR_PREFIX}{os.getpid()}-", dir=base))
    os.chmod(folder, 0o700)

    def cleanup() -> None:
        shutil.rmtree(folder, ignore_errors=True)

    env: dict[str, str] = {}
    try:
        for var, ref in refs.items():
            content = read(paths, ref, run_bytes=run_bytes, run_text=run_text)
            target = folder / f"{var}-{parse(ref).basename}"
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            env[var] = str(target)
    except BaseException:
        cleanup()
        raise
    return env, cleanup
