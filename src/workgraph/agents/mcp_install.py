# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents mcp install``: install an MCP server package safely (B3.4).

Three kinds, each with supply-chain limits, because agents then run this code:

- **npm** into ``~/.mcp/node``: exact version pin, ``--ignore-scripts`` unless
  install scripts are allowed for this package, and a **minimum release age**
  (default 14 days) read from ``npm view <pkg> time --json``. Without
  ``--version`` the newest stable release that is old enough is chosen; a
  named version that is too young is refused.
- **uv** tools: ``uv tool install name==version``. workgraph reads no package
  index itself, so ``--version`` is required; the age limit is passed to uv as
  ``--exclude-newer <cutoff>``, which uv applies to the package and every
  dependency.
- **GitHub release binaries**: the download URL and the checksum URL are
  given by the user. Both are fetched with ``curl -fsSL``. The install fails
  when the checksum file is empty, holds no SHA-256 (the field case was a
  9-byte "Not Found" page) or does not match. Release age is not known
  offline and is reported as not checked.

``flag_drift`` runs a registered server's command with ``--help`` and lists
registry ``--flags`` the help text no longer mentions.

Every subprocess goes through an injectable runner, so tests never touch the
network.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

KINDS = ("npm", "uv", "github")
DEFAULT_MIN_AGE_DAYS = 14
HELP_TIMEOUT = 10.0
INSTALL_TIMEOUT = 600.0

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, check=False, timeout=INSTALL_TIMEOUT
    )


def _run_help(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=HELP_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


@dataclass
class InstallSpec:
    kind: str
    package: str
    version: str | None = None
    url: str | None = None
    sha256_url: str | None = None
    allow_scripts: bool = False

    def validate(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"--kind must be one of {', '.join(KINDS)}")
        if not re.fullmatch(r"(@[\w.-]+/)?[\w.-]+", self.package):
            raise ValueError(f"not a package name: {self.package!r}")
        if self.version is not None and not re.fullmatch(
            r"[0-9][\w.+-]*", self.version
        ):
            raise ValueError(f"not a version: {self.version!r}")
        if self.kind == "uv" and not self.version:
            raise ValueError(
                "uv installs need --version (workgraph reads no package index)"
            )
        if self.kind == "github":
            for label, value in (
                ("--url", self.url),
                ("--sha256-url", self.sha256_url),
            ):
                if not value or not value.startswith("https://"):
                    raise ValueError(f"github installs need an https:// {label}")


@dataclass
class InstallResult:
    spec: InstallSpec
    ok: bool
    version: str = ""
    installed: str = ""  # where it went
    notes: list[str] = field(default_factory=list)
    error: str = ""


def node_dir(paths: HubPaths) -> Path:
    return paths.mcp_dir / "node"


def bin_dir(paths: HubPaths) -> Path:
    return paths.mcp_dir / "bin"


def plan_install(
    spec: InstallSpec, *, min_age_days: int = DEFAULT_MIN_AGE_DAYS
) -> list[str]:
    """What ``install`` will do, as readable lines (nothing runs)."""
    spec.validate()
    if spec.kind == "npm":
        scripts = (
            "install scripts ALLOWED" if spec.allow_scripts else "--ignore-scripts"
        )
        which = spec.version or f"newest release older than {min_age_days} days"
        return [
            f"read publish times: npm view {spec.package} time --json",
            f"pick {which}; refuse anything younger than {min_age_days} days",
            f"npm install --save-exact {scripts} into ~/.mcp/node",
        ]
    if spec.kind == "uv":
        return [
            f"uv tool install {spec.package}=={spec.version} "
            f"--exclude-newer <today - {min_age_days} days>",
        ]
    return [
        f"download {spec.url} (curl -fsSL)",
        f"download checksum {spec.sha256_url}; fail if missing, not hex or mismatched",
        f"install to ~/.mcp/bin/{spec.package} (mode 0755)",
        "release age: not checked (no publish time offline)",
    ]


# ---- versions and ages -----------------------------------------------------------
def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", version.split("+")[0])[:4])


def _is_stable(version: str) -> bool:
    return bool(re.fullmatch(r"\d+(\.\d+)*", version))


def _parse_time(value: str) -> dt.datetime:
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=dt.UTC)


