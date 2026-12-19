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
import shlex
import subprocess
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.secrets import (
    is_reference,
    load_providers,
    looks_secret,
    secret_value,
)
from workgraph.state import write_text_atomic

MANIFEST = Path(".workgraph") / "runconfigs.toml"
KINDS = ("spring-boot", "java", "node", "python", "command")
MARK = "workgraph: managed"
RECORD = Path(".workgraph") / "run" / ".generated.json"
EXCLUDE_BEGIN = "# >>> workgraph runconfigs (managed) >>>"
EXCLUDE_END = "# <<< workgraph runconfigs (managed) <<<"
LAUNCH = Path(".vscode") / "launch.json"
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}")
_ENV_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

JdkFinder = Callable[[str], "str | None"]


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


def find_manifest(start: Path) -> Path | None:
    """The nearest ``.workgraph/runconfigs.toml`` at or above ``start``."""
    start = start.expanduser().resolve()
    for folder in (start, *start.parents):
        if (folder / MANIFEST).is_file():
            return folder / MANIFEST
    return None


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


def java_major(version: str) -> int:
    parts = version.split(".")
    return int(parts[1]) if parts[0] == "1" and len(parts) > 1 else int(parts[0])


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


# ---- rendering ---------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Resolved:
    service: Service
    env: str
    java: str  # "" when not a JVM service or unknown
    jdk: str  # "" when not found
    profiles: str
    env_vars: dict[str, str]  # plain values and references
    notes: tuple[str, ...]

    @property
    def title(self) -> str:
        return f"{self.service.name} [{self.env}]"

    @property
    def run_file(self) -> str:
        return f".run/{self.title}.xml"

    @property
    def eclipse_file(self) -> str:
        return f".workgraph/eclipse/{self.title}.launch"

    @property
    def script(self) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]", "_", self.service.name)
        return f".workgraph/run/{slug}-{self.env}.sh"

    @property
    def is_jvm(self) -> bool:
        return self.service.kind in ("spring-boot", "java")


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


