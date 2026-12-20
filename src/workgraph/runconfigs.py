# SPDX-License-Identifier: Apache-2.0
"""Run configurations as data (product plan C7).

One manifest per workspace, ``.workgraph/runconfigs.toml``, describes how to
start each service locally per environment. ``workgraph runconfigs apply``
turns it into the files each tool reads, inside each service's repo:

- IntelliJ: ``.run/<name> [<env>].xml`` (Spring Boot, Application, or a shell
  configuration that runs the CLI script);
- VS Code family: entries in ``.vscode/launch.json`` marked ``"workgraph":
  true`` (merged; entries without the mark are never touched; a file that is
  not plain JSON, e.g. JSONC with comments, is left alone);
- a CLI script ``.workgraph/run/<name>-<env>.sh``;
- Eclipse (opt-in, ``eclipse = true`` at the top of the manifest):
  ``.workgraph/eclipse/<name> [<env>].launch`` (a Spring Boot launch for
  Spring Tools, a Java application launch, or a program launch that runs the
  CLI script). Eclipse finds ``.launch`` files anywhere in an imported project.

Git stays clean: every generated path goes into the repo's
``.git/info/exclude`` (a managed block), and a path git already tracks is
never written. Secrets are references only (``keychain:``, ``cmd:``, ``$VAR``):
the CLI script resolves them at launch, IDE files never hold a value.

Manifest::

    environments = ["qa", "preprod"]        # optional; default: profile keys
    eclipse = true                          # optional; also write .launch files

    [[service]]
    name = "orders"
    repo = "orders-service"                 # relative to the workspace
    kind = "spring-boot"            # spring-boot|java|node|python|command
    main_class = "com.example.OrdersApplication"
    module = "orders"                       # IntelliJ module / Python module
    java_version = "17"             # optional; else pom.xml / build.gradle
    cloud_profile = "orders-dev"            # AWS_PROFILE
    port = 8081
    vm_args = ["-Xmx1g"]
    args = []
    command = ["npm", "run", "start"]       # node / command (python: optional)
    [service.profiles]                      # per environment
    qa = "qa,local"
    [service.env]                           # every environment
    LOG_LEVEL = "debug"
    DB_PASSWORD = "keychain:orders-db/dev"  # a reference, never a value
    [service.env_by_environment.qa]
    FEATURE_X = "on"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report as _report
from workgraph.paths import HubPaths
from workgraph.runconfigs_manifest import _ENV_RE as _ENV_RE
from workgraph.runconfigs_manifest import _GRADLE_RES as _GRADLE_RES
from workgraph.runconfigs_manifest import _NAME_RE as _NAME_RE
from workgraph.runconfigs_manifest import _VAR_NAME_RE as _VAR_NAME_RE
from workgraph.runconfigs_manifest import KINDS as KINDS
from workgraph.runconfigs_manifest import MANIFEST as MANIFEST
from workgraph.runconfigs_manifest import Manifest as Manifest
from workgraph.runconfigs_manifest import Service as Service
from workgraph.runconfigs_manifest import _env_table as _env_table
from workgraph.runconfigs_manifest import _str_list as _str_list
from workgraph.runconfigs_manifest import _strip_xml as _strip_xml
from workgraph.runconfigs_manifest import check_env_value as check_env_value
from workgraph.runconfigs_manifest import java_version as java_version
from workgraph.runconfigs_manifest import load_manifest as load_manifest
from workgraph.runconfigs_manifest import parse_manifest as parse_manifest
from workgraph.runconfigs_render import MARK as MARK
from workgraph.runconfigs_render import Resolved as Resolved
from workgraph.runconfigs_render import _eattr as _eattr
from workgraph.runconfigs_render import _env_ref_name as _env_ref_name
from workgraph.runconfigs_render import _intellij_type as _intellij_type
from workgraph.runconfigs_render import _launch_argv as _launch_argv
from workgraph.runconfigs_render import _opt as _opt
from workgraph.runconfigs_render import _ref_shell as _ref_shell
from workgraph.runconfigs_render import _split_env as _split_env
from workgraph.runconfigs_render import java_major as java_major
from workgraph.runconfigs_render import render_eclipse as render_eclipse
from workgraph.runconfigs_render import render_intellij as render_intellij
from workgraph.runconfigs_render import render_script as render_script
from workgraph.runconfigs_render import render_vscode as render_vscode
from workgraph.secrets import is_reference, load_providers
from workgraph.secrets import looks_secret as looks_secret
from workgraph.secrets import secret_value as secret_value
from workgraph.state import write_text_atomic

RECORD = Path(".workgraph") / "run" / ".generated.json"
EXCLUDE_BEGIN = "# >>> workgraph runconfigs (managed) >>>"
EXCLUDE_END = "# <<< workgraph runconfigs (managed) <<<"
LAUNCH = Path(".vscode") / "launch.json"

JdkFinder = Callable[[str], "str | None"]


def find_manifest(start: Path) -> Path | None:
    """The nearest ``.workgraph/runconfigs.toml`` at or above ``start``."""
    start = start.expanduser().resolve()
    for folder in (start, *start.parents):
        if (folder / MANIFEST).is_file():
            return folder / MANIFEST
    return None


def default_jdk_finder(version: str) -> str | None:
    """JDK home for a major version via macOS ``/usr/libexec/java_home``."""
    tool = Path("/usr/libexec/java_home")
    if not tool.exists():
        return None
    try:
        done = subprocess.run(
            [str(tool), "-v", str(java_major(version)), "-F"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    home = done.stdout.strip()
    return home if done.returncode == 0 and home else None


def resolve(
    service: Service, env: str, jdk_finder: JdkFinder = default_jdk_finder
) -> Resolved:
    notes: list[str] = []
    java = jdk = ""
    if service.kind in ("spring-boot", "java"):
        java = service.java_version or java_version(service.repo) or ""
        if not java:
            notes.append("no Java version in the manifest, pom.xml or build.gradle")
        else:
            jdk = jdk_finder(java) or ""
            if not jdk:
                notes.append(
                    f"no JDK {java_major(java)} found; the IDE uses its default JDK"
                )
    env_vars: dict[str, str] = dict(service.env)
    env_vars.update(service.env_by_environment.get(env, {}))
    profiles = service.profiles.get(env, "")
    if service.kind == "spring-boot" and profiles:
        env_vars.setdefault("SPRING_PROFILES_ACTIVE", profiles)
    if service.cloud_profile:
        env_vars.setdefault("AWS_PROFILE", service.cloud_profile)
    if service.port is not None and service.kind in ("spring-boot",):
        env_vars.setdefault("SERVER_PORT", str(service.port))
    elif service.port is not None:
        env_vars.setdefault("PORT", str(service.port))
    return Resolved(service, env, java, jdk, profiles, env_vars, tuple(notes))


# ---- git ---------------------------------------------------------------------------
def _git(repo: Path, *args: str) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return done.returncode, done.stdout


def tracked(repo: Path, rels: Iterable[str]) -> set[str]:
    rels = list(rels)
    if not rels:
        return set()
    code, out = _git(repo, "--literal-pathspecs", "ls-files", "-z", "--", *rels)
    return set(out.split("\0")) - {""} if code == 0 else set()


def exclude_file(repo: Path) -> Path | None:
    code, out = _git(repo, "rev-parse", "--git-common-dir")
    if code != 0 or not out.strip():
        return None
    common = Path(out.strip())
    if not common.is_absolute():
        common = repo / common
    return common.resolve() / "info" / "exclude"


def _exclude_pattern(rel: str) -> str:
    escaped = re.sub(r"([\[\]*?!#\\])", r"\\\1", rel)
    if escaped.endswith(" "):
        escaped = escaped[:-1] + "\\ "
    return "/" + escaped


def exclude_block(rels: Iterable[str]) -> str:
    lines = [EXCLUDE_BEGIN, *sorted({_exclude_pattern(r) for r in rels}), EXCLUDE_END]
    return "\n".join(lines)


def _merge_exclude(text: str, block: str) -> str:
    pattern = re.escape(EXCLUDE_BEGIN) + r".*?" + re.escape(EXCLUDE_END)
    if EXCLUDE_BEGIN in text:
        return re.sub(pattern, lambda _m: block, text, flags=re.S)
    return (text.rstrip("\n") + "\n\n" + block + "\n").lstrip("\n")


# ---- apply / doctor ----------------------------------------------------------------
@dataclass
class Report:
    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def lines(self, dry_run: bool) -> list[str]:
        verb = "would write" if dry_run else "wrote"
        rm = "would remove" if dry_run else "removed"
        out = [f"{verb}: {p}" for p in self.written]
        out += [f"{rm}: {p}" for p in self.removed]
        out += [f"skipped: {p}" for p in self.skipped]
        out += [f"note: {n}" for n in self.notes]
        if not out:
            out.append(f"up to date ({len(self.unchanged)} file(s))")
        return out


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _load_record(repo: Path) -> dict[str, str]:
    try:
        data = json.loads((repo / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = data.get("files") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in files.items()} if isinstance(files, dict) else {}


def _envs(manifest: Manifest, env: str | None) -> tuple[str, ...]:
    if env is None:
        return manifest.environments
    if not _ENV_RE.fullmatch(env):
        raise ValueError(f"bad environment name {env!r}")
    return (env,)


def _launch_merge(
    existing: dict[str, Any], entries: list[dict[str, Any]], keep_marked: set[str]
) -> dict[str, Any]:
    """Unmarked entries stay; marked ones stay only if named in ``keep_marked``."""
    configs = existing.get("configurations", [])
    if not isinstance(configs, list):
        raise ValueError("configurations is not a list")
    keep = [
        c
        for c in configs
        if not (isinstance(c, dict) and c.get("workgraph") is True)
        or c.get("name") in keep_marked
    ]
    out = dict(existing)
    out.setdefault("version", "0.2.0")
    out["configurations"] = keep + entries
    return out


def _generated(service: Service, env: str) -> tuple[str, str, str]:
    """(IntelliJ file, CLI script, Eclipse file) for one service and environment."""
    r = Resolved(service, env, "", "", "", {}, ())
    return r.run_file, r.script, r.eclipse_file


def plan_repo(
    manifest: Manifest,
    repo: Path,
    envs: tuple[str, ...],
    *,
    jdk_finder: JdkFinder = default_jdk_finder,
    providers: dict[str, list[str]] | None = None,
) -> tuple[dict[str, str], set[str], Report]:
    """Desired file contents for one repo: ({rel: text}, stale rels, report)."""
    providers = providers or {}
    report = Report()
    services = [s for s in manifest.services if s.repo == repo]
    resolved = [resolve(s, e, jdk_finder) for s in services for e in envs]
    all_titles = {f"{s.name} [{e}]" for s in services for e in manifest.environments}
    for r in resolved:
        report.notes.extend(f"{r.title}: {n}" for n in r.notes)
        if r.env not in r.service.profiles and r.service.kind == "spring-boot":
            report.notes.append(f"{r.title}: no profile for {r.env}; default profile")
    want: dict[str, str] = {}
    for r in resolved:
        want[r.run_file] = render_intellij(r)
        want[r.script] = render_script(r, providers)
        if manifest.eclipse:
            want[r.eclipse_file] = render_eclipse(r)
    entries = [e for r in resolved if (e := render_vscode(r)) is not None]
    for r in resolved:
        if render_vscode(r) is None:
            report.notes.append(f"{r.title}: no launch.json entry; use {r.script}")
    # launch.json: merge into the current file. Marked entries of other
    # environments stay; marked entries the manifest no longer makes go.
    launch = repo / LAUNCH
    if entries or launch.is_file():
        existing: dict[str, Any] = {"version": "0.2.0", "configurations": []}
        launch_ok = True
        if launch.is_file():
            try:
                loaded = json.loads(launch.read_text(encoding="utf-8") or "{}")
                if not isinstance(loaded, dict):
                    raise ValueError("not an object")
                existing = loaded
            except ValueError:
                launch_ok = False
                report.skipped.append(
                    f"{LAUNCH} (not plain JSON: comments or trailing commas; "
                    "left alone, add the entries by hand or remove the comments)"
                )
        if launch_ok:
            other_envs = all_titles - {r.title for r in resolved}
            merged = _launch_merge(existing, entries, other_envs)
            if merged != existing or not launch.is_file():
                want[str(LAUNCH)] = json.dumps(merged, indent=2) + "\n"
    # Stale generated files: recorded before, no longer produced by the manifest.
    record = _load_record(repo)
    produced_all = {
        p
        for s in services
        for e in manifest.environments
        for p in _generated(s, e)
        if manifest.eclipse or not p.endswith(".launch")
    }
    stale = {
        rel
        for rel in record
        if rel != str(LAUNCH) and rel not in want and rel not in produced_all
    }
    return want, stale, report


def _is_ours(path: Path) -> bool:
    try:
        return MARK in path.read_text(encoding="utf-8", errors="ignore")[:400]
    except OSError:
        return False


def apply(
    manifest: Manifest,
    env: str | None = None,
    *,
    dry_run: bool = True,
    repos: Iterable[Path] | None = None,
    jdk_finder: JdkFinder = default_jdk_finder,
    paths: HubPaths | None = None,
) -> Report:
    """Write every generated file; dry run (the default) only reports."""
    envs = _envs(manifest, env)
    providers = load_providers(paths or HubPaths.default())
    wanted_repos = {p.resolve() for p in repos} if repos is not None else None
    total = Report()
    for repo in sorted({s.repo for s in manifest.services}):
        if wanted_repos is not None and repo not in wanted_repos:
            continue
        if not repo.is_dir():
            total.skipped.append(f"{repo} (repo folder not found)")
            continue
        want, stale, report = plan_repo(
            manifest, repo, envs, jdk_finder=jdk_finder, providers=providers
        )
        total.notes.extend(report.notes)
        total.skipped.extend(f"{repo.name}/{s}" for s in report.skipped)
        is_tracked = tracked(repo, [*want, *stale])
        record = _load_record(repo)
        for rel, text in sorted(want.items()):
            label = f"{repo.name}/{rel}"
            if rel in is_tracked:
                total.skipped.append(f"{label} (tracked by git; not touched)")
                continue
            target = repo / rel
            if target.is_file() and target.read_text(encoding="utf-8") == text:
                total.unchanged.append(label)
                record[rel] = _sha(text)
                continue
            total.written.append(label)
            record[rel] = _sha(text)
            if dry_run:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(target, text, mode=0o755 if rel.endswith(".sh") else None)
        for rel in sorted(stale):
            record.pop(rel, None)
            target = repo / rel
            if rel in is_tracked or not target.is_file() or not _is_ours(target):
                continue
            total.removed.append(f"{repo.name}/{rel}")
            if not dry_run:
                target.unlink()
        if dry_run:
            continue
        excludes = [r for r in record if r not in is_tracked]
        excl = exclude_file(repo)
        if excl is not None:
            text = excl.read_text(encoding="utf-8") if excl.is_file() else ""
            new = _merge_exclude(
                text, exclude_block([*excludes, str(RECORD), ".workgraph/run/"])
            )
            if new != text:
                excl.parent.mkdir(parents=True, exist_ok=True)
                write_text_atomic(excl, new)
        (repo / RECORD).parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            repo / RECORD,
            json.dumps({"manifest": str(manifest.path), "files": record}, indent=2)
            + "\n",
        )
    return total


def doctor(
    manifest: Manifest,
    *,
    jdk_finder: JdkFinder = default_jdk_finder,
    paths: HubPaths | None = None,
) -> list[str]:
    """Problems: missing or stale generated files, git hygiene. [] = healthy."""
    problems: list[str] = []
    providers = load_providers(paths or HubPaths.default())
    for repo in sorted({s.repo for s in manifest.services}):
        if not repo.is_dir():
            problems.append(f"{repo}: repo folder not found")
            continue
        want, stale, report = plan_repo(
            manifest,
            repo,
            manifest.environments,
            jdk_finder=jdk_finder,
            providers=providers,
        )
        problems.extend(f"{repo.name}: {s}" for s in report.skipped)
        is_tracked = tracked(repo, [*want, *stale])
        for rel, text in sorted(want.items()):
            target = repo / rel
            if rel in is_tracked:
                problems.append(f"{repo.name}/{rel}: tracked by git (not managed)")
            elif not target.is_file():
                problems.append(f"{repo.name}/{rel}: missing")
            elif target.read_text(encoding="utf-8") != text:
                problems.append(f"{repo.name}/{rel}: stale")
        for rel in sorted(stale):
            if (repo / rel).is_file():
                problems.append(f"{repo.name}/{rel}: no longer in the manifest")
        excl = exclude_file(repo)
        if excl is not None:
            text = excl.read_text(encoding="utf-8") if excl.is_file() else ""
            if want and EXCLUDE_BEGIN not in text:
                problems.append(
                    f"{repo.name}: generated files not in .git/info/exclude"
                )
            code, out = _git(
                repo, "--literal-pathspecs", "status", "--porcelain", "--", *want
            )
            if code == 0 and out.strip():
                problems.append(f"{repo.name}: generated files show in git status")
    return problems


def list_lines(
    manifest: Manifest, *, jdk_finder: JdkFinder = default_jdk_finder
) -> list[str]:
    rows = [f"manifest {manifest.path}"]
    for s in manifest.services:
        for e in manifest.environments:
            r = resolve(s, e, jdk_finder)
            bits = [s.kind]
            if r.profiles:
                bits.append(f"profiles {r.profiles}")
            if r.java:
                bits.append(f"java {r.java}" + ("" if r.jdk else " (no JDK)"))
            if s.cloud_profile:
                bits.append(f"AWS_PROFILE {s.cloud_profile}")
            refs = sorted(k for k, v in r.env_vars.items() if is_reference(v))
            if refs:
                bits.append("refs " + ",".join(refs))
            rows.append(f"  {r.title:<32} {'; '.join(bits)}  ({s.repo.name})")
    return rows


def heal(repo_path: Path, *, jdk_finder: JdkFinder = default_jdk_finder) -> list[str]:
    """Re-apply after checkout/merge/rebase. No manifest: nothing. Never raises."""
    try:
        repo = repo_path.expanduser().resolve()
        manifest_path = find_manifest(repo)
        if manifest_path is None:
            return []
        manifest = load_manifest(manifest_path)
        if not any(s.repo == repo for s in manifest.services):
            return []
        report = apply(
            manifest, None, dry_run=False, repos=[repo], jdk_finder=jdk_finder
        )
        return report.written + report.removed
    except Exception as exc:
        _report.exception("runconfigs", "heal", exc)
        return [f"runconfigs heal failed for {repo_path}: {exc}"]


# ---- CLI ---------------------------------------------------------------------------
def add_runconfigs_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    parser = sub.add_parser(
        "runconfigs",
        help="IDE and CLI run configurations from .workgraph/runconfigs.toml",
    )
    rsub = parser.add_subparsers(dest="runconfigs_command", required=True)
    for name, text in (
        ("apply", "Write IntelliJ, VS Code and CLI configs (dry run unless --yes)"),
        ("list", "Services, environments, profiles and Java versions"),
        ("doctor", "Missing or stale generated files"),
    ):
        p = rsub.add_parser(name, help=text)
        p.add_argument(
            "--manifest",
            type=Path,
            help="Manifest file or workspace folder (default: nearest "
            ".workgraph/runconfigs.toml above the current folder)",
        )
        if name == "apply":
            p.add_argument("--env", help="One environment (default: all)")
            p.add_argument("--yes", action="store_true", help="Write the files")


def _manifest_from(args: argparse.Namespace) -> Manifest:
    if args.manifest is not None:
        return load_manifest(args.manifest)
    found = find_manifest(Path.cwd())
    if found is None:
        raise ValueError(f"no {MANIFEST} here or above; pass --manifest PATH")
    return load_manifest(found)


def cmd_runconfigs(args: argparse.Namespace) -> int:
    try:
        manifest = _manifest_from(args)
        command = args.runconfigs_command
        if command == "list":
            print("\n".join(list_lines(manifest)))
            return 0
        if command == "doctor":
            problems = doctor(manifest)
            for line in problems or ["run configurations: ok"]:
                print(line)
            if problems:
                print("fix: workgraph runconfigs apply --yes")
            return 1 if problems else 0
        report = apply(manifest, args.env, dry_run=not args.yes)
        for line in report.lines(dry_run=not args.yes):
            print(line)
        if not args.yes and (report.written or report.removed):
            print(
                "dry run: add --yes to write (generated paths go to .git/info/exclude)"
            )
        return 0
    except ValueError as exc:
        print(f"error: {exc}")
        return 2