def pick_npm_version(
    times: dict[str, Any],
    *,
    wanted: str | None,
    min_age_days: int,
    now: dt.datetime,
) -> tuple[str, int]:
    """(version, age in days) or ValueError naming why nothing qualifies."""
    ages: dict[str, int] = {}
    for version, stamp in times.items():
        if version in ("created", "modified") or not isinstance(stamp, str):
            continue
        try:
            ages[version] = (now - _parse_time(stamp)).days
        except ValueError:
            continue
    if wanted is not None:
        if wanted not in ages:
            raise ValueError(f"version {wanted} is not published")
        if ages[wanted] < min_age_days:
            raise ValueError(
                f"version {wanted} is {ages[wanted]} day(s) old; the minimum "
                f"release age is {min_age_days} days (--min-age-days to change)"
            )
        return wanted, ages[wanted]
    old_enough = [v for v, age in ages.items() if _is_stable(v) and age >= min_age_days]
    if not old_enough:
        raise ValueError(f"no stable release is at least {min_age_days} days old")
    best = max(old_enough, key=_version_key)
    return best, ages[best]


# ---- checksums -------------------------------------------------------------------
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


def parse_checksum(text: str, filename: str) -> str:
    """The SHA-256 for ``filename`` from a checksum file.

    Accepts a bare hash, ``hash  name`` / ``hash *name`` lines (sha256sum) and
    ``SHA256 (name) = hash`` (BSD). Raises ValueError when the text is empty or
    holds no 64-hex hash for this file.
    """
    if not text.strip():
        raise ValueError("checksum file is missing or empty")
    bare: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        bsd = re.fullmatch(r"SHA256 \((.+)\) = ([0-9a-fA-F]{64})", line)
        if bsd:
            if Path(bsd.group(1)).name == filename:
                return bsd.group(2).lower()
            continue
        parts = line.split()
        if not _HEX64.match(parts[0]):
            continue
        if len(parts) == 1:
            bare.append(parts[0].lower())
        elif Path(parts[1].lstrip("*")).name == filename:
            return parts[0].lower()
    if len(bare) == 1:
        return bare[0]
    preview = text.strip()[:40].replace("\n", " ")
    raise ValueError(
        f"checksum file holds no SHA-256 for {filename} ({len(text)} bytes: "
        f"{preview!r})"
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_member(archive: Path, member: str, dest: Path) -> None:
    """Copy the one regular file named ``member`` out of a tar or zip archive."""
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            infos = [
                i
                for i in zf.infolist()
                if not i.is_dir() and Path(i.filename).name == member
            ]
            if len(infos) != 1:
                raise ValueError(f"archive has {len(infos)} file(s) named {member}")
            with zf.open(infos[0]) as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
        return
    with tarfile.open(archive) as tf:
        members = [
            m for m in tf.getmembers() if m.isfile() and Path(m.name).name == member
        ]
        if len(members) != 1:
            raise ValueError(f"archive has {len(members)} file(s) named {member}")
        handle = tf.extractfile(members[0])
        if handle is None:
            raise ValueError(f"cannot read {member} from the archive")
        with handle, dest.open("wb") as out:
            shutil.copyfileobj(handle, out)


_ARCHIVE = (".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar", ".zip")


# ---- install ---------------------------------------------------------------------
def install(
    paths: HubPaths,
    spec: InstallSpec,
    *,
    allow_scripts: bool = False,
    min_age_days: int = DEFAULT_MIN_AGE_DAYS,
    now: dt.datetime | None = None,
    run: Runner = _run,
) -> InstallResult:
    spec.validate()
    now = now or dt.datetime.now(dt.UTC)
    try:
        if spec.kind == "npm":
            return _install_npm(
                paths, spec, allow_scripts or spec.allow_scripts, min_age_days, now, run
            )
        if spec.kind == "uv":
            return _install_uv(spec, min_age_days, now, run)
        return _install_github(paths, spec, run)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return InstallResult(spec, False, error=str(exc))


def _failed(done: subprocess.CompletedProcess[str], what: str) -> str:
    lines = (done.stderr or done.stdout or "").strip().splitlines()
    return f"{what} failed (exit {done.returncode}): {lines[-1][:200] if lines else ''}"


def _install_npm(
    paths: HubPaths,
    spec: InstallSpec,
    allow_scripts: bool,
    min_age_days: int,
    now: dt.datetime,
    run: Runner,
) -> InstallResult:
    view = run(["npm", "view", spec.package, "time", "--json"])
    if view.returncode != 0:
        return InstallResult(spec, False, error=_failed(view, "npm view"))
    try:
        times = json.loads(view.stdout or "{}")
    except ValueError:
        return InstallResult(spec, False, error="npm view did not return JSON")
    if not isinstance(times, dict):
        return InstallResult(spec, False, error="npm view returned no publish times")
    version, age = pick_npm_version(
        times, wanted=spec.version, min_age_days=min_age_days, now=now
    )
    folder = node_dir(paths)
    folder.mkdir(parents=True, exist_ok=True)
    argv = ["npm", "install", "--save-exact", "--no-audit", "--no-fund"]
    if not allow_scripts:
        argv.append("--ignore-scripts")
    argv += ["--prefix", str(folder), f"{spec.package}@{version}"]
    done = run(argv)
    if done.returncode != 0:
        return InstallResult(spec, False, version=version, error=_failed(done, "npm"))
    notes = [f"release age {age} days (minimum {min_age_days})"]
    notes.append(
        "install scripts ran (allowed)" if allow_scripts else "install scripts off"
    )
    return InstallResult(
        spec, True, version=version, installed=str(folder), notes=notes
    )


def _install_uv(
    spec: InstallSpec, min_age_days: int, now: dt.datetime, run: Runner
) -> InstallResult:
    cutoff = (now - dt.timedelta(days=min_age_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    argv = [
        "uv", "tool", "install", f"{spec.package}=={spec.version}",
        "--exclude-newer", cutoff,
    ]  # fmt: skip
    done = run(argv)
    if done.returncode != 0:
        return InstallResult(
            spec,
            False,
            version=spec.version or "",
            error=_failed(done, "uv tool install")
            + f" (a release newer than {cutoff} is refused by --exclude-newer)",
        )
    return InstallResult(
        spec,
        True,
        version=spec.version or "",
        installed="uv tool",
        notes=[
            f"release age enforced by uv --exclude-newer {cutoff} "
            "(package and dependencies)"
        ],
    )


def _install_github(paths: HubPaths, spec: InstallSpec, run: Runner) -> InstallResult:
    assert spec.url and spec.sha256_url  # validate() checked
    filename = spec.url.rstrip("/").rsplit("/", 1)[-1]
    target = bin_dir(paths) / spec.package
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.mcp_dir) as tmp:
        download = Path(tmp) / "download"
        got = run(["curl", "-fsSL", "-o", str(download), spec.url])
        if got.returncode != 0 or not download.is_file():
            return InstallResult(spec, False, error=_failed(got, "download"))
        sums = run(["curl", "-fsSL", spec.sha256_url])
        if sums.returncode != 0:
            return InstallResult(
                spec, False, error=_failed(sums, "checksum download") + " (missing?)"
            )
        expected = parse_checksum(sums.stdout or "", filename)
        actual = _sha256(download)
        if actual != expected:
            return InstallResult(
                spec,
                False,
                error=f"checksum mismatch for {filename}: expected {expected}, "
                f"got {actual}",
            )
        binary = Path(tmp) / "binary"
        if filename.endswith(_ARCHIVE):
            _extract_member(download, spec.package, binary)
        else:
            download.replace(binary)
        binary.chmod(0o755)
        binary.replace(target)
    return InstallResult(
        spec,
        True,
        version=spec.version or "",
        installed=str(target),
        notes=[
            f"sha256 {expected[:16]}... verified",
            "release age: not checked (no publish time offline)",
        ],
    )


# ---- flag drift ------------------------------------------------------------------
@dataclass
class DriftReport:
    name: str
    missing: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    error: str = ""


def registry_flags(args: list[str]) -> list[str]:
    """``--flag`` tokens (without ``=value``), in order, without repeats."""
    flags = [a.split("=", 1)[0] for a in args if a.startswith("--") and len(a) > 2]
    return list(dict.fromkeys(flags))


def help_argv(command: str, args: list[str]) -> list[str]:
    """The command and its leading arguments up to the first ``--flag``, then
    ``--help`` (``npx -y pkg --read-only`` -> ``npx -y pkg --help``)."""
    lead: list[str] = []
    for arg in args:
        if arg.startswith("--"):
            break
        lead.append(arg)
    return [command, *lead, "--help"]


def flag_drift(paths: HubPaths, name: str, run: Runner = _run_help) -> DriftReport:
    """Registry ``--flags`` that the server's ``--help`` no longer mentions."""
    from workgraph.agents.mcp_clients import _expand, load_registry

    entry = load_registry(paths).servers.get(name)
    if not isinstance(entry, dict) or "command" not in entry:
        return DriftReport(name, error="no stdio server with this name")
    command = str(_expand(entry["command"], paths.home))
    args = [str(_expand(a, paths.home)) for a in entry.get("args") or []]
    flags = [f for f in registry_flags(args) if f != "--help"]
    if not flags:
        return DriftReport(name)
    try:
        done = run(help_argv(command, args))
    except subprocess.TimeoutExpired:
        return DriftReport(name, checked=flags, error="--help timed out (10s)")
    except OSError as exc:
        return DriftReport(name, checked=flags, error=f"cannot run: {exc}")
    text = f"{done.stdout or ''}\n{done.stderr or ''}"
    if not text.strip():
        return DriftReport(name, checked=flags, error="--help printed nothing")
    missing = [f for f in flags if not re.search(re.escape(f) + r"(?![\w-])", text)]
    return DriftReport(name, missing=missing, checked=flags)


# ---- CLI -------------------------------------------------------------------------
def cmd_install(args: argparse.Namespace, paths: HubPaths) -> int:
    spec = InstallSpec(
        kind=args.kind,
        package=args.spec,
        version=args.version,
        url=args.url,
        sha256_url=args.sha256_url,
        allow_scripts=args.allow_scripts,
    )
    min_age = (
        args.min_age_days if args.min_age_days is not None else DEFAULT_MIN_AGE_DAYS
    )
    for line in plan_install(spec, min_age_days=min_age):
        print(f"  {line}")
    if not args.yes and input("Install? [y/N] ").strip().lower() not in ("y", "yes"):
        print("not installed")
        return 1
    result = install(paths, spec, min_age_days=min_age)
    if not result.ok:
        print(f"install {spec.package}: {result.error}")
        return 1
    print(f"installed {spec.package} {result.version} -> {result.installed}")
    for note in result.notes:
        print(f"  {note}")
    return 0


def cmd_drift(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.mcp_clients import load_registry

    servers = load_registry(paths).servers
    names = args.names or sorted(
        n for n, e in servers.items() if isinstance(e, dict) and "command" in e
    )
    bad = 0
    for name in names:
        report = flag_drift(paths, name)
        if report.error:
            print(f"?    {name}: {report.error}")
        elif report.missing:
            bad += 1
            print(f"WARN {name}: not in --help: {', '.join(report.missing)}")
        else:
            print(f"ok   {name} ({len(report.checked)} flag(s) checked)")
    return 1 if bad else 0


# ---- parsers and dispatch for the integrator -----------------------------------
PART2_MCP = ("install", "launcher", "drift", "prove-readonly")


def add_part2_parsers(msub: Any, asub: Any) -> None:
    """Register B3.2/4/5/7 commands under ``agents mcp`` and ``agents``."""
    inst = msub.add_parser(
        "install", help="Install an MCP server package (age, checksum, no scripts)"
    )
    inst.add_argument("spec", help="Package name (github: the binary name)")
    inst.add_argument("--kind", choices=KINDS, default="npm")
    inst.add_argument("--version", default=None)
    inst.add_argument("--url", default=None, help="github: release asset URL")
    inst.add_argument("--sha256-url", default=None, help="github: checksum file URL")
    inst.add_argument(
        "--allow-scripts", action="store_true", help="npm: run install scripts"
    )
    inst.add_argument(
        "--min-age-days",
        type=int,
        default=None,
        help=f"Minimum release age (default {DEFAULT_MIN_AGE_DAYS})",
    )
    inst.add_argument("--yes", action="store_true", help="Install without asking")
    launch = msub.add_parser(
        "launcher", help="Write ~/.mcp/bin/mcp-<name> for a registry server"
    )
    launch.add_argument("name")
    launch.add_argument("--force", action="store_true", help="Replace an existing one")
    drift = msub.add_parser(
        "drift", help="Registry --flags missing from the server's --help"
    )
    drift.add_argument("names", nargs="*", help="Servers (default: all stdio)")
    prove = msub.add_parser(
        "prove-readonly",
        help="Call one write tool harmlessly; pass only when it is refused",
    )
    prove.add_argument("names", nargs="*", help="Servers (default: all stdio)")
    prove.add_argument("--timeout", type=float, default=30.0)

    secret = asub.add_parser("secret", help="Store or check Keychain secrets")
    ssub = secret.add_subparsers(dest="secret_command", required=True)
    sset = ssub.add_parser("set", help="Prompt (hidden) and store keychain:SVC/ACCT")
    sset.add_argument("ref", help="keychain:<service>/<account>")
    schk = ssub.add_parser("check", help="Does each reference exist? (value unread)")
    schk.add_argument("refs", nargs="+", help="keychain:<service>/<account>")


def dispatch_part2(args: argparse.Namespace, paths: HubPaths) -> int | None:
    """Run one of the part-2 commands, or None when ``args`` is not one."""
    if getattr(args, "agents_command", None) == "secret":
        from workgraph.agents import secret_store

        if args.secret_command == "set":
            return secret_store.cmd_secret_set(args, paths)
        return secret_store.cmd_secret_check(args, paths)
    if getattr(args, "agents_command", None) != "mcp":
        return None
    sub = getattr(args, "mcp_command", None)
    if sub == "install":
        return cmd_install(args, paths)
    if sub == "drift":
        return cmd_drift(args, paths)
    if sub == "launcher":
        from workgraph.agents.launcher import cmd_launcher

        return cmd_launcher(args, paths)
    if sub == "prove-readonly":
        from workgraph.agents.mcp_probe import cmd_prove_readonly

        return cmd_prove_readonly(args, paths)
    return None
