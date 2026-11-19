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

from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import URL_CREDENTIALS_RE, VALUE_RE, is_reference

_ASSIGN_RE = re.compile(
    r"(?i)\b(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|"
    r"client[_-]?secret)\b[\"']?\s*[:=]\s*[\"']?([^\s\"',;]{6,})"
)
# An unquoted value that is code, not a literal: a call or subscript
# (``os.environ[``, ``getenv(``) or a dotted name (``settings.api_token``).
_CODE_VALUE_RE = re.compile(r"[(\[]|^[A-Za-z_]\w*(\.[A-Za-z_]\w*)+$")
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
    quoted = match is not None and line[match.start(3) - 1 : match.start(3)] in (
        "'",
        '"',
    )
    if (
        match
        and not is_reference(match.group(3))
        and (quoted or not _CODE_VALUE_RE.search(match.group(3)))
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


# ---- pushed history (plan v4 D10.2, ADR-0066) -------------------------------------
@dataclass(frozen=True, slots=True)
class HistoryFinding:
    commit: str
    path: str
    rule: str
    branches: tuple[str, ...]

    @property
    def strong(self) -> bool:
        """A known token format or a URL password, not a heuristic assignment."""
        return self.rule in STRONG_RULES


STRONG_RULES = frozenset({"known token or private key", "credentials in a URL"})


def remote_refs(repo: Path) -> list[str]:
    """Remote-tracking branches (what has been pushed), without ``*/HEAD``."""
    out = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes")
    return [r for r in out.split() if r and not r.endswith("/HEAD")]


def _scan_log(log: str) -> list[tuple[str, str, str]]:
    """``git log -p`` output -> (commit, path, rule), first hit per pair."""
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    commit, path = "", ""
    for raw in log.splitlines():
        if raw.startswith("\0commit "):
            commit, path = raw.split()[1], ""
            continue
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
            continue
        if not commit or not path or not raw.startswith("+") or raw.startswith("+++"):
            continue
        if _SKIP_FILES.search(path):
            continue
        rule = secret_rule(raw[1:])
        if rule and (commit, path, rule) not in seen:
            seen.add((commit, path, rule))
            found.append((commit, path, rule))
    return found


def scan_history(
    repo: Path, *, since: str | None = None, max_branch_lookups: int = 50
) -> list[HistoryFinding]:
    """Secrets added in commits reachable from remote-tracking refs.

    Read-only: never fetches, never rewrites history. A finding names the commit,
    path and rule, never the value. ``since`` limits the scan to commits after
    that ref (``REF..remotes``).
    """
    refs = remote_refs(repo)
    if not refs:
        return []
    argv = ["log", "-p", "--no-color", "--unified=0", "--no-ext-diff",
            "--format=%x00commit %H", *refs]  # fmt: skip
    if since:
        argv += ["--not", since]
    out: list[HistoryFinding] = []
    for i, (commit, path, rule) in enumerate(_scan_log(_git(repo, *argv))):
        branches: tuple[str, ...] = ()
        if i < max_branch_lookups:
            text = _git(repo, "branch", "-r", "--contains", commit)
            branches = tuple(
                b.strip() for b in text.splitlines() if b.strip() and "->" not in b
            )
        out.append(HistoryFinding(commit, path, rule, branches))
    return out


def rotation_todos(
    repo: Path, findings: list[HistoryFinding], *, paths: HubPaths | None = None
) -> list[tuple[str, str]]:
    """One hub todo per (path, rule) for strong findings: rotate the secret.

    Heuristic findings (``password = ...`` style) are reported but open no todo,
    because test fixtures and examples match them too. Never rewrites history.
    """
    from workgraph.agents.todo import add_item

    paths = paths or HubPaths.default()
    groups: dict[tuple[str, str], list[HistoryFinding]] = {}
    for f in (f for f in findings if f.strong):
        groups.setdefault((f.path, f.rule), []).append(f)
    made = []
    for (path, rule), items in groups.items():
        commits = ", ".join(sorted({f.commit[:9] for f in items})[:5])
        branches = ", ".join(sorted({b for f in items for b in f.branches})[:5])
        title = f"Rotate a secret pushed in {repo.name}: {path}"[:120]
        why = (
            f"{rule} in pushed history (commits {commits}; remote branches "
            f"{branches or 'unknown'}). Rewriting history does not un-leak it."
        )
        command = (
            f"rotate the credential at its issuer, then keep the new one in a "
            f"git-ignored mode-600 file or the Keychain (repo {repo})"
        )
        iid, created = add_item(paths, title, command, why)
        made.append((iid, "created" if created else "already open"))
    return made
