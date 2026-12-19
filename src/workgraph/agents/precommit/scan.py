# SPDX-License-Identifier: Apache-2.0
"""What the pre-commit guard checks (ADR-0074): names, secrets, baseline.

Findings never carry a value: a secret is named by file, line and rule, and
the baseline keeps a SHA-256 fingerprint of path, rule and line text.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.hub.preflight import secret_rule
from workgraph.agents.precommit.config import Config
from workgraph.state import write_text_atomic

_SKIP = re.compile(r"(\.lock|lock\.json|\.min\.js|\.svg|\.map)$")
MAX_FILE_BYTES = 2_000_000


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    fingerprint: str

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "line": self.line,
            "rule": self.rule,
            "fingerprint": self.fingerprint,
        }


# whole-repo secret scan; past this the commit is refused with a message
GITLEAKS_TIMEOUT_S = 600


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120,
        check=False,
    )


def fingerprint(path: str, rule: str, text: str) -> str:
    digest = hashlib.sha256(f"{path}\0{rule}\0{text.strip()}".encode()).hexdigest()
    return digest[:32]


def staged_paths(root: Path) -> list[str]:
    out = git(
        root, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"
    ).stdout
    return [p for p in out.split("\0") if p]


def name_refusals(root: Path, conf: Config) -> list[tuple[str, str]]:
    return [(p, why) for p in staged_paths(root) if (why := conf.refusal(p))]


def scan_staged(root: Path) -> list[Finding]:
    """Secrets on lines this commit adds (built-in rules)."""
    diff = git(
        root, "diff", "--cached", "--no-color", "--unified=0", "--diff-filter=ACMR"
    )
    out: list[Finding] = []
    path, line_no = "", 0
    for raw in diff.stdout.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
            continue
        if raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            line_no = int(match.group(1)) - 1 if match else 0
            continue
        if raw.startswith("+"):
            line_no += 1
            text = raw[1:]
            if path and not _SKIP.search(path) and (rule := secret_rule(text)):
                out.append(Finding(path, line_no, rule, fingerprint(path, rule, text)))
    return out


def scan_tree(root: Path) -> list[Finding]:
    """Secrets in every tracked text file (for a baseline review)."""
    out: list[Finding] = []
    for rel in git(root, "ls-files", "-z").stdout.split("\0"):
        if not rel or _SKIP.search(rel):
            continue
        path = root / rel
        try:
            if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:4096]:
            continue  # binary
        for number, text in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if rule := secret_rule(text):
                out.append(Finding(rel, number, rule, fingerprint(rel, rule, text)))
    return out


def load_baseline(root: Path, conf: Config) -> set[str]:
    path = root / conf.baseline
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    rows = data.get("findings") if isinstance(data, dict) else None
    return {
        str(r["fingerprint"])
        for r in rows or []
        if isinstance(r, dict) and r.get("fingerprint")
    }


def write_baseline(root: Path, conf: Config, findings: list[Finding]) -> Path:
    path = root / conf.baseline
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 1,
        "_doc": "Reviewed secret-scan findings (ADR-0074). Fingerprints only, never "
        "values. Each entry is accepted by a person; a real secret still needs "
        "rotation.",
        "written_on": clock.today().isoformat(),
        "findings": [
            f.to_json() for f in sorted(findings, key=lambda f: (f.path, f.line))
        ],
    }
    write_text_atomic(path, json.dumps(data, indent=2) + "\n")
    return path


def run_gitleaks(root: Path, conf: Config) -> tuple[bool, str]:
    """``(ok, message)``. A missing scanner is not ok."""
    exe = shutil.which("gitleaks")
    if exe is None:
        return False, (
            "gitleaks is configured as the scanner but is not on PATH, so staged "
            "changes cannot be scanned (macOS: brew install gitleaks)"
        )
    argv = [
        exe,
        "git",
        "--pre-commit",
        "--staged",
        "--redact",
        "--no-banner",
        "--log-level",
        "warn",
    ]
    if (root / conf.gitleaks_config).is_file():
        argv += ["--config", conf.gitleaks_config]
    if (root / conf.baseline).is_file() and conf.baseline.endswith(".json"):
        argv += ["--baseline-path", conf.baseline]
    try:
        proc = subprocess.run(
            [*argv, "--verbose", "."],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=GITLEAKS_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False, f"gitleaks did not finish in {GITLEAKS_TIMEOUT_S}s"
    if proc.returncode == 0:
        return True, ""
    return False, (proc.stdout + proc.stderr).strip()[-4000:] or "gitleaks failed"
