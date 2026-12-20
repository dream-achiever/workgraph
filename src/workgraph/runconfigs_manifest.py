# SPDX-License-Identifier: Apache-2.0
"""The run-configurations manifest: its services, their env tables and Java
version, parsed and checked from the repo's manifest file.

Split out of :mod:`workgraph.runconfigs` (ADR-0105), which imports these names
back, so its old names keep working."""

from __future__ import annotations

import re
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.secrets import (
    is_reference,
    looks_secret,
    secret_value,
)

MANIFEST = Path(".workgraph") / "runconfigs.toml"


KINDS = ("spring-boot", "java", "node", "python", "command")


_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}")


_ENV_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# ---- manifest -------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Service:
    name: str
    repo: Path
    kind: str
    main_class: str = ""
    module: str = ""
    command: tuple[str, ...] = ()
    java_version: str = ""
    cloud_profile: str = ""
    port: int | None = None
    vm_args: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    profiles: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    env_by_environment: dict[str, dict[str, str]] = field(default_factory=dict)
    intellij: str = ""  # spring-boot | application | shell (default by kind)


@dataclass(frozen=True, slots=True)
class Manifest:
    path: Path
    workspace: Path
    services: tuple[Service, ...]
    environments: tuple[str, ...]
    eclipse: bool = False  # also write Eclipse .launch files (plan v3 V2-2)


