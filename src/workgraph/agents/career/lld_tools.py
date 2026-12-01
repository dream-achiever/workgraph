# SPDX-License-Identifier: Apache-2.0
"""Optional linters for ``career lld review``: ruff (Python), PMD (Java) (ADR-0093 §7).

Neither tool is required. When one is on ``PATH`` its findings are added to
the AST findings, mapped to the same buckets; when it is missing the review
says how to install it and goes on. Both are run through an injected ``run``
(``subprocess.run``-shaped) so tests use canned JSON.

Formats, verified against the tools' own output and docs (2026-12-01):

- ``ruff check --no-cache --isolated --select E,F,B,C90 --output-format json PATH``
  prints a JSON list of ``{"code", "message", "filename", "location": {"row",
  "column"}, ...}``; exit 1 means findings, not failure.
- PMD 7: ``pmd check -d DIR -R category/java/design.xml -f json --no-progress
  --no-fail-on-violation`` (docs.pmd-code.org, CLI reference and Java design
  rules page; the PMD 6 ``rulesets/java/design.xml`` path is gone in PMD 7).
  JSON: ``{"formatVersion", "pmdVersion", "files": [{"filename",
  "violations": [{"beginline", "rule", "ruleset", "priority",
  "description"}]}]}``. Exit 4 means violations (when not suppressed).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.career.lld_solid import Finding

Run = Callable[..., Any]
Which = Callable[[str], str | None]
TIMEOUT = 300
RUFF_SELECT = "E,F,B,C90"
RUFF_HINT = "ruff not found; install with: brew install ruff (or: uv tool install ruff)"
PMD_HINT = "pmd not found; install with: brew install pmd"

# ruff codes that map to a bucket; the rest count as hygiene
RUFF_BUCKET = {"C901": "complexity", "B006": "hygiene", "E722": "hygiene"}
# PMD design rules -> bucket
PMD_BUCKET = {
    "GodClass": "S",
    "TooManyMethods": "S",
    "TooManyFields": "S",
    "ExcessiveImports": "S",
    "DataClass": "S",
    "ExcessivePublicCount": "I",
    "ExcessiveParameterList": "I",
    "CouplingBetweenObjects": "D",
    "LooseCoupling": "D",
    "LawOfDemeter": "D",
    "LoosePackageCoupling": "D",
    "SwitchDensity": "O",
    "UselessOverridingMethod": "L",
    "CyclomaticComplexity": "complexity",
    "CognitiveComplexity": "complexity",
    "NPathComplexity": "complexity",
    "NcssCount": "complexity",
    "AvoidDeeplyNestedIfStmts": "complexity",
}


def _rel(name: str, root: Path) -> str:
    try:
        return str(Path(name).resolve().relative_to(root.resolve()))
    except ValueError:
        return name


def parse_ruff(text: str, root: Path) -> list[Finding]:
    """Findings from ``ruff --output-format json`` text."""
    try:
        rows = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        code = str(r.get("code") or "ruff")
        loc = r.get("location") or {}
        out.append(
            Finding(
                f"ruff:{code}",
                RUFF_BUCKET.get(code, "hygiene"),
                _rel(str(r.get("filename") or ""), root),
                int(loc.get("row") or 0),
                str(r.get("message") or ""),
                1.0,
                "ruff",
            )
        )
    return out


def parse_pmd(text: str, root: Path) -> list[Finding]:
    """Findings from PMD's ``-f json`` report (priority 1-2 cost 2, else 1)."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return []
    out = []
    for f in (data.get("files") or []) if isinstance(data, dict) else []:
        name = _rel(str(f.get("filename") or ""), root)
        for v in f.get("violations") or []:
            rule = str(v.get("rule") or "pmd")
            prio = int(v.get("priority") or 5)
            out.append(
                Finding(
                    f"pmd:{rule}",
                    PMD_BUCKET.get(rule, "hygiene"),
                    name,
                    int(v.get("beginline") or 0),
                    str(v.get("description") or ""),
                    2.0 if prio <= 2 else 1.0,
                    "pmd",
                )
            )
    return out


def ruff(
    root: Path, run: Run = subprocess.run, which: Which = shutil.which
) -> tuple[list[Finding], str]:
    """(findings, note); the note says why there are none (missing, failed)."""
    exe = which("ruff")
    if not exe:
        return [], RUFF_HINT
    cmd = [
        exe,
        "check",
        "--no-cache",
        "--isolated",
        "--select",
        RUFF_SELECT,
        "--output-format",
        "json",
        str(root),
    ]
    try:
        proc = run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"ruff failed: {exc}"
    if proc.returncode not in (0, 1):
        return [], f"ruff failed (exit {proc.returncode}): {(proc.stderr or '')[:200]}"
    found = parse_ruff(proc.stdout, root)
    return found, f"ruff: {len(found)} finding(s)"


def pmd(
    root: Path, run: Run = subprocess.run, which: Which = shutil.which
) -> tuple[list[Finding], str]:
    exe = which("pmd")
    if not exe:
        return [], PMD_HINT
    cmd = [
        exe,
        "check",
        "-d",
        str(root),
        "-R",
        "category/java/design.xml",
        "-f",
        "json",
        "--no-progress",
        "--no-fail-on-violation",
    ]
    try:
        proc = run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"pmd failed: {exc}"
    if proc.returncode not in (0, 4):
        return [], f"pmd failed (exit {proc.returncode}): {(proc.stderr or '')[:200]}"
    found = parse_pmd(proc.stdout, root)
    return found, f"pmd: {len(found)} finding(s)"


def java_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root] if root.suffix == ".java" else []
    return sorted(p for p in root.rglob("*.java") if ".git" not in p.parts)
