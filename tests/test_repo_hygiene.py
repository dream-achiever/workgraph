# SPDX-License-Identifier: Apache-2.0
"""No developer's absolute home path in tracked files (plan item E8).

workgraph is published for everyone; field notes once committed one
developer's home paths, workspace layout and internal hostnames into ~30
docs. Write ``~/...`` or ``<repo>/...`` instead. A path that must stay (for
example a test that is *about* such paths) goes in :data:`ALLOWED` with the
reason.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Built from parts so this file does not match its own pattern.
_USER = r"[a-z][a-z0-9._-]{1,31}"
HOME_PATH = re.compile(
    "(?:" + "/Us" + f"ers/{_USER}/" + "|" + "/ho" + f"me/{_USER}/" + "|"
    r"[A-Za-z]:\\\\?" + "Us" + f"ers\\\\{_USER}\\\\" + ")"
)
# Generic placeholders that are not anyone's real home.
_PLACEHOLDER_USERS = {"me", "you", "user", "username", "dev", "example", "runner"}
ALLOWED: dict[str, str] = {
    # "path": "reason",
}
SKIP_SUFFIXES = {".lock", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".pdf"}


def _tracked_files() -> list[Path]:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [ROOT / p for p in out.split("\0") if p]


def _is_placeholder(match: str) -> bool:
    user = re.split(r"[/\\]+", match.strip("/\\"))[1 if ":" not in match else 2]
    return user.lower() in _PLACEHOLDER_USERS


def test_no_absolute_home_paths_in_tracked_files() -> None:
    offenders: list[str] = []
    for path in _tracked_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel in ALLOWED or path.suffix in SKIP_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in HOME_PATH.findall(line):
                if not _is_placeholder(match):
                    offenders.append(f"{rel}:{lineno}: {match}")
    assert not offenders, (
        "absolute home paths in tracked files (write ~/... instead, or add "
        "the file to ALLOWED with a reason):\n" + "\n".join(offenders[:50])
    )


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("see " + "/Us" + "ers/alice/repo", True),
        ("see " + "/ho" + "me/bob/.config", True),
        ("C:\\" + "Us" + "ers\\carol\\x", True),
        ("see ~/repo and /usr/local/bin", False),
        ("/Us" + "ers/me/project is a placeholder", False),
    ],
)
def test_pattern(text: str, flagged: bool) -> None:
    hits = [m for m in HOME_PATH.findall(text) if not _is_placeholder(m)]
    assert bool(hits) is flagged
