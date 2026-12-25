# SPDX-License-Identifier: Apache-2.0
"""Generate a ready-to-paste ``workgraph`` MCP entry (Investigation 025, (e)).

Resolves the actual absolute command for however ``workgraph`` is installed
on *this* machine (see :func:`workgraph.daemon.resolve_workgraph_executable`)
instead of a user hand-typing a project ``.venv/bin/workgraph`` path into
``mcp.json``. Sidesteps the GUI-launched-process PATH question entirely: the
resolution happens once, at generation time, not at MCP-server-spawn time.

Deliberately out of scope (Investigation 025 / this session's brief):

- No ``--config``/``WORKGRAPH_CONFIG`` parent-directory auto-discovery.
  ``config``/``group`` here are explicit caller-supplied input only.
- No ``WORKGRAPH_DATA_DIR`` in the generated entry, ever, and no flag to add
  it. The real deployed asymmetry (present in one project's root config,
  intentionally absent from the four member-repo configs added for
  Investigation 024) is left as-is; this generator matches the more common
  member-repo case (omit, fall back to the platform default, avoiding an
  explicit-override split-brain — the R17 failure class) rather than
  guessing at a data_dir override.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from workgraph.daemon import resolve_workgraph_executable
from workgraph.state import write_text_atomic


def generate_workgraph_entry(
    *, config: Path | None, group: str | None
) -> dict[str, object]:
    """Build the ``{"command": ..., "args": [...], "env": {...}}`` entry.

    ``config``, if given, is resolved to an absolute path once here (caller-
    supplied, not discovered) and set both as ``--config`` and
    ``WORKGRAPH_CONFIG`` (matching every real deployed config to date).
    ``group``, if given, becomes ``WORKGRAPH_GROUP``. Neither is required —
    omitting ``config`` produces the genuinely-dynamic single-repo shape that
    relies on ``load_watch_config``'s existing cwd ``.workgraph.toml``
    discovery, already dynamic and not touched here.
    """
    command, *leading_args = resolve_workgraph_executable()
    args: list[str] = [*leading_args, "mcp"]
    env: dict[str, str] = {}
    if config is not None:
        resolved_config = str(config.expanduser().resolve())
        args += ["--config", resolved_config]
        env["WORKGRAPH_CONFIG"] = resolved_config
    if group is not None:
        env["WORKGRAPH_GROUP"] = group
    entry: dict[str, object] = {"command": command, "args": args}
    if env:
        entry["env"] = env
    return entry


def _looks_like_jsonc(text: str) -> bool:
    """True if ``text`` likely contains ``//`` or ``/* */`` comments.

    Cursor's own ``mcp.json`` is hand-edited as "JSON with Comments" in
    practice; a naive ``json.load``/``json.dump`` round-trip would silently
    strip any comments present. Conservative heuristic: blank out the
    contents of double-quoted strings first (so a value like
    ``"https://…"`` doesn't look like a comment marker), then check what's
    left for comment syntax. Good enough to catch the common case and err
    toward refusing a write rather than guessing.
    """
    without_strings = re.sub(r'"(?:\\.|[^"\\])*"', '""', text)
    return "//" in without_strings or "/*" in without_strings


@dataclass(frozen=True)
class MergeResult:
    """Outcome of :func:`merge_workgraph_entry_into_mcp_json`."""

    written: bool
    reason: str | None = None


def merge_workgraph_entry_into_mcp_json(
    target: Path, entry: dict[str, object]
) -> MergeResult:
    """Merge ``entry`` under ``mcpServers.workgraph`` in ``target``.

    Leaves every sibling key (e.g. an existing ``codegraph`` entry)
    untouched. Creates a minimal ``{"mcpServers": {"workgraph": ...}}`` file
    if ``target`` doesn't exist yet. Refuses (``written=False``) rather than
    writing if ``target`` looks like JSONC, is not valid JSON, or its
    top-level/``mcpServers`` shape isn't a plain object — callers should
    print the generated snippet instead in every refusal case.
    """
    if target.exists():
        text = target.read_text(encoding="utf-8")
        if _looks_like_jsonc(text):
            return MergeResult(
                written=False,
                reason=(
                    f"{target} appears to contain JSON-with-Comments "
                    "(// or /* */); refusing to write via a plain "
                    "json.load/json.dump round-trip, which would silently "
                    "strip them. Paste the printed snippet in by hand."
                ),
            )
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            return MergeResult(written=False, reason=f"{target}: invalid JSON: {exc}")
        if not isinstance(data, dict):
            return MergeResult(
                written=False,
                reason=f"{target}: top-level JSON value is not an object",
            )
    else:
        data = {}

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return MergeResult(
            written=False,
            reason=f"{target}: 'mcpServers' is not a JSON object",
        )
    servers["workgraph"] = entry
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, json.dumps(data, indent=2) + "\n")
    return MergeResult(written=True)
