# SPDX-License-Identifier: Apache-2.0
"""The filtered hub export a backup commits: which files go in, how each is
filtered (JSON, Markdown, secrets), and the export manifest.

Split out of :mod:`workgraph.agents.backup` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.backup_filter import _CODE_SECRET_RULES as _CODE_SECRET_RULES
from workgraph.agents.backup_filter import _DROP as _DROP
from workgraph.agents.backup_filter import _ITEM_RE as _ITEM_RE
from workgraph.agents.backup_filter import _REGEX_LITERAL_RE as _REGEX_LITERAL_RE
from workgraph.agents.backup_filter import _TEXT_SECRET_RULES as _TEXT_SECRET_RULES
from workgraph.agents.backup_filter import _WORD_EDGE_L as _WORD_EDGE_L
from workgraph.agents.backup_filter import _WORD_EDGE_R as _WORD_EDGE_R
from workgraph.agents.backup_filter import MAX_FILE as MAX_FILE
from workgraph.agents.backup_filter import Filter as Filter
from workgraph.agents.backup_filter import _level as _level
from workgraph.agents.backup_filter import _read_text as _read_text
from workgraph.agents.backup_filter import _regex_literal as _regex_literal
from workgraph.agents.backup_filter import _term_entries as _term_entries
from workgraph.agents.backup_filter import filter_json as filter_json
from workgraph.agents.backup_filter import filter_markdown as filter_markdown
from workgraph.agents.backup_filter import md_blocks as md_blocks
from workgraph.agents.backup_filter import scan_file as scan_file
from workgraph.agents.backup_filter import secret_hit_lines as secret_hit_lines
from workgraph.agents.backup_filter import term_pattern as term_pattern
from workgraph.agents.backup_filter import text_secret_hits as text_secret_hits
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

# Portable core: (path under home, kind).
#   doc     Markdown, soft-filtered by block       json   entries filtered
#   file    copied when clean                     tree   every clean file
#   skills  one folder per skill                  memory facts + rebuilt index
CORE: tuple[tuple[str, str], ...] = (
    (".agents/AGENTS.md", "doc"),
    (".agents/README.md", "doc"),
    (".agents/guides", "tree"),
    (".agents/chains.json", "json"),
    (".agents/hooks.json", "json"),
    (".agents/lessons/ledger.json", "json"),
    (".agents/todo/queue.json", "json"),
    (".agents/worklog", "tree"),
    (".agents/skills", "skills"),
    (".agents/memory", "memory"),
    (".agents/connections.json", "json"),
    (".agents/clients.toml", "file"),
    (".agents/doctor.json", "json"),
    (".agents/gate.json", "json"),
    (".agents/guard.json", "json"),
    (".agents/hub.json", "json"),
    (".agents/secret-providers.toml", "file"),
    (".mcp/servers.json", "json"),
    (".mcp/bin", "tree"),
)


# Never copied, whatever the config says.
NEVER = frozenset(
    {
        ".agents/backup-filter.json",
        ".agents/backup.json",
        ".agents/.backup-state.json",
        ".agents/employer.json",
    }
)


# Folders never copied, whatever the config says: career data (brag log,
# debriefs, mocks) is private and may hold employer material (ADR-0081).
NEVER_DIRS = (".agents/career/",)


# Retired skills (`agents skills archive|park`): a secret-looking value there
# leaves the file out instead of blocking the run (Export._leave_out_archived_secret).
ARCHIVE_DIR = ".agents/skills-archive/"


def never(rel: str) -> bool:
    return rel in NEVER or any(
        rel.startswith(d) or rel == d.rstrip("/") for d in NEVER_DIRS
    )


# ".trash": a skill installer's bin of removed skills (deleted content, never copied).
SKIP_PARTS = frozenset(
    {
        "__pycache__",
        ".DS_Store",
        ".git",
        "node_modules",
        ".pytest_cache",
        ".venv",
        ".trash",
    }
)


SKIP_SUFFIXES = (".pyc", ".log", ".lock")


# Generated files whose content changes without a real change.
GENERATED_NAMES = frozenset({"OPEN.md"})


# Skills an installer writes; recorded in the manifest, not copied.
INSTALLER_SKILLS = frozenset({"graphify", "synced", "gstack", ".system"})


def is_gstack_skill(head: str) -> bool:
    """gstack-generated skill: "(gstack)" in the description, or gstack's own
    ``preamble-tier:`` front-matter key (some gstack skills lack the suffix)."""
    front = head.split("---", 2)[1] if head.startswith("---") else ""
    return "(gstack)" in head or "\npreamble-tier:" in f"\n{front}"


@dataclass(frozen=True, slots=True)
class BackupConfig:
    remote: str
    checkout: Path
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


@dataclass
class Export:
    """One build of the portable core into ``out/home``."""

    paths: HubPaths
    rules: Filter
    out: Path
    exclude: tuple[str, ...] = ()
    included: list[str] = field(default_factory=list)
    excluded: list[tuple[str, str]] = field(default_factory=list)
    linked: list[str] = field(default_factory=list)
    installer_owned: list[dict[str, str]] = field(default_factory=list)

    @property
    def home(self) -> Path:
        return self.paths.home

    def skip(self, rel: str, why: str) -> None:
        self.excluded.append((rel, why))

    def _excluded_by_config(self, rel: str) -> bool:
        p = Path(rel)
        return any(
            rel == e or p.match(e) or rel.startswith(e.rstrip("/") + "/")
            for e in self.exclude
        )

    def write(self, rel: str, text: str, mode: int | None = None) -> None:
        dest = self.out / "home" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(dest, text)
        if mode is not None:
            os.chmod(dest, (mode & 0o755) | 0o600)
        self.included.append(rel)

    def file(self, rel: str, kind: str = "file") -> None:
        src = self.home / rel
        if never(rel) or self._excluded_by_config(rel):
            return
        if src.is_symlink():
            self.linked.append(rel)
            return
        term = self.rules.name_term(rel)
        if term is not None:
            self.skip(rel, f"filtered name (name term {term!r})")
            return
        text = _read_text(src)
        if text is None:
            self.skip(rel, "binary, unreadable or larger than 2 MB")
            return
        if kind == "json" or (kind == "file" and rel.endswith(".json")):
            try:
                data = json.loads(text)
            except ValueError:
                self.skip(rel, "invalid JSON")
                return
            text = json.dumps(filter_json(data, self.rules), indent=2) + "\n"
            if self.rules.hard_hit(text):  # belt and braces after the filter
                why = self.rules.first_hit(text, soft=False)
                self.skip(rel, f"hard filter pattern after JSON filtering ({why})")
                return
        elif self.rules.hard_hit(text):
            why = self.rules.first_hit(text, soft=False)
            self.skip(rel, f"hard filter pattern ({why})")
            return
        elif kind == "doc" or rel.endswith(".md"):
            text, _ = filter_markdown(text, self.rules)
            if not text:
                self.skip(rel, "nothing left after the filter")
                return
        elif self.rules.soft_hit(text):
            why = self.rules.first_hit(text)
            self.skip(rel, f"filtered term outside Markdown ({why})")
            return
        self.write(rel, text, src.stat().st_mode)
        if rel.startswith(ARCHIVE_DIR):
            self._leave_out_archived_secret(rel)

    def _leave_out_archived_secret(self, rel: str) -> None:
        """A retired skill (``skills-archive``) whose text holds a secret-looking
        value (third-party docs ship sample keys) is left out, not copied: one
        such file blocked the whole hub backup for 20 days (2026-11-24 to
        2026-12-14). Anywhere else a hit still blocks the run (``scan_tree``)."""
        dest = self.out / "home" / rel
        hits = scan_file(dest)
        if hits:
            dest.unlink(missing_ok=True)
            self.included.remove(rel)
            self.skip(
                rel, f"archived skill with a secret-looking value ({', '.join(hits)})"
            )

    def walk(self, rel: str) -> Iterator[str]:
        base = self.home / rel
        for root, dirs, files in os.walk(base):
            root_path = Path(root)
            for d in list(dirs):
                if d in SKIP_PARTS:
                    dirs.remove(d)
                elif (root_path / d).is_symlink():
                    self.linked.append(str((root_path / d).relative_to(self.home)))
                    dirs.remove(d)
            dirs.sort()
            for name in sorted(files):
                if (
                    name in SKIP_PARTS
                    or name in GENERATED_NAMES
                    or name.endswith(SKIP_SUFFIXES)
                ):
                    continue
                yield str((root_path / name).relative_to(self.home))

    def tree(self, rel: str) -> None:
        for f in self.walk(rel):
            self.file(f, "doc" if f.endswith(".md") else "file")

    # skills -------------------------------------------------------------------
    def _lock_entries(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(
                (self.paths.agents_dir / ".skill-lock.json").read_text("utf-8")
            )
        except (OSError, ValueError):
            return {}
        skills = data.get("skills") if isinstance(data, dict) else None
        return skills if isinstance(skills, dict) else {}

    def _installer_owner(self, skill: Path, lock: dict[str, Any]) -> str | None:
        if skill.name in lock:
            return "skills.sh"
        if skill.name in INSTALLER_SKILLS:
            return skill.name.lstrip(".")
        head = (_read_text(skill / "SKILL.md") or "")[:2000]
        if is_gstack_skill(head):
            return "gstack"
        return None

    def _version(self, skill: Path, owner: str, lock: dict[str, Any]) -> str:
        if owner == "skills.sh":
            entry = lock.get(skill.name) or {}
            return str(entry.get("skillFolderHash") or entry.get("updatedAt") or "")
        for cand in (skill / "VERSION", self.paths.skills_dir / owner / "VERSION"):
            text = _read_text(cand) if cand.is_file() else None
            if text:
                return text.strip()
        return ""

    def skills(self, rel: str) -> None:
        base = self.home / rel
        if not base.is_dir():
            return
        lock = self._lock_entries()
        for skill in sorted(base.iterdir()):
            srel = str(skill.relative_to(self.home))
            if skill.is_symlink():
                self.linked.append(srel)
                continue
            if (
                not skill.is_dir()
                or skill.name in SKIP_PARTS
                or self._excluded_by_config(srel)
            ):
                continue
            owner = self._installer_owner(skill, lock)
            if owner is not None:
                if not self.rules.name_blocked(srel):
                    self.installer_owned.append(
                        {
                            "skill": skill.name,
                            "owner": owner,
                            "version": self._version(skill, owner, lock),
                        }
                    )
                continue
            if self.rules.name_blocked(srel):
                self.skip(srel, "filtered name")
                continue
            files = list(self.walk(srel))
            # Hard material anywhere, or a soft term in a script: the whole
            # skill stays home. Soft terms in Markdown drop only those blocks.
            bad = 0
            for f in files:
                text = _read_text(self.home / f)
                if text is not None and (
                    self.rules.hard_hit(text)
                    or (self.rules.soft_hit(text) and not f.endswith(".md"))
                ):
                    bad += 1
            if bad:
                self.skip(srel, f"filtered content in {bad} file(s)")
                continue
            start = len(self.included)
            for f in files:
                self.file(f)
            if not any(p.endswith("/SKILL.md") for p in self.included[start:]):
                for p in self.included[start:]:
                    (self.out / "home" / p).unlink(missing_ok=True)
                del self.included[start:]
                self.skip(srel, "SKILL.md is filtered")

    # memory -------------------------------------------------------------------
    def memory(self, rel: str) -> None:
        base = self.home / rel
        if not base.is_dir():
            return
        for f in self.walk(rel):
            if Path(f).name == "MEMORY.md" or f in NEVER:
                continue
            if self.rules.name_blocked(f):
                self.skip(f, "filtered name")
                continue
            text = _read_text(self.home / f)
            if text is None or self.rules.any_hit(text):
                self.skip(f, "filtered content")
                continue
            self.write(f, text)
        # Rebuild each MEMORY.md index from the facts that were kept.
        for index in sorted(base.rglob("MEMORY.md")):
            irel = str(index.relative_to(self.home))
            if self.rules.name_blocked(irel):
                continue
            kept = []
            for line in (_read_text(index) or "").split("\n"):
                link = re.search(r"\]\(([^)]+)\)", line)
                if link and str(Path(irel).parent / link.group(1)) not in self.included:
                    continue
                if self.rules.any_hit(line):
                    continue
                kept.append(line)
            if any(line.strip() for line in kept if not line.startswith("#")):
                self.write(irel, "\n".join(kept).rstrip("\n") + "\n")

    def run(self, include: tuple[str, ...] = ()) -> None:
        sources = list(CORE) + [(rel, "auto") for rel in include]
        for rel, kind in sources:
            path = self.home / rel
            if not path.exists() and not path.is_symlink():
                continue
            if self._excluded_by_config(rel):
                continue
            if kind == "skills":
                self.skills(rel)
            elif kind == "memory":
                self.memory(rel)
            elif kind == "tree" or (kind == "auto" and path.is_dir()):
                term = self.rules.name_term(rel)
                if term is not None:
                    self.skip(rel, f"filtered name (name term {term!r})")
                else:
                    self.tree(rel)
            else:
                self.file(rel, _auto_kind(rel) if kind == "auto" else kind)


def _auto_kind(rel: str) -> str:
    """An ``include`` file gets the filter of its type: JSON entries and markdown
    blocks carrying filtered material are dropped, other files are all-or-nothing."""
    if rel.endswith(".json"):
        return "json"
    if rel.endswith(".md"):
        return "doc"
    return "file"


# ---- manifest -----------------------------------------------------------------
def node_packages(paths: HubPaths) -> dict[str, str]:
    """``~/.mcp/node`` packages with their locked versions (not copied)."""
    node = paths.mcp_dir / "node"
    try:
        pkg = json.loads((node / "package.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    try:
        lock = json.loads((node / "package-lock.json").read_text("utf-8"))
    except (OSError, ValueError):
        lock = {}
    locked = lock.get("packages", {}) if isinstance(lock, dict) else {}
    out: dict[str, str] = {}
    for name, wanted in sorted((pkg.get("dependencies") or {}).items()):
        entry = locked.get(f"node_modules/{name}") or {}
        out[name] = str(entry.get("version") or wanted)
    return out


def _workgraph_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("workgraph")
    except PackageNotFoundError:
        return ""


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def build_manifest(ex: Export, previous: dict[str, Any]) -> dict[str, Any]:
    rules = ex.rules
    linked = sorted(
        Path(rel).name
        for rel in ex.linked
        if rel.startswith(".agents/skills/") and not rules.name_blocked(rel)
    )
    manifest: dict[str, Any] = {
        "generated": clock.local().isoformat(timespec="seconds"),
        "format": 1,
        "files": len(ex.included),
        "left_out": {
            "filtered_or_unreadable": len(ex.excluded),
            "linked_skills": linked,
            "linked_withheld": sum(1 for rel in ex.linked if rules.name_blocked(rel)),
            "installer_owned_skills": sorted(
                ex.installer_owned, key=lambda d: d["skill"]
            ),
            "node_packages": node_packages(ex.paths),
            "always": ["secrets", "caches", "logs", "~/.mcp/backups", "node_modules"],
        },
        "versions": {
            "workgraph": _workgraph_version(),
            "python": sys.version.split()[0],
        },
        "content_sha256": _tree_digest(ex.out / "home"),
    }
    manifest = filter_json(manifest, rules)
    same = {k: v for k, v in previous.items() if k != "generated"} == {
        k: v for k, v in manifest.items() if k != "generated"
    }
    if same and previous.get("generated"):
        manifest["generated"] = previous["generated"]
    return manifest


README_TEXT = """# Agent hub backup (private)

