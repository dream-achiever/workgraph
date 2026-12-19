# SPDX-License-Identifier: Apache-2.0
"""Team bundle: the shareable part of a setup, as a folder to commit (plan C9).

``workgraph agents bundle export OUT`` writes::

    OUT/
      README.md                     how a teammate imports it
      bundle.json                   what is inside, when, which workgraph
      .workgraph/agents.toml        team profile (ADR-0053): [servers.<name>]
      .workgraph/runconfigs.toml    run configurations, when a manifest exists
      mcp-servers.json              recommended servers, values removed, risk kept
      connections.json              data connections, no secrets, placeholders
      triggers.json                 prompt triggers (hooks.json "triggers")
      skills/<name>/...             skills the user owns, when asked for

Nothing in it is a secret: ``env`` / ``env_from`` / ``headers`` values are
replaced by placeholders, ``keychain:`` account names become ``<account>``,
user names become ``<username>``, and the finished folder is scanned with the
backup's secret rules; a file with a hit is deleted and reported.

Import goes through the existing team-profile flow: the teammate commits the
folder's content at a repo root they have registered, ``workgraph agents
sync`` stages the ``.workgraph/agents.toml`` servers as pending, and
``workgraph agents approve <name>`` takes each one. Nothing runs before that.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents import backup
from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import find_secrets, is_reference, looks_secret
from workgraph.state import write_text_atomic

PROFILE = Path(".workgraph") / "agents.toml"
RUNCONFIGS = Path(".workgraph") / "runconfigs.toml"
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_KEEP_SERVER_KEYS = ("command", "args", "url", "type", "workgraph")


@dataclass
class BundleResult:
    out: Path
    files: list[str] = field(default_factory=list)
    servers: list[str] = field(default_factory=list)
    connections: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    available_skills: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


# ---- TOML writing (stdlib has no writer) -------------------------------------------
def _key(name: str) -> str:
    return name if _BARE_KEY.fullmatch(name) else json.dumps(name)


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)  # JSON string escapes are valid TOML basic strings
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{_key(str(k))} = {toml_value(v)}" for k, v in value.items())
        return "{ " + inner + " }" if inner else "{}"
    raise ValueError(f"cannot write {type(value).__name__} as TOML")


def render_profile(servers: dict[str, dict[str, Any]]) -> str:
    lines = [
        "# Team profile (ADR-0053), written by `workgraph agents bundle export`.",
        "# `workgraph agents sync` stages these servers as pending; each teammate",
        "# approves them with `workgraph agents approve <name>`.",
    ]
    for name, entry in sorted(servers.items()):
        lines.append("")
        lines.append(f"[servers.{_key(name)}]")
        for key, value in entry.items():
            lines.append(f"{_key(key)} = {toml_value(value)}")
    return "\n".join(lines) + "\n"


# ---- pieces --------------------------------------------------------------------------
def placeholder_reference(ref: str) -> str:
    """``keychain:svc/acct`` -> ``keychain:svc/<account>``; others unchanged."""
    if ref.startswith("keychain:"):
        service, sep, _account = ref[len("keychain:") :].partition("/")
        return f"keychain:{service}/<account>" if sep else ref
    return ref


def _env_placeholders(table: Any, kind: str) -> dict[str, str]:
    if not isinstance(table, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in table.items():
        if kind == "env_from":
            src = value.get("from") if isinstance(value, dict) else value
            ref = str(src) if isinstance(src, str) else ""
            out[str(key)] = (
                placeholder_reference(ref) if is_reference(ref) else "<reference>"
            )
        else:
            out[str(key)] = "<value>"
    return out


def shareable_servers(
    paths: HubPaths,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Registry servers a team can share (values removed), and skip notes."""
    from workgraph.agents.mcp_clients import load_registry

    registry = load_registry(paths)
    local_only = {n.lower() for n in registry.local_only}
    out: dict[str, dict[str, Any]] = {}
    skipped: list[str] = []
    for name, entry in sorted(registry.servers.items()):
        if name.lower() in local_only:
            skipped.append(f"server {name}: local-only")
            continue
        if not isinstance(entry, dict) or not (
            entry.get("command") or entry.get("url")
        ):
            continue
        shared: dict[str, Any] = {
            k: entry[k] for k in _KEEP_SERVER_KEYS if entry.get(k)
        }
        if "args" in shared:
            shared["args"] = [str(a) for a in shared["args"]]
        for kind in ("env", "env_from", "headers"):
            placeholders = _env_placeholders(entry.get(kind), kind)
            if placeholders:
                shared[kind] = placeholders
        text = json.dumps(shared)
        if find_secrets(shared) or looks_secret(text) or str(paths.home) in text:
            skipped.append(
                f"server {name}: holds a secret or a path inside your home folder"
            )
            continue
        out[name] = shared
    return out, skipped