def _split_env(env_vars: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """(plain values, references)."""
    plain = {k: v for k, v in env_vars.items() if not is_reference(v)}
    refs = {k: v for k, v in env_vars.items() if is_reference(v)}
    return plain, refs


def _env_ref_name(value: str) -> str | None:
    """``$X`` / ``${X}`` / ``{env:X}`` -> ``X``; secret references -> None."""
    m = re.fullmatch(r"\s*\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?\s*", value) or re.fullmatch(
        r"\s*\{env:([A-Za-z_][A-Za-z0-9_]*)\}\s*", value
    )
    return m.group(1) if m else None


def _intellij_type(r: Resolved) -> str:
    if r.service.intellij:
        return r.service.intellij
    if r.service.kind == "spring-boot":
        return "spring-boot"
    if r.service.kind == "java":
        return "application"
    return "shell"


def _opt(name: str, value: str) -> str:
    return f"    <option name={quoteattr(name)} value={quoteattr(value)} />\n"


def render_intellij(r: Resolved) -> str:
    s = r.service
    plain, _refs = _split_env(r.env_vars)
    envs = "".join(
        f"      <env name={quoteattr(k)} value={quoteattr(v)} />\n"
        for k, v in sorted(plain.items())
    )
    envs_block = f"    <envs>\n{envs}    </envs>\n" if envs else "    <envs />\n"
    jre = (
        _opt("ALTERNATIVE_JRE_PATH", r.jdk)
        + _opt("ALTERNATIVE_JRE_PATH_ENABLED", "true")
        if r.jdk
        else ""
    )
    module = f"    <module name={quoteattr(s.module)} />\n" if s.module else ""
    vm = _opt("VM_PARAMETERS", " ".join(s.vm_args)) if s.vm_args else ""
    args = _opt("PROGRAM_PARAMETERS", shlex.join(s.args)) if s.args else ""
    folder = quoteattr(f"workgraph {r.env}")
    name = quoteattr(r.title)
    head = (
        f"<!-- {MARK}: edit .workgraph/runconfigs.toml, "
        "then `workgraph runconfigs apply` -->\n"
    )
    kind = _intellij_type(r)
    if kind == "spring-boot":
        body = (
            f'  <configuration default="false" name={name} '
            'type="SpringBootApplicationConfigurationType" '
            f'factoryName="Spring Boot" folderName={folder}>\n'
            + (_opt("ACTIVE_PROFILES", r.profiles) if r.profiles else "")
            + jre
            + envs_block
            + module
            + _opt("SPRING_BOOT_MAIN_CLASS", s.main_class)
            + vm
            + args
        )
    elif kind == "application":
        body = (
            f'  <configuration default="false" name={name} type="Application" '
            f'factoryName="Application" folderName={folder}>\n'
            + jre
            + envs_block
            + _opt("MAIN_CLASS_NAME", s.main_class)
            + module
            + vm
            + args
        )
    else:  # shell: run the generated CLI script (it resolves secret references)
        body = (
            f'  <configuration default="false" name={name} '
            f'type="ShConfigurationType" folderName={folder}>\n'
            + _opt("INDEPENDENT_SCRIPT_PATH", "true")
            + _opt("SCRIPT_PATH", "$PROJECT_DIR$/" + r.script)
            + _opt("SCRIPT_OPTIONS", "")
            + _opt("INDEPENDENT_SCRIPT_WORKING_DIRECTORY", "true")
            + _opt("SCRIPT_WORKING_DIRECTORY", "$PROJECT_DIR$")
            + _opt("INDEPENDENT_INTERPRETER_PATH", "true")
            + _opt("INTERPRETER_PATH", "/bin/sh")
            + _opt("EXECUTE_IN_TERMINAL", "true")
            + _opt("EXECUTE_SCRIPT_FILE", "true")
            + "    <envs />\n"
        )
    return (
        head
        + '<component name="ProjectRunConfigurationManager">\n'
        + body
        + '    <method v="2" />\n  </configuration>\n</component>\n'
    )


def _eattr(kind: str, key: str, value: str) -> str:
    return f"<{kind}Attribute key={quoteattr(key)} value={quoteattr(value)}/>\n"


def render_eclipse(r: Resolved) -> str:
    """An Eclipse ``.launch`` file. Like the IntelliJ file it holds plain
    values only; a service with secret references runs through the script."""
    s = r.service
    plain, refs = _split_env(r.env_vars)
    head = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        f"<!-- {MARK}: edit .workgraph/runconfigs.toml, "
        "then `workgraph runconfigs apply` -->\n"
    )
    project = s.module or s.repo.name
    env_block = ""
    if plain:
        env_block = (
            '<mapAttribute key="org.eclipse.debug.core.environmentVariables">\n'
            + "".join(
                f"<mapEntry key={quoteattr(k)} value={quoteattr(v)}/>\n"
                for k, v in sorted(plain.items())
            )
            + "</mapAttribute>\n"
        )
    favs = (
        '<listAttribute key="org.eclipse.debug.ui.favoriteGroups">\n'
        '<listEntry value="org.eclipse.debug.ui.launchGroup.run"/>\n'
        '<listEntry value="org.eclipse.debug.ui.launchGroup.debug"/>\n'
        "</listAttribute>\n"
    )
    if r.is_jvm and not refs:
        ltype = (
            "org.springframework.ide.eclipse.boot.launch"
            if s.kind == "spring-boot"
            else "org.eclipse.jdt.launching.localJavaApplication"
        )
        body = (
            _eattr("string", "org.eclipse.jdt.launching.MAIN_TYPE", s.main_class)
            + _eattr("string", "org.eclipse.jdt.launching.PROJECT_ATTR", project)
            + (
                _eattr(
                    "string",
                    "org.eclipse.jdt.launching.VM_ARGUMENTS",
                    " ".join(s.vm_args),
                )
                if s.vm_args
                else ""
            )
            + (
                _eattr(
                    "string",
                    "org.eclipse.jdt.launching.PROGRAM_ARGUMENTS",
                    shlex.join(s.args),
                )
                if s.args
                else ""
            )
            + (
                _eattr(
                    "string",
                    "org.eclipse.jdt.launching.JRE_CONTAINER",
                    "org.eclipse.jdt.launching.JRE_CONTAINER/"
                    "org.eclipse.jdt.internal.debug.ui.launcher.StandardVMType/"
                    f"JavaSE-{java_major(r.java)}",
                )
                if r.java
                else ""
            )
            + (
                _eattr("string", "spring.boot.launch.profile", r.profiles)
                if s.kind == "spring-boot" and r.profiles
                else ""
            )
            + env_block
        )
    else:  # program launch: the CLI script resolves references at launch
        ltype = "org.eclipse.ui.externaltools.ProgramLaunchConfigurationType"
        body = (
            _eattr("string", "org.eclipse.ui.externaltools.ATTR_LOCATION", "/bin/sh")
            + _eattr(
                "string",
                "org.eclipse.ui.externaltools.ATTR_TOOL_ARGUMENTS",
                str(s.repo / r.script),
            )
            + _eattr(
                "string",
                "org.eclipse.ui.externaltools.ATTR_WORKING_DIRECTORY",
                str(s.repo),
            )
        )
    return (
        head
        + f"<launchConfiguration type={quoteattr(ltype)}>\n"
        + body
        + favs
        + "</launchConfiguration>\n"
    )


