# SPDX-License-Identifier: Apache-2.0
"""Pre-commit guard configuration: shipped defaults plus the repo's file (ADR-0074)."""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

REPO_CONFIG = ".workgraph/precommit.json"
SCANNERS = ("builtin", "gitleaks")


@dataclass
class Config:
    scanner: str = "builtin"
    baseline: str = ".workgraph/secrets-baseline.json"
    gitleaks_config: str = ".gitleaks.toml"
    refuse: list[tuple[str, str]] = field(default_factory=list)
    allow: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def refusal(self, path: str) -> str:
        """Why ``path`` may not be committed, or ''."""
        if any(_match(path, g) for g in self.allow):
            return ""
        for glob, why in self.refuse:
            if _match(path, glob):
                return why
        return ""


def _match(path: str, glob: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if "/" in glob:
        return fnmatch.fnmatchcase(path, glob) or fnmatch.fnmatchcase("/" + path, glob)
    return fnmatch.fnmatchcase(name.lower(), glob.lower())


def _defaults() -> dict[str, Any]:
    text = (
        files("workgraph.agents.precommit").joinpath("defaults.json").read_text("utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


def _rules(raw: Any) -> list[tuple[str, str]]:
    out = []
    for row in raw if isinstance(raw, list) else []:
        if isinstance(row, dict) and isinstance(row.get("glob"), str):
            out.append((row["glob"], str(row.get("why") or "refused by name")))
        elif isinstance(row, str):
            out.append((row, "refused by name"))
    return out


def load(root: Path) -> Config:
    """Defaults, then the repo's ``.workgraph/precommit.json`` (lists are added)."""
    data = _defaults()
    conf = Config(
        scanner=str(data["scanner"]),
        baseline=str(data["baseline"]),
        gitleaks_config=str(data["gitleaks_config"]),
        refuse=_rules(data.get("refuse_names")),
        allow=[str(a) for a in data.get("allow_names") or []],
    )
    path = root / REPO_CONFIG
    if not path.is_file():
        return conf
    try:
        repo = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(repo, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as exc:
        conf.problems.append(f"{REPO_CONFIG}: {exc}; using the defaults")
        return conf
    for key in ("scanner", "baseline", "gitleaks_config"):
        if isinstance(repo.get(key), str):
            setattr(conf, key, repo[key])
    conf.refuse += _rules(repo.get("refuse_names"))
    conf.allow += [str(a) for a in repo.get("allow_names") or [] if isinstance(a, str)]
    if conf.scanner not in SCANNERS:
        conf.problems.append(
            f"{REPO_CONFIG}: scanner {conf.scanner!r} is not one of "
            + ", ".join(SCANNERS)
        )
    return conf