def shareable_connections(
    paths: HubPaths,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    from workgraph.agents import connections

    out: dict[str, dict[str, Any]] = {}
    skipped: list[str] = []
    for name, conn in sorted(connections.load_connections(paths).items()):
        shared = dict(conn)
        secret = shared.get("secret")
        if isinstance(secret, str):
            shared["secret"] = placeholder_reference(secret)
        if shared.get("username"):
            shared["username"] = "<username>"
        tls = shared.get("tls")
        if isinstance(tls, dict):
            shared["tls"] = {
                k: (v if k == "enabled" else "<path>") for k, v in tls.items()
            }
        if find_secrets(shared) or looks_secret(json.dumps(shared)):
            skipped.append(f"connection {name}: holds a secret value")
            continue
        out[name] = shared
    return out, skipped


def _lock_entries(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads((paths.agents_dir / ".skill-lock.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    skills = data.get("skills") if isinstance(data, dict) else None
    return skills if isinstance(skills, dict) else {}


def owned_skills(paths: HubPaths) -> list[str]:
    """Skills the user wrote: real folders, not linked, not installer-owned."""
    base = paths.skills_dir
    if not base.is_dir():
        return []
    lock = _lock_entries(paths)
    out = []
    for skill in sorted(base.iterdir()):
        if skill.is_symlink() or not skill.is_dir():
            continue
        if skill.name in lock or skill.name in backup.INSTALLER_SKILLS:
            continue
        if not (skill / "SKILL.md").is_file():
            continue
        try:
            head = (skill / "SKILL.md").read_text(encoding="utf-8")[:2000]
        except (OSError, UnicodeDecodeError):
            continue
        if backup.is_gstack_skill(head):
            continue
        out.append(skill.name)
    return out


def _copy_skill(src: Path, dest: Path) -> list[str]:
    """Copy one skill; return secret hits (then nothing is copied)."""
    files = []
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(part in backup.SKIP_PARTS for part in rel.parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.endswith(backup.SKIP_SUFFIXES):
            continue
        hits = backup.scan_file(path)
        if hits:
            return [f"{rel}: {', '.join(hits)}"]
        files.append(rel)
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, target)
    return []


README = """# Team agent bundle

Written by `workgraph agents bundle export` on {date} (workgraph {version}).
It holds no secrets: every value that would be one is a placeholder.

## What is inside

{contents}

## Import (each teammate)

1. Commit this folder's content at the root of a team repo that workgraph
   already knows (it is under your watched folders). The important file is
   `.workgraph/agents.toml`, the team profile.
2. Run `workgraph agents sync`. The servers in the team profile are staged as
   **pending**; nothing is started.
3. Review them in `~/.mcp/servers.json` under `_pending`, then run
   `workgraph agents approve <name>` for each one you want.
4. Fill in the placeholders on your machine:
   - `env` / `env_from` keys listed in `mcp-servers.json`: add your own
     values or references (`workgraph agents mcp ...`), never a literal secret.
   - `keychain:<service>/<account>` and `<username>` in `connections.json`:
     use your own account; add each connection with
     `workgraph agents connections add`.
5. Prompt triggers (`triggers.json`): copy the ones you want into
   `~/.agents/hooks.json` under `"triggers"`, then `workgraph agents sync`.
6. Skills (`skills/`): copy a folder into `~/.agents/skills/` to use it.
7. Run configurations (`.workgraph/runconfigs.toml`): in the workspace,
   `workgraph runconfigs apply` (dry run), then `--yes`.
"""


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("workgraph")
    except PackageNotFoundError:  # a) not installed as a package (a checkout)
        return "unknown"


def _write(out: Path, rel: str | Path, text: str, result: BundleResult) -> None:
    target = out / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    result.files.append(str(rel))


# The only names an export writes at the top level; a refresh deletes nothing
# else, whatever an earlier (possibly edited) bundle.json lists.
BUNDLE_FILES = (
    "README.md",
    "bundle.json",
    "mcp-servers.json",
    "connections.json",
    "triggers.json",
    ".workgraph/agents.toml",
    ".workgraph/runconfigs.toml",
)


def _clear_earlier_bundle(out: Path) -> None:
    """Delete an earlier export's own files, never anything outside ``out``
    and never through a symlink."""
    base = out.resolve()
    for rel in BUNDLE_FILES:
        target = out / rel
        if target.is_symlink() or not target.is_file():
            continue
        if target.resolve().is_relative_to(base):
            target.unlink()
    skills = out / "skills"
    if skills.is_dir() and not skills.is_symlink():
        shutil.rmtree(skills)


def export_bundle(
    paths: HubPaths,
    out_dir: Path,
    *,
    include_skills: Sequence[str] | None = None,
    runconfigs: Path | None = None,
) -> BundleResult:
    """Write the bundle. ``include_skills``: None = none, ``["all"]`` = all owned."""
    out = out_dir.expanduser().resolve()
    runconfigs_text = None
    if runconfigs is not None:  # validate before anything is written
        from workgraph import runconfigs as rc

        manifest_path = runconfigs if runconfigs.is_file() else runconfigs / rc.MANIFEST
        rc.load_manifest(manifest_path)  # refuses literal secrets
        runconfigs_text = manifest_path.read_text(encoding="utf-8")
    if out.exists() and any(out.iterdir()) and not (out / "bundle.json").is_file():
        raise ValueError(f"{out} is not empty and is not an earlier bundle")
    if (out / "bundle.json").is_file():  # refresh an earlier bundle in place
        _clear_earlier_bundle(out)
    out.mkdir(parents=True, exist_ok=True)
    result = BundleResult(out)
    result.available_skills = owned_skills(paths)

    servers, skipped = shareable_servers(paths)
    result.skipped += skipped
    if servers:
        result.servers = sorted(servers)
        _write(
            out,
            "mcp-servers.json",
            json.dumps({"servers": servers}, indent=2) + "\n",
            result,
        )
        profile = {
            name: {k: v for k, v in entry.items() if k in _KEEP_SERVER_KEYS}
            for name, entry in servers.items()
        }
        _write(out, PROFILE, render_profile(profile), result)

    conns, skipped = shareable_connections(paths)
    result.skipped += skipped
    if conns:
        result.connections = sorted(conns)
        _write(
            out,
            "connections.json",
            json.dumps({"connections": conns}, indent=2, sort_keys=True) + "\n",
            result,
        )

    from workgraph.agents.trigger import load_triggers

    triggers = load_triggers(paths.home)
    if triggers:
        _write(
            out,
            "triggers.json",
            json.dumps({"triggers": triggers}, indent=2, sort_keys=True) + "\n",
            result,
        )

    if runconfigs_text is not None:
        if str(paths.home) in runconfigs_text:
            result.skipped.append(
                "runconfigs: uses paths inside your home folder; make repo paths "
                "relative to the workspace first"
            )
        else:
            _write(out, RUNCONFIGS, runconfigs_text, result)

    if include_skills:
        wanted = (
            result.available_skills
            if list(include_skills) == ["all"]
            else list(include_skills)
        )
        unknown = [s for s in wanted if s not in result.available_skills]
        if unknown:
            raise ValueError(
                f"not a skill you own: {', '.join(unknown)} "
                f"(yours: {', '.join(result.available_skills) or 'none'})"
            )
        for name in wanted:
            hits = _copy_skill(paths.skills_dir / name, out / "skills" / name)
            if hits:
                result.skipped.append(f"skill {name}: {hits[0]}")
            else:
                result.skills.append(name)

    # Belt and braces: scan everything written; delete any file with a hit.
    for rel, hits in backup.scan_tree(out):
        if rel in ("README.md", "bundle.json"):
            continue
        (out / rel).unlink()
        if rel in result.files:
            result.files.remove(rel)
        result.skipped.append(f"{rel}: removed, secret rule {', '.join(hits)}")

    contents = [f"- `{f}`" for f in result.files] + [
        f"- `skills/{s}/`" for s in result.skills
    ]
    _write(
        out,
        "README.md",
        README.format(
            date=time.strftime("%Y-%m-%d"),
            version=_version(),
            contents="\n".join(contents) or "- (nothing to share yet)",
        ),
        result,
    )
    meta = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "workgraph": _version(),
        "servers": result.servers,
        "connections": result.connections,
        "skills": result.skills,
        "files": [*result.files, "bundle.json"],
    }
    write_text_atomic(out / "bundle.json", json.dumps(meta, indent=2) + "\n")
    return result


# ---- CLI -----------------------------------------------------------------------------
def add_bundle_parser(
    asub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    bundle = asub.add_parser(
        "bundle", help="Share your setup with a team (no secrets; staged on import)"
    )
    bsub = bundle.add_subparsers(dest="bundle_command", required=True)
    export = bsub.add_parser("export", help="Write the shareable part to a folder")
    export.add_argument("out", type=Path, help="Folder to write (new, or a bundle)")
    export.add_argument(
        "--skills",
        default="",
        help="Comma-separated skills you own to include, or 'all' (default: none)",
    )
    export.add_argument(
        "--runconfigs",
        type=Path,
        help="Run-configuration manifest or workspace (default: nearest "
        ".workgraph/runconfigs.toml above the current folder)",
    )
    imp = bsub.add_parser(
        "import",
        help="Add a bundle's connections, stage its triggers, copy chosen skills "
        "(dry run unless --yes)",
    )
    imp.add_argument("folder", type=Path, help="Folder that holds bundle.json")
    imp.add_argument("--skills", default="", help="Comma-separated, or 'all'")
    imp.add_argument("--yes", action="store_true", help="Apply (default: dry run)")
    imp.add_argument("--json", action="store_true")


def _cmd_import(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.bundle_import import import_bundle

    skills = [s.strip() for s in args.skills.split(",") if s.strip()]
    try:
        result = import_bundle(paths, args.folder, apply=args.yes, skills=skills)
    except ValueError as exc:
        print(f"bundle import: {exc}")
        return 2
    if args.json:
        print(json.dumps({"applied": bool(args.yes), **result.to_json()}, indent=2))
        return 0
    verb = "" if args.yes else "would "
    for name in result.connections:
        print(f"  {verb}add connection {name}")
    for name in result.triggers:
        print(f"  {verb}stage trigger {name} (apply: workgraph agents pending apply)")
    for name in result.skills:
        print(f"  {verb}copy skill {name}")
    for note in result.skipped:
        print(f"  skipped: {note}")
    if result.available_skills and not skills:
        print("  skills in the bundle (add with --skills a,b or all): "
              + ", ".join(result.available_skills))  # fmt: skip
    if result.todos:
        print(f"  todos opened: {', '.join(result.todos)}")
    if not args.yes:
        print("dry run: nothing changed; run again with --yes")
    return 0


def cmd_bundle(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.bundle_command == "import":
        return _cmd_import(args, paths)
    if args.bundle_command != "export":
        raise ValueError(f"unknown bundle command {args.bundle_command!r}")
    runconfigs = args.runconfigs
    if runconfigs is None:
        from workgraph import runconfigs as rc

        runconfigs = rc.find_manifest(Path.cwd())
    skills = [s.strip() for s in args.skills.split(",") if s.strip()]
    result = export_bundle(
        paths, args.out, include_skills=skills or None, runconfigs=runconfigs
    )
    print(f"bundle written to {result.out}")
    for rel in result.files:
        print(f"  {rel}")
    for name in result.skills:
        print(f"  skills/{name}/")
    for note in result.skipped:
        print(f"  skipped: {note}")
    if not skills and result.available_skills:
        print(
            "  skills you own (add with --skills a,b or --skills all): "
            + ", ".join(result.available_skills)
        )
    print("next: commit the folder's content at a team repo root; see its README.md")
    return 0