Portable core of an AI agent setup: global rules, skills the owner wrote,
memory, guides, chains, hooks, lessons, the work log, the MCP registry
(secret references only) and launchers. Written by
`workgraph agents backup run`.

Not in here on purpose: secret values, anything the local filter
(`~/.agents/backup-filter.json`, never backed up) keeps on the machine, and
installer-owned skills and packages (listed in `manifest.json`).

## Restore on a new machine

1. `git clone <this remote> ~/.agents-backup`
2. `workgraph agents backup restore --from ~/.agents-backup` (dry run)
3. `workgraph agents backup restore --from ~/.agents-backup --apply`
4. Follow the checklist it prints.
"""


def build_export(
    paths: HubPaths, rules: Filter, out: Path, config: BackupConfig | None
) -> tuple[Export, dict[str, Any]]:
    """Build ``out/home`` + manifest from the hub (``out`` is a scratch dir)."""
    ex = Export(paths, rules, out, exclude=config.exclude if config else ())
    (out / "home").mkdir(parents=True, exist_ok=True)
    ex.run(config.include if config else ())
    previous: dict[str, Any] = {}
    if config is not None:
        try:
            previous = json.loads((config.checkout / "manifest.json").read_text())
        except (OSError, ValueError):
            previous = {}
    manifest = build_manifest(ex, previous)
    write_text_atomic(out / "manifest.json", json.dumps(manifest, indent=2) + "\n")
    write_text_atomic(out / "README.md", README_TEXT)
    return ex, manifest