def render_vscode(r: Resolved) -> dict[str, Any] | None:
    """A launch.json entry, or None (``command`` services: use the script)."""
    s = r.service
    plain, refs = _split_env(r.env_vars)
    env = dict(plain)
    for key, value in refs.items():
        name = _env_ref_name(value)
        if name:
            env[key] = "${env:" + name + "}"
    entry: dict[str, Any] = {"name": r.title, "workgraph": True}
    if r.is_jvm:
        entry.update(type="java", request="launch", mainClass=s.main_class)
        if s.module:
            entry["projectName"] = s.module
        if r.jdk:
            entry["javaExec"] = str(Path(r.jdk) / "bin" / "java")
        if s.vm_args:
            entry["vmArgs"] = " ".join(s.vm_args)
        if s.args:
            entry["args"] = list(s.args)
        entry["console"] = "integratedTerminal"
    elif s.kind == "python" and s.module:
        entry.update(type="debugpy", request="launch", module=s.module)
        if s.args:
            entry["args"] = list(s.args)
        entry["console"] = "integratedTerminal"
    elif s.kind in ("node", "python"):
        entry.update(
            type="node-terminal", request="launch", command=shlex.join(s.command)
        )
    else:
        return None
    entry["cwd"] = "${workspaceFolder}"
    entry["env"] = dict(sorted(env.items()))
    entry["presentation"] = {"group": f"workgraph {r.env}"}
    return entry


def _ref_shell(value: str, providers: dict[str, list[str]]) -> str:
    """Shell expression that yields a reference's value at launch time."""
    name = _env_ref_name(value)
    if name:
        return '"${' + name + '}"'
    value = value.strip()
    if value.startswith("keychain:"):
        service, _, account = value[len("keychain:") :].partition("/")
        argv = ["security", "find-generic-password", "-s", service]
        if account:
            argv += ["-a", account]
        argv.append("-w")
    elif value.startswith("cmd:"):
        provider, _, ref = value[len("cmd:") :].partition("/")
        if provider not in providers:
            raise ValueError(
                f"unknown secret provider {provider!r} (declare it in "
                "~/.agents/secret-providers.toml)"
            )
        argv = [part.replace("{ref}", ref) for part in providers[provider]]
    else:
        raise ValueError(f"unsupported reference {value!r}")
    return f'"$({shlex.join(argv)})"'


def _launch_argv(r: Resolved) -> list[str]:
    s = r.service
    if s.command:
        return [*s.command, *s.args]
    if s.kind == "python":
        return ["python3", "-m", s.module, *s.args]
    repo = s.repo
    if (repo / "mvnw").exists() or (repo / "pom.xml").exists():
        mvn = "./mvnw" if (repo / "mvnw").exists() else "mvn"
        if s.kind == "spring-boot":
            argv = [mvn, "spring-boot:run"]
            if s.module:
                argv += ["-pl", s.module]
            if s.vm_args:
                argv.append("-Dspring-boot.run.jvmArguments=" + " ".join(s.vm_args))
            if s.args:
                argv.append("-Dspring-boot.run.arguments=" + " ".join(s.args))
            return argv
        return [mvn, "-q", "exec:java", f"-Dexec.mainClass={s.main_class}"]
    gradle = "./gradlew" if (repo / "gradlew").exists() else "gradle"
    task = "bootRun" if s.kind == "spring-boot" else "run"
    return [gradle, (f":{s.module}:{task}" if s.module else task)]


def render_script(r: Resolved, providers: dict[str, list[str]]) -> str:
    plain, refs = _split_env(r.env_vars)
    lines = [
        "#!/bin/sh",
        f"# {MARK}: edit .workgraph/runconfigs.toml, then `workgraph runconfigs apply`",
        f"# {r.title}: secrets are read at launch, never stored here.",
        "set -eu",
        f"cd {shlex.quote(str(r.service.repo))}",
    ]
    if r.jdk:
        lines.append(f"export JAVA_HOME={shlex.quote(r.jdk)}")
        lines.append('export PATH="$JAVA_HOME/bin:$PATH"')
    for key, value in sorted(plain.items()):
        lines.append(f"export {key}={shlex.quote(value)}")
    for key, value in sorted(refs.items()):
        lines.append(f"{key}={_ref_shell(value, providers)}")
        lines.append(f"export {key}")
    lines.append("exec " + shlex.join(_launch_argv(r)) + ' "$@"')
    return "\n".join(lines) + "\n"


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
            tmp = target.with_name(f".{target.name}.tmp")
            tmp.write_text(text, encoding="utf-8")
            if rel.endswith(".sh"):
                tmp.chmod(0o755)
            tmp.replace(target)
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
                excl.write_text(new, encoding="utf-8")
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