def _str_list(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(shlex.split(value))
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{where}: must be a list of strings")
    return tuple(value)


def check_env_value(key: str, value: str, where: str) -> str:
    """Refuse a literal secret; references and plain values pass."""
    if not _VAR_NAME_RE.fullmatch(key):
        raise ValueError(f"{where}: {key!r} is not an environment variable name")
    if not isinstance(value, str):
        raise ValueError(f"{where}.{key}: must be a string")
    if is_reference(value):
        if value.strip().startswith("<"):
            raise ValueError(f"{where}.{key}: placeholder {value!r} is not filled in")
        return value
    if looks_secret(value) or secret_value(key, value):
        raise ValueError(
            f"{where}.{key}: looks like a literal secret; use a reference "
            "(keychain:<service>/<account>, cmd:<provider>/<ref> or $VAR)"
        )
    return value


def _env_table(raw: Any, where: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be a table")
    return {str(k): check_env_value(str(k), v, where) for k, v in raw.items()}


def parse_manifest(data: dict[str, Any], path: Path) -> Manifest:
    path = path.resolve()
    workspace = path.parent.parent if path.parent.name == ".workgraph" else path.parent
    raw_services = data.get("service")
    if not isinstance(raw_services, list) or not raw_services:
        raise ValueError(f"{path}: needs at least one [[service]]")
    services: list[Service] = []
    seen: set[str] = set()
    for i, raw in enumerate(raw_services, 1):
        where = f"{path.name}: service {i}"
        if not isinstance(raw, dict):
            raise ValueError(f"{where}: must be a table")
        name = str(raw.get("name") or "")
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"{where}: name must be letters, digits, space, _.-")
        if name in seen:
            raise ValueError(f"{where}: duplicate name {name!r}")
        seen.add(name)
        where = f"service {name}"
        kind = str(raw.get("kind") or "")
        if kind not in KINDS:
            raise ValueError(f"{where}: kind must be one of {', '.join(KINDS)}")
        repo_raw = str(raw.get("repo") or "")
        if not repo_raw:
            raise ValueError(f"{where}: needs repo")
        repo = Path(repo_raw).expanduser()
        repo = (repo if repo.is_absolute() else workspace / repo).resolve()
        profiles_raw = raw.get("profiles") or {}
        if not isinstance(profiles_raw, dict):
            raise ValueError(f"{where}: profiles must be a table env = profiles")
        profiles: dict[str, str] = {}
        for env, value in profiles_raw.items():
            if not _ENV_RE.fullmatch(str(env)):
                raise ValueError(f"{where}: bad environment name {env!r}")
            profiles[str(env)] = (
                ",".join(value) if isinstance(value, list) else str(value)
            )
        by_env_raw = raw.get("env_by_environment") or {}
        if not isinstance(by_env_raw, dict):
            raise ValueError(f"{where}: env_by_environment must be a table")
        by_env = {
            str(e): _env_table(t, f"{where}.env_by_environment.{e}")
            for e, t in by_env_raw.items()
        }
        for e in by_env:
            if not _ENV_RE.fullmatch(e):
                raise ValueError(f"{where}: bad environment name {e!r}")
        command = _str_list(raw.get("command"), f"{where}.command")
        main_class = str(raw.get("main_class") or "")
        module = str(raw.get("module") or "")
        if kind in ("spring-boot", "java") and not main_class:
            raise ValueError(f"{where}: kind {kind} needs main_class")
        if kind in ("node", "command") and not command:
            raise ValueError(f"{where}: kind {kind} needs command")
        if kind == "python" and not (module or command):
            raise ValueError(f"{where}: kind python needs module or command")
        port = raw.get("port")
        if port is not None and not isinstance(port, int):
            raise ValueError(f"{where}: port must be an integer")
        cloud = str(raw.get("cloud_profile") or "")
        if cloud and looks_secret(cloud):
            raise ValueError(f"{where}: cloud_profile must be a profile name")
        intellij = str(raw.get("intellij") or "")
        if intellij and intellij not in ("spring-boot", "application", "shell"):
            raise ValueError(f"{where}: intellij must be spring-boot|application|shell")
        for arg in (
            *_str_list(raw.get("vm_args"), where),
            *_str_list(raw.get("args"), where),
            *command,
        ):
            if looks_secret(arg):
                raise ValueError(f"{where}: an argument looks like a literal secret")
        services.append(
            Service(
                name=name,
                repo=repo,
                kind=kind,
                main_class=main_class,
                module=module,
                command=command,
                java_version=str(raw.get("java_version") or ""),
                cloud_profile=cloud,
                port=port,
                vm_args=_str_list(raw.get("vm_args"), f"{where}.vm_args"),
                args=_str_list(raw.get("args"), f"{where}.args"),
                profiles=profiles,
                env=_env_table(raw.get("env"), f"{where}.env"),
                env_by_environment=by_env,
                intellij=intellij,
            )
        )
    envs_raw = data.get("environments")
    if envs_raw is not None:
        envs = _str_list(envs_raw, "environments")
        for e in envs:
            if not _ENV_RE.fullmatch(e):
                raise ValueError(f"environments: bad name {e!r}")
    else:
        found: list[str] = []
        for s in services:
            for e in (*s.profiles, *s.env_by_environment):
                if e not in found:
                    found.append(e)
        envs = tuple(found) or ("local",)
    eclipse = data.get("eclipse", False)
    if not isinstance(eclipse, bool):
        raise ValueError("eclipse must be true or false")
    return Manifest(path, workspace, tuple(services), envs, eclipse)


def load_manifest(path: Path) -> Manifest:
    path = path.expanduser()
    if path.is_dir():
        path = path / MANIFEST
    if not path.is_file():
        raise ValueError(f"no run-configuration manifest at {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return parse_manifest(data, path)


# ---- Java version and JDK ---------------------------------------------------------
def _strip_xml(xml: str) -> str:
    xml = re.sub(r"<!--.*?-->", "", xml, flags=re.S)
    return re.sub(r"<parent>.*?</parent>", "", xml, flags=re.S)


_GRADLE_RES = (
    re.compile(r"JavaLanguageVersion\.of\(\s*['\"]?(\d+)['\"]?\s*\)"),
    re.compile(r"(?:source|target)Compatibility\s*=\s*JavaVersion\.VERSION_(\d+(?:_\d+)?)"),
    re.compile(r"(?:source|target)Compatibility\s*=\s*['\"]?(\d+(?:\.\d+)?)['\"]?"),
    re.compile(r"jvmToolchain\(\s*(\d+)\s*\)"),
)  # fmt: skip


def java_version(repo: Path) -> str | None:
    """Java version from ``pom.xml`` (root, then modules) or ``build.gradle``."""
    for pom in [repo / "pom.xml", *sorted(repo.glob("*/pom.xml"))]:
        if not pom.is_file():
            continue
        xml = _strip_xml(pom.read_text(encoding="utf-8", errors="ignore"))
        for tag in (
            "java.version",
            "maven.compiler.release",
            "maven.compiler.source",
            "release",
            "source",
        ):
            m = re.search(rf"<{re.escape(tag)}>\s*([0-9.]+)\s*</{re.escape(tag)}>", xml)
            if m:
                return m.group(1)
    for name in ("build.gradle.kts", "build.gradle"):
        for gradle in [repo / name, *sorted(repo.glob(f"*/{name}"))]:
            if not gradle.is_file():
                continue
            text = gradle.read_text(encoding="utf-8", errors="ignore")
            for rx in _GRADLE_RES:
                m = rx.search(text)
                if m:
                    return m.group(1).replace("_", ".")
    return None
