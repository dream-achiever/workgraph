# SPDX-License-Identifier: Apache-2.0
"""Hub backup, restore and backup retention (product plan C1).

``workgraph agents backup init|run|status|check|restore|schedule|prune``

- **Target.** A private git remote the user names at ``init``. workgraph
  pushes with the user's own git and credentials, never creates a remote and
  never pushes to one it was not given. The local checkout defaults to
  ``~/.agents-backup``; the exported copy lives under ``<checkout>/home/``.
- **What goes in** (``CORE``): the portable core of ``~/.agents`` and
  ``~/.mcp``. Installer-owned skills (gstack, graphify, ``skills/synced``,
  ``.skill-lock.json`` entries), symlinked skills and the MCP node packages
  are not copied; ``manifest.json`` lists them with their versions.
- **What stays out.** ``~/.agents/backup-filter.json`` (never backed up)::

      {"content_patterns": [regex, ...],   # hard: the file stays home
       "doc_terms": [word, ...],           # soft: Markdown blocks are dropped
       "name_terms": [word, ...],          # path names that stay home
       "allow_names": [file name, ...]}    # exceptions to name_terms

  Terms match whole word parts: a term next to a letter does not match
  (``om`` in ``commit``), but digits, ``_``, ``-`` and camelCase humps end a
  word (``natco`` in ``natcoKey``). ``{"term": "x", "substring": true}`` opts
  one term into substring matching; use it for plurals and glued words.
  ``backup check PATH...`` shows what a run would do with given files, with
  the term and line of every hit, and writes nothing.

  Without the file the backup refuses to run (fail closed). A soft term in
  Markdown drops only the matching block; a dropped heading takes its whole
  section, and headings left with nothing under them are removed too. In
  JSON, entries that match are removed.
- **Secret rescan.** After the copy is built every file is scanned again
  (``find_secrets`` for JSON/TOML, the ``secrets`` value patterns for text).
  One hit and nothing is committed; ``~/.agents/pending/hub-backup-report.md``
  names the file and the rule, never the value.
- **Commits only on change.** The copy is rebuilt every run (deletions reach
  the backup too); ``git add -A`` plus ``diff --cached`` decides. The
  manifest keeps its previous ``generated`` time when nothing else changed.
- **Restore** is a dry run by default. ``--apply`` merges JSON (objects key
  by key, lists gain missing items), writes a differing Markdown file next to
  the original as ``<name>.restored``, backs up every file it touches into
  ``~/.mcp/backups/<stamp>/`` (undo with ``workgraph agents restore``), and
  prints a reinstall checklist.
- **Schedule.** LaunchAgent ``com.workgraph.agents-backup``: an hourly calendar
  slot (a slot missed during sleep runs at the next wake) and at login.
- **Retention.** ``prune`` keeps the newest N entries per kind in
  ``~/.mcp/backups`` and anything newer than D days. Dry run by default.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.backup_export import _CODE_SECRET_RULES as _CODE_SECRET_RULES
from workgraph.agents.backup_export import _DROP as _DROP
from workgraph.agents.backup_export import _ITEM_RE as _ITEM_RE
from workgraph.agents.backup_export import _REGEX_LITERAL_RE as _REGEX_LITERAL_RE
from workgraph.agents.backup_export import _TEXT_SECRET_RULES as _TEXT_SECRET_RULES
from workgraph.agents.backup_export import _WORD_EDGE_L as _WORD_EDGE_L
from workgraph.agents.backup_export import _WORD_EDGE_R as _WORD_EDGE_R
from workgraph.agents.backup_export import ARCHIVE_DIR as ARCHIVE_DIR
from workgraph.agents.backup_export import CORE as CORE
from workgraph.agents.backup_export import GENERATED_NAMES as GENERATED_NAMES
from workgraph.agents.backup_export import INSTALLER_SKILLS as INSTALLER_SKILLS
from workgraph.agents.backup_export import MAX_FILE as MAX_FILE
from workgraph.agents.backup_export import NEVER as NEVER
from workgraph.agents.backup_export import NEVER_DIRS as NEVER_DIRS
from workgraph.agents.backup_export import README_TEXT as README_TEXT
from workgraph.agents.backup_export import SKIP_PARTS as SKIP_PARTS
from workgraph.agents.backup_export import SKIP_SUFFIXES as SKIP_SUFFIXES
from workgraph.agents.backup_export import BackupConfig as BackupConfig
from workgraph.agents.backup_export import Export as Export
from workgraph.agents.backup_export import Filter as Filter
from workgraph.agents.backup_export import _auto_kind as _auto_kind
from workgraph.agents.backup_export import _level as _level
from workgraph.agents.backup_export import _read_text as _read_text
from workgraph.agents.backup_export import _regex_literal as _regex_literal
from workgraph.agents.backup_export import _term_entries as _term_entries
from workgraph.agents.backup_export import _tree_digest as _tree_digest
from workgraph.agents.backup_export import _workgraph_version as _workgraph_version
from workgraph.agents.backup_export import build_export as build_export
from workgraph.agents.backup_export import build_manifest as build_manifest
from workgraph.agents.backup_export import filter_json as filter_json
from workgraph.agents.backup_export import filter_markdown as filter_markdown
from workgraph.agents.backup_export import is_gstack_skill as is_gstack_skill
from workgraph.agents.backup_export import md_blocks as md_blocks
from workgraph.agents.backup_export import never as never
from workgraph.agents.backup_export import node_packages as node_packages
from workgraph.agents.backup_export import scan_file as scan_file
from workgraph.agents.backup_export import secret_hit_lines as secret_hit_lines
from workgraph.agents.backup_export import term_pattern as term_pattern
from workgraph.agents.backup_export import text_secret_hits as text_secret_hits
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.secrets import URL_CREDENTIALS_RE as URL_CREDENTIALS_RE
from workgraph.agents.secrets import VALUE_RE as VALUE_RE
from workgraph.agents.secrets import find_secrets
from workgraph.agents.secrets import is_reference as is_reference
from workgraph.state import write_text_atomic

BACKUP_LABEL = "com.workgraph.agents-backup"
BACKUP_INTERVAL_SECONDS = 3600  # informational: the schedule is an hourly calendar slot
BACKUP_MINUTE = 17  # launchd StartCalendarInterval minute: hourly, and once after wake
DEFAULT_KEEP = 20
DEFAULT_DAYS = 14


# ---- locations ----------------------------------------------------------------
def config_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "backup.json"


def filter_path(paths: HubPaths) -> Path:
    """``backup-filter.json``; or a legacy ``employer.json`` (same keys)."""
    path = paths.agents_dir / "backup-filter.json"
    legacy = paths.agents_dir / "employer.json"
    return legacy if not path.is_file() and legacy.is_file() else path


def state_path(paths: HubPaths) -> Path:
    return paths.agents_dir / ".backup-state.json"


def report_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "hub-backup-report.md"


def default_checkout(paths: HubPaths) -> Path:
    return paths.home / ".agents-backup"


def load_config(paths: HubPaths) -> BackupConfig | None:
    path = config_path(paths)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    raw = str(data.get("checkout") or "")
    checkout = Path(raw).expanduser() if raw else default_checkout(paths)
    return BackupConfig(
        remote=str(data.get("remote") or ""),
        checkout=checkout,
        include=tuple(str(x) for x in data.get("include") or ()),
        exclude=tuple(str(x) for x in data.get("exclude") or ()),
    )


def save_config(paths: HubPaths, config: BackupConfig) -> None:
    data: dict[str, Any] = {"remote": config.remote, "checkout": str(config.checkout)}
    if config.include:
        data["include"] = list(config.include)
    if config.exclude:
        data["exclude"] = list(config.exclude)
    SyncContext(paths).write_text(config_path(paths), json.dumps(data, indent=2) + "\n")


def load_state(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(paths: HubPaths, **values: Any) -> None:
    state = load_state(paths)
    state.update(values)
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, indent=2, sort_keys=True) + "\n")


# ---- filter -------------------------------------------------------------------
class FilterMissingError(RuntimeError):
    pass


def load_filter(paths: HubPaths) -> Filter:
    """The local filter; refuse to run without it (fail closed)."""
    path = filter_path(paths)
    if not path.is_file():
        raise FilterMissingError(
            f"{paths.display(path)} is missing; refusing to back up without it. "
            "It lists what must never leave this machine (employer names, "
            "hosts, account ids). If nothing needs filtering, create an empty "
            'one on purpose: echo \'{"content_patterns": [], "doc_terms": [], '
            f'"name_terms": [], "allow_names": []}}\' > {path}'
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise FilterMissingError(f"{path} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise FilterMissingError(f"{path}: expected a JSON object")
    try:
        return Filter.from_data(data)
    except re.error as exc:
        raise FilterMissingError(f"{path}: bad content pattern ({exc})") from exc


@dataclass
class CheckResult:
    """What a backup run would do with one file (``backup check``)."""

    path: str
    verdict: str  # kept | blocks dropped | left out | blocked | unreadable
    hits: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "verdict": self.verdict, "hits": self.hits}


def check_file(path: Path, rules: Filter, rel: str | None = None) -> CheckResult:
    """Filter and scan one file the way ``Export.file`` does; write nothing.

    ``rel`` is the name the name terms see: the path under home for files in
    home (as a backup run sees them), else the path under the folder checked.
    """
    shown = str(path)
    term = rules.name_term(rel if rel is not None else path.name)
    if term is not None:
        return CheckResult(shown, "left out", [f"name term {term!r}"])
    text = _read_text(path)
    if text is None:
        return CheckResult(shown, "unreadable", ["binary, unreadable or over 2 MB"])
    explained = [f"line {n}: {label}" for n, label in rules.explain(text)]
    if path.suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            return CheckResult(shown, "left out", ["invalid JSON"])
        text = json.dumps(filter_json(data, rules), indent=2) + "\n"
        if rules.hard_hit(text):
            return CheckResult(shown, "left out", explained)
    elif rules.hard_hit(text):
        return CheckResult(shown, "left out", explained)
    elif path.suffix == ".md":
        text, dropped = filter_markdown(text, rules)
        if not text:
            return CheckResult(shown, "left out", explained or ["nothing left"])
        if dropped:
            secrets = secret_hit_lines(text, prose=True)
            if secrets:
                return CheckResult(shown, "blocked", secrets)
            return CheckResult(shown, "blocks dropped", explained)
    elif rules.soft_hit(text):
        return CheckResult(shown, "left out", explained)
    secrets = scan_text(text, path.suffix)
    if secrets:
        return CheckResult(shown, "blocked", secrets)
    verdict = "blocks dropped" if explained and path.suffix == ".json" else "kept"
    return CheckResult(shown, verdict, explained)


def scan_text(text: str, suffix: str) -> list[str]:
    """``scan_file`` for text already in memory."""
    hits: list[str] = []
    data: Any = None
    if suffix in {".json", ".toml"}:
        try:
            data = json.loads(text) if suffix == ".json" else tomllib.loads(text)
        except ValueError:
            data = None
    if data is not None:
        hits += [f"secret at {key}" for key in find_secrets(data)]
    hits += secret_hit_lines(text, prose=suffix == ".md")
    return sorted(set(hits))


def check_paths(paths: HubPaths, targets: list[Path]) -> list[CheckResult]:
    """``backup check``: files (folders are walked) as a backup run sees them."""
    rules = load_filter(paths)
    out: list[CheckResult] = []
    for target in targets:
        target = target.expanduser()
        target = target.absolute()
        if target.is_dir():
            base = target
            files = sorted(
                f
                for f in target.rglob("*")
                if f.is_file() and not (set(f.relative_to(base).parts) & SKIP_PARTS)
            )
        elif target.exists():
            base, files = target.parent, [target]
        else:
            out.append(CheckResult(str(target), "unreadable", ["no such file"]))
            continue
        for f in files:
            try:
                rel = str(f.relative_to(paths.home))
            except ValueError:
                rel = str(f.relative_to(base))
            out.append(check_file(f, rules, rel))
    return out


def scan_tree(root: Path) -> list[tuple[str, list[str]]]:
    found = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts:
            rel = str(path.relative_to(root))
            hits = scan_file(path)
            if hits:
                found.append((rel, hits))
    return found


# ---- git ----------------------------------------------------------------------
def _git(
    checkout: Path, *args: str, check: bool = True, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GIT_SSH_COMMAND=os.environ.get(
            "GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=20"
        ),
    )
    done = subprocess.run(
        ["git", "-C", str(checkout), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=timeout,
    )
    if check and done.returncode != 0:
        reason = (done.stderr or done.stdout).strip()[:400]
        raise RuntimeError(f"git {args[0]}: {reason}")
    return done


def _branch(checkout: Path) -> str:
    done = _git(checkout, "symbolic-ref", "--short", "HEAD", check=False)
    return done.stdout.strip() or "main"


def unpushed_commits(checkout: Path) -> int | None:
    """Commits on HEAD not on the remote branch (None: no commits yet)."""
    if _git(checkout, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode:
        return None
    ref = f"refs/remotes/origin/{_branch(checkout)}"
    has_remote = _git(checkout, "rev-parse", "--verify", "-q", ref, check=False)
    span = f"{ref}..HEAD" if has_remote.returncode == 0 else "HEAD"
    out = _git(checkout, "rev-list", "--count", span, check=False).stdout.strip()
    return int(out) if out.isdigit() else None


def init_backup(
    paths: HubPaths,
    remote: str,
    checkout: Path | None = None,
    include: tuple[str, ...] = (),
) -> str:
    """Clone ``remote`` into the checkout, or start one pointing at it.

    Never creates the remote. An existing checkout is reused (its ``origin``
    is set to ``remote``).
    """
    if not remote.strip():
        raise ValueError("--remote is required (a private git remote you own)")
    target = (checkout or default_checkout(paths)).expanduser()
    if (target / ".git").exists():
        _git(target, "remote", "remove", "origin", check=False)
        _git(target, "remote", "add", "origin", remote)
        note = f"reusing {target}; origin set to the given remote"
    elif target.exists() and any(target.iterdir()):
        raise ValueError(f"{target} exists and is not a git checkout; pick --checkout")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(
            ["git", "clone", "-q", remote, str(target)],
            capture_output=True,
            text=True,
            check=False,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
            timeout=300,
        )
        if done.returncode == 0:
            note = f"cloned into {target}"
        else:
            target.mkdir(parents=True, exist_ok=True)
            _git(target, "init", "-q", "-b", "main")
            _git(target, "remote", "add", "origin", remote)
            reason = (done.stderr or "").strip().splitlines()
            note = (
                f"could not clone ({reason[-1] if reason else 'unknown error'}); "
                f"started an empty checkout at {target}. The remote is not "
                "created by workgraph: create it yourself before the first push"
            )
    old = load_config(paths)
    save_config(
        paths,
        BackupConfig(
            remote=remote,
            checkout=target,
            # --include adds to what an earlier init configured (never drops paths)
            include=tuple(dict.fromkeys((*(old.include if old else ()), *include))),
            exclude=old.exclude if old else (),
        ),
    )
    return note


# ---- run ----------------------------------------------------------------------
@dataclass
class RunResult:
    status: str  # pushed | committed-not-pushed | no-change | blocked | dry-run
    included: int = 0
    excluded: int = 0
    blocked: list[tuple[str, list[str]]] = field(default_factory=list)
    committed: bool = False
    pushed: bool = False
    error: str = ""
    files: list[str] = field(default_factory=list)


def _write_report(
    paths: HubPaths, ex: Export, blocked: list[tuple[str, list[str]]], target: str
) -> None:
    lines = [
        "# Hub backup report",
        "",
        f"Run: {clock.local().isoformat(timespec='seconds')}",
        f"Target: {target}",
        "",
        f"Included files: {len(ex.included)}. Left out: {len(ex.excluded)}. "
        f"Symlinks recorded, not copied: {len(ex.linked)}.",
        "",
    ]
    if blocked:
        lines += [
            "## BLOCKED: the secret scan found values that must not leave this "
            "machine. Nothing was committed.",
            "",
            "Fix: move the value into the Keychain or an env_from reference, "
            "or add the file to `exclude` in ~/.agents/backup.json.",
            "",
        ]
        lines += [f"- `{rel}`: {', '.join(hits)}" for rel, hits in blocked]
        lines.append("")
    lines += ["## Left out (stays on this machine)", ""]
    lines += [f"- `{rel}`: {why}" for rel, why in ex.excluded] or ["- none"]
    path = report_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, "\n".join(lines) + "\n")


def run_backup(
    paths: HubPaths, *, push: bool = True, dry_run: bool = False
) -> RunResult:
    """Export, filter, rescan, commit on change, push. See the module doc."""
    rules = load_filter(paths)  # fail closed before anything else
    config = load_config(paths)
    if config is None and not dry_run:
        raise ValueError(
            "backup is not set up: run `workgraph agents backup init --remote URL`"
        )
    if config is not None and not dry_run and not (config.checkout / ".git").exists():
        raise ValueError(
            f"{config.checkout} is not a git checkout: run "
            "`workgraph agents backup init --remote URL` again"
        )
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    with open(paths.agents_dir / ".backup.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("another backup run is in progress") from exc
        with tempfile.TemporaryDirectory(prefix="wg-backup-") as tmp:
            stage = Path(tmp)
            ex, _ = build_export(paths, rules, stage, config)
            blocked = scan_tree(stage)
            target = config.remote if config else "(dry run)"
            _write_report(paths, ex, blocked, target)
            result = RunResult(
                status="blocked" if blocked else "dry-run",
                included=len(ex.included),
                excluded=len(ex.excluded),
                blocked=blocked,
                files=sorted(ex.included),
            )
            now = clock.local().isoformat(timespec="seconds")
            if dry_run:
                return result
            assert config is not None
            if blocked:
                _save_state(
                    paths,
                    last_run=now,
                    last_result="blocked",
                    blocked_files=len(blocked),
                )
                return result
            _replace_copy(stage, config.checkout)
        return _commit_and_push(paths, config, result, push=push, now=now)


def _replace_copy(stage: Path, checkout: Path) -> None:
    home = checkout / "home"
    if home.exists():
        shutil.rmtree(home)  # rebuilt every time, so deletions reach the backup
    shutil.copytree(stage / "home", home, symlinks=False)
    for name in ("manifest.json", "README.md"):
        shutil.copy2(stage / name, checkout / name)


def _commit_and_push(
    paths: HubPaths, config: BackupConfig, result: RunResult, *, push: bool, now: str
) -> RunResult:
    checkout = config.checkout
    try:
        _git(checkout, "add", "-A")
        changed = _git(checkout, "diff", "--cached", "--quiet", check=False).returncode
        if changed:
            names = _git(checkout, "diff", "--cached", "--name-only").stdout.split()
            stamp = clock.local().strftime("%Y-%m-%d %H:%M")
            _git(
                checkout,
                "commit",
                "-q",
                "-m",
                f"backup {stamp}: {len(names)} file(s) changed",
            )
            result.committed = True
    except RuntimeError as exc:
        _save_state(paths, last_run=now, last_result="git-error", last_error=str(exc))
        raise
    pending = unpushed_commits(checkout) or 0
    if push and pending:
        done = _git(
            checkout,
            "push",
            "-q",
            "origin",
            f"HEAD:{_branch(checkout)}",
            check=False,
            timeout=300,
        )
        if done.returncode == 0:
            _git(checkout, "fetch", "-q", "origin", check=False)
            result.pushed = True
        else:
            result.error = (done.stderr or done.stdout).strip()[:300]
    pending = unpushed_commits(checkout) or 0
    if result.pushed and not pending:
        result.status = "pushed"
    elif pending:
        result.status = "committed-not-pushed"
    else:
        result.status = "no-change"
    values: dict[str, Any] = {
        "last_run": now,
        "last_result": result.status,
        "files": result.included,
        "excluded": result.excluded,
        "unpushed": pending,
        "last_error": result.error,
        "blocked_files": 0,
    }
    if result.pushed:
        values["last_push"] = now
    if result.committed:
        values["last_commit"] = now
    _save_state(paths, **values)
    return result


# ---- status and health --------------------------------------------------------
def _age_hours(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return (clock.local() - then).total_seconds() / 3600


def backup_status(paths: HubPaths) -> dict[str, Any]:
    config = load_config(paths)
    state = load_state(paths)
    out: dict[str, Any] = {
        "configured": config is not None,
        "filter": filter_path(paths).is_file(),
        **state,
    }
    if config is not None:
        out["remote"] = config.remote
        out["checkout"] = str(config.checkout)
        if (config.checkout / ".git").exists():
            out["unpushed"] = unpushed_commits(config.checkout)
    return out


def backup_health(paths: HubPaths) -> list[str]:
    """Findings for the hub review: one line each, with the fix."""
    if load_config(paths) is None:
        return [
            "hub backup is not set up: `workgraph agents backup init --remote URL` "
            "(a private git remote you own)"
        ]
    out: list[str] = []
    if not filter_path(paths).is_file():
        out.append(
            f"backup filter {paths.display(filter_path(paths))} is missing, so "
            "backups refuse to run: create it (empty lists if nothing to filter)"
        )
    state = load_state(paths)
    age = _age_hours(state.get("last_run"))
    if age is None:
        out.append("hub backup never ran: `workgraph agents backup run`")
    elif age > 24:
        out.append(
            f"last hub backup ran {age:.0f} h ago: check the schedule "
            "(`workgraph agents backup schedule status`)"
        )
    result = state.get("last_result")
    if result == "blocked":
        out.append(
            f"last hub backup was BLOCKED by the secret scan "
            f"({state.get('blocked_files', '?')} file(s)): see "
            f"{paths.display(report_path(paths))}"
        )
    elif result == "git-error":
        out.append(f"last hub backup failed in git: {state.get('last_error', '')}")
    elif result == "committed-not-pushed" or state.get("unpushed"):
        out.append(
            f"{state.get('unpushed', '?')} backup commit(s) not pushed "
            f"({state.get('last_error') or 'push failed'}): "
            "check the remote and your git credentials, then "
            "`workgraph agents backup run`"
        )
    push_age = _age_hours(state.get("last_push"))
    if age is not None and (push_age is None or push_age > 24 * 7):
        when = "never" if push_age is None else f"{push_age / 24:.0f} days ago"
        out.append(f"last successful backup push: {when}")
    return out


# ---- restore ------------------------------------------------------------------
def deep_merge(base: Any, over: Any) -> Any:
    """Never removes what the machine has: dicts merge, lists gain items."""
    if isinstance(base, dict) and isinstance(over, dict):
        for key, value in over.items():
            base[key] = deep_merge(base[key], value) if key in base else value
        return base
    if isinstance(base, list) and isinstance(over, list):
        return base + [x for x in over if x not in base]
    return over


@dataclass(frozen=True, slots=True)
class RestoreStep:
    action: str  # create | merge | side-by-side | replace
    rel: str
    source: Path
    dest: Path


def plan_restore(paths: HubPaths, source: Path) -> list[RestoreStep]:
    home_src = source / "home"
    if not home_src.is_dir():
        raise ValueError(f"{source} has no home/ folder; is it a backup checkout?")
    home = paths.home.resolve()
    steps: list[RestoreStep] = []
    for path in sorted(home_src.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(home_src)
        if never(str(rel)) or ".." in rel.parts:
            continue
        dest = paths.home / rel
        try:
            dest.resolve().relative_to(home)
        except ValueError:
            continue
        if not dest.exists():
            action = "create"
        elif dest.read_bytes() == path.read_bytes():
            continue
        elif path.suffix == ".json":
            action = "merge"
        elif path.suffix == ".md":
            action = "side-by-side"
        else:
            action = "replace"
        steps.append(RestoreStep(action, str(rel), path, dest))
    return steps


def apply_restore(paths: HubPaths, steps: list[RestoreStep]) -> SyncContext:
    ctx = SyncContext(paths)
    for step in steps:
        step.dest.parent.mkdir(parents=True, exist_ok=True)
        if step.action == "merge":
            try:
                merged = deep_merge(
                    json.loads(step.dest.read_text("utf-8")),
                    json.loads(step.source.read_text("utf-8")),
                )
            except ValueError:
                ctx.backup(step.dest)
                shutil.copy2(step.source, step.dest)
                continue
            ctx.write_text(step.dest, json.dumps(merged, indent=2) + "\n")
        elif step.action == "side-by-side":
            side = step.dest.with_name(step.dest.name + ".restored")
            ctx.backup(side)
            shutil.copy2(step.source, side)
        else:
            ctx.backup(step.dest)
            shutil.copy2(step.source, step.dest)
    for sub in ("skills", "lessons", "todo", "memory", "pending", "worklog"):
        (paths.agents_dir / sub).mkdir(parents=True, exist_ok=True)
    return ctx


def _secret_references(paths: HubPaths) -> list[str]:
    try:
        data = json.loads(paths.registry.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    servers = data.get("servers", data) if isinstance(data, dict) else {}
    refs: set[str] = set()
    for server in servers.values() if isinstance(servers, dict) else ():
        env_from = server.get("env_from") if isinstance(server, dict) else None
        for spec in (env_from or {}).values():
            ref = spec.get("from") if isinstance(spec, dict) else spec
            if isinstance(ref, str):
                refs.add(ref.split("/")[0] if ref.startswith("cmd:") else ref)
    return sorted(refs)


def restore_checklist(paths: HubPaths, source: Path, ctx: SyncContext) -> list[str]:
    try:
        manifest = json.loads((source / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError):
        manifest = {}
    left = manifest.get("left_out") or {}
    installer = left.get("installer_owned_skills") or []
    by_owner: dict[str, list[str]] = {}
    for item in installer:
        label = item.get("skill", "?")
        if item.get("version"):
            label += f" ({item['version'][:12]})"
        by_owner.setdefault(item.get("owner", "?"), []).append(label)
    packages = left.get("node_packages") or {}
    version = (manifest.get("versions") or {}).get("workgraph") or "?"
    refs = _secret_references(paths)
    lines = [
        f"Files touched were backed up to {paths.display(ctx.backup_root)} "
        f"(undo: `workgraph agents restore {ctx.stamp}`).",
        "Next steps, in this order:",
        f"  1. workgraph {version} is installed (`workgraph --version`)",
        "  2. filter: write ~/.agents/backup-filter.json BEFORE the next backup",
    ]
    lines.append(
        "  3. installer-owned skills: "
        + (
            "; ".join(f"{o}: {', '.join(s)}" for o, s in sorted(by_owner.items()))
            or "none"
        )
    )
    lines.append(
        "  4. MCP node packages: "
        + (
            "cd ~/.mcp/node && npm install --ignore-scripts "
            + " ".join(f"{n}@{v}" for n, v in sorted(packages.items()))
            if packages
            else "none"
        )
    )
    lines += [
        "  5. secrets to re-enter (Keychain items, providers): "
        + (", ".join(refs) or "none referenced by the registry"),
        "  6. linked skills to re-clone: "
        + (", ".join(left.get("linked_skills") or []) or "none"),
        "  7. wire up: workgraph agents init && workgraph agents autosync install",
        "  8. schedule: workgraph agents backup schedule install",
        "  9. review every *.restored file next to its original",
    ]
    return lines


# ---- schedule -----------------------------------------------------------------
def schedule_argv() -> list[str]:
    from workgraph.daemon import resolve_workgraph_executable

    return [*resolve_workgraph_executable(), "agents", "backup", "run", "--quiet"]


def render_schedule_plist(paths: HubPaths, log_dir: Path) -> str:
    from workgraph.agents.autosync import autosync_path_env
    from workgraph.daemon import render_plist

    return render_plist(
        program_argv=schedule_argv(),
        stdout_path=log_dir / "agents-backup.out.log",
        stderr_path=log_dir / "agents-backup.err.log",
        workdir=paths.home,
        label=BACKUP_LABEL,
        keep_alive=False,
        run_at_load=True,
        start_calendar_minute=BACKUP_MINUTE,
        environment={"PATH": autosync_path_env(paths.home)},
    )


def install_schedule(paths: HubPaths, *, load: bool = True) -> Path:
    from workgraph.daemon import _launchctl_bootout, _launchctl_bootstrap, plist_path
    from workgraph.platform import get_platform

    plat = get_platform()
    if plat.name != "darwin":
        raise RuntimeError(f"backup schedule is macOS-only (this is {plat.name!r})")
    log_dir = plat.default_paths().log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    dest = plist_path(paths.home, label=BACKUP_LABEL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(dest, render_schedule_plist(paths, log_dir))
    if load:
        _launchctl_bootout(label=BACKUP_LABEL)
        _launchctl_bootstrap(dest, label=BACKUP_LABEL)
    return dest


def uninstall_schedule(paths: HubPaths, *, unload: bool = True) -> bool:
    from workgraph.daemon import _launchctl_bootout, plist_path

    dest = plist_path(paths.home, label=BACKUP_LABEL)
    if unload:
        _launchctl_bootout(label=BACKUP_LABEL)
    if dest.is_file():
        dest.unlink()
        return True
    return False


def schedule_status(paths: HubPaths) -> dict[str, bool]:
    from workgraph.daemon import launch_agent_loaded, plist_path

    return {
        "installed": plist_path(paths.home, label=BACKUP_LABEL).is_file(),
        "loaded": launch_agent_loaded(label=BACKUP_LABEL),
    }


# ---- retention ----------------------------------------------------------------
# A timestamp inside a backup entry name: 20261108-155549[-420087],
# 20261107212413, or a 10-digit epoch (1794071649).
_STAMP_RE = re.compile(r"(?<![0-9])(?:(\d{8})-?(\d{6})(?:-\d{6})?|(1\d{9}))(?![0-9])")


@dataclass(frozen=True, slots=True)
class BackupEntry:
    path: Path
    kind: str
    when: float


def parse_entry(path: Path) -> BackupEntry | None:
    """Kind (name before the timestamp) and time; None when there is no stamp."""
    match = _STAMP_RE.search(path.name)
    if match is None:
        return None
    if match.group(3):
        when = float(match.group(3))
    else:
        try:
            when = clock.strptime_local(
                match.group(1) + match.group(2), "%Y%m%d%H%M%S"
            ).timestamp()
        except ValueError:
            return None
    kind = path.name[: match.start()].rstrip(".-_") or "sync"
    return BackupEntry(path, kind, when)


def prune_plan(
    paths: HubPaths,
    *,
    keep: int = DEFAULT_KEEP,
    days: float = DEFAULT_DAYS,
    now: float | None = None,
) -> tuple[list[BackupEntry], list[BackupEntry]]:
    """``(keep, delete)``: newest ``keep`` per kind and anything newer than
    ``days`` stay. Entries without a timestamp are never deleted."""
    root = paths.backups_dir
    if not root.is_dir():
        return [], []
    cutoff = (now if now is not None else time.time()) - days * 86400
    groups: dict[str, list[BackupEntry]] = {}
    for path in root.iterdir():
        entry = parse_entry(path)
        if entry is not None:
            groups.setdefault(entry.kind, []).append(entry)
    kept: list[BackupEntry] = []
    delete: list[BackupEntry] = []
    for entries in groups.values():
        entries.sort(key=lambda e: e.when, reverse=True)
        for i, entry in enumerate(entries):
            (kept if i < keep or entry.when >= cutoff else delete).append(entry)
    delete.sort(key=lambda e: (e.kind, e.when))
    return kept, delete


def apply_prune(entries: list[BackupEntry]) -> int:
    for entry in entries:
        if entry.path.is_dir() and not entry.path.is_symlink():
            shutil.rmtree(entry.path)
        else:
            entry.path.unlink(missing_ok=True)
    return len(entries)


# ---- CLI ----------------------------------------------------------------------
def add_backup_parser(
    asub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    backup = asub.add_parser(
        "backup", help="Back up the hub's portable core to your private git remote"
    )
    bsub = backup.add_subparsers(dest="backup_command", required=True)
    init = bsub.add_parser("init", help="Clone or start the local backup checkout")
    init.add_argument("--remote", required=True, help="Private git remote you own")
    init.add_argument("--checkout", type=Path, help="Default: ~/.agents-backup")
    init.add_argument(
        "--include",
        action="append",
        default=[],
        help="Extra path under $HOME to back up (repeatable), e.g. .mcp/lib",
    )
    run = bsub.add_parser("run", help="Export, filter, scan, commit on change, push")
    run.add_argument("--no-push", action="store_true", help="Commit only")
    run.add_argument(
        "--dry-run", action="store_true", help="Build and scan; write no checkout"
    )
    run.add_argument("--quiet", action="store_true", help="Print only problems")
    bsub.add_parser("status", help="Last run, last push, blocked files")
    check = bsub.add_parser(
        "check",
        help="Show what a backup run would do with these files (writes nothing)",
    )
    check.add_argument("targets", nargs="+", type=Path, metavar="PATH")
    check.add_argument("--json", action="store_true", help="Print JSON")
    restore = bsub.add_parser("restore", help="Restore a backup (dry run by default)")
    restore.add_argument("--from", dest="source", type=Path, help="Backup checkout")
    restore.add_argument("--apply", action="store_true", help="Write the changes")
    schedule = bsub.add_parser(
        "schedule", help="LaunchAgent: hourly, after wake and at login (macOS)"
    )
    schedule.add_argument("action", choices=["install", "uninstall", "status"])
    schedule.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="Print the command and plist instead of installing",
    )
    prune = bsub.add_parser("prune", help="Retention for ~/.mcp/backups (dry run)")
    prune.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    prune.add_argument("--days", type=float, default=DEFAULT_DAYS)
    prune.add_argument("--yes", action="store_true", help="Delete the listed entries")


def cmd_backup(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.backup_command
    try:
        if command == "init":
            include = tuple(getattr(args, "include", None) or ())
            print(init_backup(paths, args.remote, args.checkout, include))
            print("next: `workgraph agents backup run --dry-run`")
            return 0
        if command == "run":
            return _cmd_run(args, paths)
        if command == "status":
            print(json.dumps(backup_status(paths), indent=2, sort_keys=True))
            for line in backup_health(paths):
                print(f"! {line}")
            return 0
        if command == "restore":
            return _cmd_restore(args, paths)
        if command == "check":
            return _cmd_check(args, paths)
        if command == "schedule":
            return _cmd_schedule(args, paths)
        return _cmd_prune(args, paths)
    except FilterMissingError as exc:
        print(f"agents backup: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"agents backup {command}: {exc}", file=sys.stderr)
        return 1


def _cmd_check(args: argparse.Namespace, paths: HubPaths) -> int:
    """Exit 0 when every file would be kept as is, 3 when any is filtered or
    blocked, so agents can run it before adding a path to ``--include``."""
    results = check_paths(paths, list(args.targets))
    if args.json:
        print(json.dumps([r.to_json() for r in results], indent=2))
    else:
        for r in results:
            print(f"{r.verdict:<14} {r.path}")
            for hit in r.hits:
                print(f"    {hit}")
    return 0 if all(r.verdict == "kept" for r in results) else 3


def _cmd_run(args: argparse.Namespace, paths: HubPaths) -> int:
    result = run_backup(paths, push=not args.no_push, dry_run=args.dry_run)
    report = paths.display(report_path(paths))
    if result.blocked:
        print(
            f"agents backup: BLOCKED, nothing committed: {len(result.blocked)} "
            f"file(s) hold secret values. See {report}",
            file=sys.stderr,
        )
        from workgraph import featurelog

        # the secret scan's answer (a gate, like pre-commit), not a failure
        featurelog.verdict(
            f"agents backup: BLOCKED, {len(result.blocked)} file(s) hold secrets"
        )
        return 2
    if result.status == "dry-run":
        for rel in result.files:
            print(f"  + ~/{rel}")
        print(
            f"dry run: {result.included} file(s) would be backed up, "
            f"{result.excluded} left out (see {report})"
        )
        return 0
    if result.status == "committed-not-pushed" and not args.no_push:
        print(
            f"agents backup: committed locally, push failed: {result.error}",
            file=sys.stderr,
        )
        return _push_failed_exit(paths, str(result.error or ""))
    if not args.quiet:
        print(
            f"backup: {result.included} file(s), "
            f"{'changes committed' if result.committed else 'no changes'}, "
            f"{result.status}"
        )
    return 0


def _push_failed_exit(paths: HubPaths, error: str) -> int:
    """1, or 75 (``featurelog.LATER_EXIT``: run again later) when the push
    failed for want of the network: the commit is kept and the next run
    pushes it (05:42 on 2026-12-15, github.com did not resolve)."""
    from workgraph import featurelog
    from workgraph.agents.schedule import remedies

    try:
        found = remedies.match(paths, error)
    except ValueError:
        return 1
    return featurelog.LATER_EXIT if found and found.name == "network" else 1


def _cmd_restore(args: argparse.Namespace, paths: HubPaths) -> int:
    source = args.source
    if source is None:
        config = load_config(paths)
        if config is None:
            raise ValueError("no backup configured; pass --from PATH")
        source = config.checkout
    source = source.expanduser().resolve()
    steps = plan_restore(paths, source)
    for step in steps:
        print(f"{step.action:<13} ~/{step.rel}")
    print(
        f"\n{len(steps)} change(s). "
        + ("Applying." if args.apply else "Dry run: add --apply to write them.")
    )
    if not args.apply:
        return 0
    ctx = apply_restore(paths, steps)
    for line in restore_checklist(paths, source, ctx):
        print(line)
    return 0


def _cmd_schedule(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.action == "status":
        print(json.dumps(schedule_status(paths), indent=2))
        return 0
    if args.print_only:
        verb = "install" if args.action == "install" else "uninstall"
        print(f"workgraph agents backup schedule {verb}")
        if args.action == "install":
            print(
                f"# runs hourly, after wake and at login: {' '.join(schedule_argv())}"
            )
        return 0
    if args.action == "install":
        dest = install_schedule(paths)
        print(
            f"installed {BACKUP_LABEL} ({paths.display(dest)}): "
            "hourly, after wake and at login"
        )
        return 0
    removed = uninstall_schedule(paths)
    print(f"{'removed' if removed else 'not installed:'} {BACKUP_LABEL}")
    return 0


def _cmd_prune(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.keep < 1:
        raise ValueError("--keep must be at least 1")
    kept, delete = prune_plan(paths, keep=args.keep, days=args.days)
    for entry in delete:
        print(f"delete  {paths.display(entry.path)}")
    print(
        f"{len(delete)} to delete, {len(kept)} kept "
        f"(newest {args.keep} per kind, and anything newer than {args.days:g} days)"
    )
    if delete and not args.yes:
        print("Dry run: add --yes to delete them.")
        return 0
    if delete:
        apply_prune(delete)
        print(f"deleted {len(delete)}")
    return 0


def copy_skill(src: Path, dest: Path) -> list[str]:
    """Copy one skill; return secret hits (then nothing is copied)."""
    files = []
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in SKIP_PARTS for part in rel.parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.endswith(SKIP_SUFFIXES):
            continue
        hits = scan_file(path)
        if hits:
            return [f"{rel}: {', '.join(hits)}"]
        files.append(rel)
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, target)
    return []
