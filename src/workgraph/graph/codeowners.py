# SPDX-License-Identifier: Apache-2.0
"""Repo-level CODEOWNERS ownership (Investigation 037).

Read-only: resolves each repo's own catch-all (bare ``*``) owner from
whichever ``CODEOWNERS`` file GitHub itself would read first, for display
alongside ``workgraph_blast_radius``/``workgraph_coupled_repos`` output.

v1 scope, per Investigation 037: only the last bare ``*`` pattern is
resolved (GitHub's own last-match-wins precedence, applied to the one
pattern that matters for a repo-level default). No general gitignore-glob
matching against arbitrary paths, no ``[Section Name]``/approval-count
syntax, no per-edge attachment, no enforcement.
"""

from __future__ import annotations

from pathlib import Path

# GitHub's own precedence order: it reads only the first of these that
# exists and never merges across locations.
_CODEOWNERS_LOCATIONS = ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS")


def _find_codeowners_file(repo_root: Path) -> Path | None:
    for rel in _CODEOWNERS_LOCATIONS:
        candidate = repo_root / rel
        if candidate.is_file():
            return candidate
    return None


def resolve_repo_owner(repo_root: Path) -> str | None:
    """Resolve ``repo_root``'s default owner(s): the last bare ``*`` line.

    Returns ``None`` when no ``CODEOWNERS`` file exists in any of the three
    GitHub-recognized locations, or the file that does exist has no bare
    ``*`` pattern (a repo with only narrower patterns has no repo-level
    default to report).
    """
    path = _find_codeowners_file(repo_root)
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    owner: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pattern, owners = parts[0], parts[1:]
        if pattern == "*":
            owner = " ".join(owners)
    return owner
