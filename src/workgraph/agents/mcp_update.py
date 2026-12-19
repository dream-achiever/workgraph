# SPDX-License-Identifier: Apache-2.0
"""Keep the locally installed official MCP packages current (ADR-0045).

``~/.mcp/node`` holds the npm packages the launcher scripts in ``~/.mcp/bin``
run (filesystem, memory, sequential-thinking, playwright, mcp-remote). Hosted
official servers (Atlassian, Figma, Postman, Context7, AWS Knowledge, GitLab)
update on the vendor's side and need nothing here; codegraph and graphify are
handled by ``workgraph update`` (ADR-0039).

Supply-chain limits, because this installs code that agents then run:

- only packages in :data:`OFFICIAL` (name prefixes); anything else is reported;
- only a newer release within the **same major** version; a major bump is
  reported and left for the developer;
- ``--ignore-scripts`` (no install scripts) and exact version pins;
- ``package.json`` and the lock file are backed up first and restored if npm
  fails, so a bad update cannot leave the servers broken.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.context import SyncContext
from workgraph.state import write_bytes_atomic

OFFICIAL = ("@modelcontextprotocol/", "@playwright/mcp", "mcp-remote")
TIMEOUT = 180


@dataclass
class PackageUpdate:
    name: str
    current: str
    latest: str
    action: str  # "upgrade" | "major" | "skipped"


def node_dir(ctx: SyncContext) -> Path:
    return ctx.paths.mcp_dir / "node"


def find_npm(ctx: SyncContext) -> str | None:
    """``npm`` on PATH, else the newest nvm install, else Homebrew."""
    found = shutil.which("npm")
    if found:
        return found
    nvm = sorted(glob.glob(str(ctx.paths.home / ".nvm/versions/node/*/bin/npm")))
    candidates = [*nvm[-1:], "/opt/homebrew/bin/npm", "/usr/local/bin/npm"]
    return next((c for c in candidates if os.access(c, os.X_OK)), None)


def _major(version: str) -> str:
    return version.split(".", 1)[0].lstrip("v")


def is_official(name: str) -> bool:
    return name.startswith(OFFICIAL)


def plan_updates(outdated: dict[str, dict[str, str]]) -> list[PackageUpdate]:
    plan = []
    for name, info in sorted(outdated.items()):
        current, latest = info.get("current", ""), info.get("latest", "")
        if not current or not latest or current == latest:
            continue
        if not is_official(name):
            action = "skipped"
        elif _major(current) == _major(latest):
            action = "upgrade"
        else:
            action = "major"
        plan.append(PackageUpdate(name, current, latest, action))
    return plan


def update_mcp_packages(ctx: SyncContext, *, apply: bool = True) -> list[PackageUpdate]:
    """Check (and, with ``apply``, install) newer official MCP packages."""
    folder = node_dir(ctx)
    if not (folder / "package.json").is_file():
        ctx.log(f"{'mcp-update':10} no ~/.mcp/node; nothing to do")
        return []
    npm = find_npm(ctx)
    if npm is None:
        ctx.warn("mcp-update: npm not found; local MCP packages not checked")
        return []
    env = {**os.environ, "PATH": f"{Path(npm).parent}:{os.environ.get('PATH', '')}"}
    result = ctx.run(
        [npm, "outdated", "--json", "--prefix", str(folder)], env=env, timeout=TIMEOUT
    )
    # npm exits 1 when something is outdated; the JSON is still on stdout.
    try:
        outdated = json.loads(result.stdout) if result.stdout.strip() else {}
    except ValueError:
        ctx.warn("mcp-update: could not read `npm outdated` output (offline?)")
        return []
    plan = plan_updates(outdated if isinstance(outdated, dict) else {})
    for item in plan:
        ctx.log(
            f"mcp-update {item.name} {item.current} -> {item.latest}: {item.action}"
        )
        if item.action == "major":
            ctx.warn(
                f"mcp-update: {item.name} has new major {item.latest}; update by hand"
            )
    todo = [p for p in plan if p.action == "upgrade"]
    if not todo or not apply or ctx.dry_run:
        for item in todo:
            ctx.change(
                f"mcp-update: {item.name} {item.current} -> {item.latest} (pending)"
            )
        return plan
    files = [folder / "package.json", folder / "package-lock.json"]
    saved = {f: f.read_bytes() for f in files if f.is_file()}
    for f in saved:
        ctx.backup(f)
    specs = [f"{p.name}@{p.latest}" for p in todo]
    done = ctx.run(
        [npm, "install", "--save-exact", "--ignore-scripts", "--no-audit", "--no-fund",
         "--prefix", str(folder), *specs],
        env=env, timeout=TIMEOUT * 3,
    )  # fmt: skip
    if done.returncode != 0:
        for f, data in saved.items():
            write_bytes_atomic(f, data)
        ctx.run(
            [npm, "ci", "--ignore-scripts", "--prefix", str(folder)],
            env=env,
            timeout=TIMEOUT * 3,
        )
        ctx.warn(
            f"mcp-update: npm install failed, restored ({done.stderr.strip()[:100]})"
        )
        for item in todo:
            item.action = "skipped"
        return plan
    for item in todo:
        ctx.change(f"mcp-update: {item.name} {item.current} -> {item.latest}")
    return plan
