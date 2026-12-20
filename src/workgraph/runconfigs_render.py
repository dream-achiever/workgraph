# SPDX-License-Identifier: Apache-2.0
"""Render run configurations for each IDE and a shell script: IntelliJ, Eclipse,
VS Code launch entries and the launch command line.

Split out of :mod:`workgraph.runconfigs` (ADR-0105), which imports these names
back, so its old names keep working."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from workgraph.runconfigs_manifest import (
    Service,
)
from workgraph.secrets import is_reference

MARK = "workgraph: managed"


def java_major(version: str) -> int:
    parts = version.split(".")
    return int(parts[1]) if parts[0] == "1" and len(parts) > 1 else int(parts[0])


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
