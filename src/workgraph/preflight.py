# SPDX-License-Identifier: Apache-2.0
"""``workgraph preflight``: what should not go into this commit (ADR-0053).

Read-only. It never stages, unstages, commits or pushes. It reports:

- **secrets** in added lines of the diff (staged with ``--staged``, else the
  working tree against HEAD), using the same patterns as the agent-hub secret
  scan: well-known token prefixes, private keys, credentials inside URLs, and
  ``password=``/``token:``-style assignments of a literal value. Each finding
  names file, line and rule — never the value.
- **tracked build outputs**: files under ``target/``, ``build/``, ``dist/``,
  ``node_modules/``, ``__pycache__/`` or ending in ``.class``/``.pyc``, which
  are almost always committed by accident.

Exit 1 when anything is found, so it can run from a pre-commit hook.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from workgraph.agents.secrets import URL_CREDENTIALS_RE, VALUE_RE, is_reference

_ASSIGN_RE = re.compile(
    r"(?i)\b(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|"
    r"client[_-]?secret)\b[\"']?\s*[:=]\s*[\"']?([^\s\"',;]{6,})"
)
_BUILD_RE = re.compile(
    r"(^|/)(target|build|dist|node_modules|__pycache__|\.gradle|out)/|"
    r"\.(class|pyc|pyo|o|so|dylib|jar|war)$|(^|/)\.DS_Store$"
)
_SKIP_FILES = re.compile(r"(\.lock|lock\.json|\.min\.js|\.svg)$")


@dataclass(frozen=True, slots=True)
class PreflightFinding:
    kind: str  # "secret" | "build-output"
    path: str
    line: int
    rule: str


def _git(repo: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *argv],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if done.returncode != 0:
        raise ValueError(done.stderr.strip()[:200] or f"git {argv[0]} failed")
    return done.stdout


def secret_rule(line: str) -> str | None:
    """Name of the rule a line breaks, or None."""
    if VALUE_RE.search(line):
        return "known token or private key"
    match = URL_CREDENTIALS_RE.search(line)
    if match and not is_reference(match.group(1)):
        return "credentials in a URL"
    match = _ASSIGN_RE.search(line)
    if (
        match
        and not is_reference(match.group(3))
        and not re.match(
            r"^(true|false|null|none|changeme|example|placeholder|xxx+|\*+)$",
            match.group(3),
            re.I,
        )
    ):
        return f"literal {match.group(1).lower()} value"
    return None


def scan_diff(diff: str) -> list[PreflightFinding]:
    out: list[PreflightFinding] = []
    path, line_no = "", 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else raw[4:]
            continue
        if raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            line_no = int(match.group(1)) - 1 if match else 0
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            line_no += 1
            if path and not _SKIP_FILES.search(path):
                rule = secret_rule(raw[1:])
                if rule:
                    out.append(PreflightFinding("secret", path, line_no, rule))
        elif not raw.startswith("-"):
            line_no += 1
    return out


def run_preflight(repo: Path, *, staged: bool) -> list[PreflightFinding]:
    args = ["diff", "--no-color", "--unified=0"]
    args.append("--cached" if staged else "HEAD")
    findings = scan_diff(_git(repo, *args))
    tracked = _git(repo, "ls-files", "-z").split("\0")
    findings += [
        PreflightFinding("build-output", p, 0, "tracked build output")
        for p in tracked
        if p and _BUILD_RE.search(p)
    ]
    return findings
