# SPDX-License-Identifier: Apache-2.0
"""Recommended IDE extensions per connection kind (product plan B4.5, C8).

``agents connections extensions`` lists, for the kinds in the connection
registry, the VS Code-family extensions that can browse them, and installs
the missing ones into every editor and every extra profile:

- editors found by their command-line tool (``code``, ``cursor``,
  ``windsurf``, ``codium``) with their default extensions folder;
- extra profiles started with ``--user-data-dir`` (``~/CursorProfiles/<name>/``
  with ``user-data/`` and ``extensions/``), installed with
  ``--extensions-dir`` and ``--user-data-dir``.

An extension already present in a folder (``<id>-<version>``) is not planned
again. Dry run unless ``yes``.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.connections import load_connections
from workgraph.agents.context import HubPaths

# kind -> extension ids (publisher.name, lower case)
RECOMMENDED: dict[str, tuple[str, ...]] = {
    "mysql": ("mtxr.sqltools", "mtxr.sqltools-driver-mysql"),
    "mariadb": ("mtxr.sqltools", "mtxr.sqltools-driver-mysql"),
    "postgres": ("mtxr.sqltools", "mtxr.sqltools-driver-pg"),
    "mssql": ("mtxr.sqltools", "mtxr.sqltools-driver-mssql"),
    "mongodb": ("mongodb.mongodb-vscode",),
    "redis": ("redis.redis-for-vscode",),
    "kafka": ("jeppeandersen.vscode-kafka",),
    "opensearch": ("cweijan.vscode-database-client2",),
    "elasticsearch": ("cweijan.vscode-database-client2",),
    "grafana": ("grafana.grafana-vscode",),
    "prometheus": (),
    "cloudwatch-logs": ("amazonwebservices.aws-toolkit-vscode",),
}
# (label, CLI, default extensions folder relative to home)
EDITORS = (
    ("VS Code", "code", ".vscode/extensions"),
    ("Cursor", "cursor", ".cursor/extensions"),
    ("Windsurf", "windsurf", ".windsurf/extensions"),
    ("VSCodium", "codium", ".vscode-oss/extensions"),
)
PROFILE_ROOTS = (("Cursor", "cursor", "CursorProfiles"),)


@dataclass(frozen=True, slots=True)
class Target:
    label: str
    cli: str
    extensions_dir: Path
    user_data_dir: Path | None = None  # set for extra profiles

    def argv(self, ext: str) -> list[str]:
        out = [self.cli]
        if self.user_data_dir is not None:
            out += [
                "--extensions-dir",
                str(self.extensions_dir),
                "--user-data-dir",
                str(self.user_data_dir),
            ]
        return [*out, "--install-extension", ext]


@dataclass(frozen=True, slots=True)
class Step:
    target: Target
    extension: str

    @property
    def argv(self) -> list[str]:
        return self.target.argv(self.extension)


def recommended(kinds: set[str]) -> list[str]:
    seen: list[str] = []
    for kind in sorted(kinds):
        for ext in RECOMMENDED.get(kind, ()):
            if ext not in seen:
                seen.append(ext)
    return seen


def installed(folder: Path) -> set[str]:
    """Extension ids in a folder (``publisher.name-1.2.3``)."""
    if not folder.is_dir():
        return set()
    out = set()
    for child in folder.iterdir():
        if child.is_dir():
            base, _, version = child.name.rpartition("-")
            out.add((base if version[:1].isdigit() else child.name).lower())
    return out


def targets(
    paths: HubPaths, which: Callable[[str], str | None] | None = None
) -> list[Target]:
    which = which or shutil.which
    home = paths.home
    out: list[Target] = []
    for label, cli, rel in EDITORS:
        if which(cli):
            out.append(Target(label, cli, home / rel))
    for label, cli, root in PROFILE_ROOTS:
        if not which(cli):
            continue
        for profile in sorted((home / root).glob("*/")):
            user_data, exts = profile / "user-data", profile / "extensions"
            if user_data.is_dir():
                out.append(Target(f"{label} ({profile.name})", cli, exts, user_data))
    return out


def install_plan(
    paths: HubPaths,
    *,
    kinds: set[str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[Step]:
    """Missing recommended extensions for every editor and profile."""
    if kinds is None:
        kinds = {str(c.get("kind")) for c in load_connections(paths).values()}
    wanted = recommended(kinds)
    steps: list[Step] = []
    for target in targets(paths, which):
        have = installed(target.extensions_dir)
        steps.extend(Step(target, ext) for ext in wanted if ext not in have)
    return steps


Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, check=False, timeout=300
    )


def install(
    plan: list[Step], run: Runner = _run, *, yes: bool = False
) -> tuple[list[str], int]:
    """(report lines, failures). Without ``yes`` nothing runs."""
    lines: list[str] = []
    failures = 0
    for step in plan:
        shown = " ".join(step.argv)
        if not yes:
            lines.append(f"would run: {shown}")
            continue
        done = run(step.argv)
        if done.returncode == 0:
            lines.append(f"installed {step.extension} into {step.target.label}")
        else:
            failures += 1
            err = (done.stderr or "").strip().splitlines()
            lines.append(
                f"failed {step.extension} in {step.target.label}: "
                f"{err[0][:120] if err else f'exit {done.returncode}'}"
            )
    return lines, failures
