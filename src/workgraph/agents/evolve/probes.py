# SPDX-License-Identifier: Apache-2.0
"""Health probes: real commands with exit codes, never a model's opinion.

Each configured repo gets the probes its own files declare: pytest (a
``tests`` folder or pytest config), ruff (``[tool.ruff``), mypy
(``[tool.mypy``) - in the exact form the repo runs them when
``scripts/check.sh``, a ``Makefile``, ``.github/workflows/*.yml`` or
``.gitlab-ci.yml`` has a ``uv run`` line for the tool - ``npm test`` /
``npm run lint`` (``package.json`` scripts)
and ``workgraph agents plan check`` (``docs/**/tracker.yaml``). The hub gets
``workgraph agents doctor``. Results are compared with the last run, so a
probe that passed before and fails now is a regression.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.hub.pyrun import python_prefix

TAIL_LINES = 25
_CI_RE = re.compile(
    r"(?:^|run:|-)[ \t]*(uv run (ruff check|mypy|pytest)\b[^#\n]*)", re.MULTILINE
)
_SHELL_META = re.compile(r"[;&|$`<>]")
# Local, free check runners (ADR-0090), read before any hosted-CI file.
LOCAL_CHECK_FILES = ("scripts/check.sh", "Makefile")


@dataclass(frozen=True)
class Probe:
    name: str
    argv: list[str]
    cwd: str = ""
    timeout_s: int = 1800


@dataclass
class ProbeResult:
    name: str
    status: str  # pass | fail | timeout | error
    exit: int
    seconds: float
    tail: str
    cwd: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def workgraph_argv() -> list[str]:
    exe = shutil.which("workgraph")
    return [exe] if exe else [sys.executable, "-m", "workgraph"]


_python_prefix = python_prefix  # old name, kept for callers


def ci_commands(repo: Path) -> dict[str, list[str]]:
    """First ``uv run ruff check|mypy|pytest`` line per tool the repo runs.

    A local check script or Makefile wins over hosted CI files, because it is
    what the developer runs on their own machine.
    """
    files = [repo / name for name in LOCAL_CHECK_FILES if (repo / name).is_file()]
    files += sorted((repo / ".github" / "workflows").glob("*.y*ml"))
    files += [f for f in (repo / ".gitlab-ci.yml",) if f.is_file()]
    found: dict[str, list[str]] = {}
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _CI_RE.finditer(text):
            line, tool = match.group(1).strip(), match.group(2).split()[0]
            if tool not in found and not _SHELL_META.search(line):
                found[tool] = shlex.split(line)[2:]  # drop "uv run"
    return found


_COV_VALUE_FLAGS = ("--cov", "--cov-report", "--cov-config", "--cov-fail-under")


def without_coverage(argv: list[str]) -> list[str]:
    """``argv`` minus pytest-cov flags: a probe needs pass/fail, not a report.

    Coverage slows a big suite by about a third, enough to push it past the
    probe's time limit (a timeout then reads as a regression); a coverage
    floor is the repo's own check script's job. ``--cov=X`` and ``--cov X``
    (pytest-cov reads the next word as the source, as it does for
    ``--cov-report X``) are both dropped; a bare ``--cov`` before a flag too.
    """
    out: list[str] = []
    skip_value = False
    for arg in argv:
        if skip_value:
            skip_value = False
            if not arg.startswith("-"):
                continue
        name = arg.split("=", 1)[0]
        if name in _COV_VALUE_FLAGS or name == "--no-cov-on-fail":
            skip_value = "=" not in arg and name in _COV_VALUE_FLAGS
            continue
        out.append(arg)
    return out


def discover(repo: Path, timeout_s: int = 1800) -> list[Probe]:
    """The checks a repo declares for itself (none when it declares none)."""
    out: list[Probe] = []
    label = repo.name
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        prefix = _python_prefix(repo)
        ci = ci_commands(repo)
        target = "src" if (repo / "src").is_dir() else "."
        if prefix is not None:
            if (repo / "tests").is_dir() or "[tool.pytest" in text:
                argv = ci.get("pytest") or ["pytest", "-q", "-p", "no:cacheprovider"]
                argv = without_coverage(argv)
                out.append(
                    Probe(f"{label}:pytest", [*prefix, *argv], str(repo), timeout_s)
                )
            if "[tool.ruff" in text:
                argv = ci.get("ruff") or ["ruff", "check", "."]
                out.append(Probe(f"{label}:ruff", [*prefix, *argv], str(repo)))
            if "[tool.mypy" in text:
                argv = ci.get("mypy") or ["mypy", target]
                out.append(Probe(f"{label}:mypy", [*prefix, *argv], str(repo), 900))
    package = repo / "package.json"
    if package.is_file() and shutil.which("npm"):
        try:
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
        except (OSError, ValueError):
            scripts = {}
        test = str(scripts.get("test") or "")
        if test and "no test specified" not in test:
            out.append(
                Probe(
                    f"{label}:npm-test",
                    ["npm", "test", "--silent"],
                    str(repo),
                    timeout_s,
                )
            )
        if scripts.get("lint"):
            out.append(Probe(f"{label}:npm-lint", ["npm", "run", "lint"], str(repo)))
    docs = repo / "docs"
    if docs.is_dir() and any(docs.rglob("tracker.yaml")):
        out.append(
            Probe(
                f"{label}:plan-check",
                [*workgraph_argv(), "agents", "plan", "check", str(docs)],
                str(repo),
                600,
            )
        )
    return out


def builtin(agents_dir: Path | None = None) -> list[Probe]:
    out = [Probe("hub:doctor", [*workgraph_argv(), "agents", "doctor"], "", 600)]
    hub = agents_dir or Path.home() / ".agents"
    if (hub / "career" / "presence.json").is_file():
        # keeps the daily profile job alive; local files only, no GitHub call
        watch = [*workgraph_argv(), "agents", "career", "presence", "watch"]
        out.append(Probe("career:presence-watch", watch, "", 120))
    return out


def custom(raw: list[dict[str, str]], timeout_s: int) -> list[Probe]:
    return [
        Probe(
            str(p["name"]),
            shlex.split(str(p["run"])),
            str(Path(p["cwd"]).expanduser()) if p.get("cwd") else "",
            int(p.get("timeout_s", timeout_s)),
        )
        for p in raw
    ]


def _redact(text: str) -> str:
    try:
        from workgraph.agents.mcp_probe import redact

        return redact(text)
    except ImportError:  # pragma: no cover - redact ships with workgraph
        return text


def run(probe: Probe) -> ProbeResult:
    start = time.monotonic()
    try:
        done = subprocess.run(
            probe.argv,
            cwd=probe.cwd or None,
            capture_output=True,
            text=True,
            timeout=probe.timeout_s,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return ProbeResult(
            probe.name, "timeout", -1, round(time.monotonic() - start, 1),
            f"timed out after {probe.timeout_s}s", probe.cwd,
        )  # fmt: skip
    except OSError as exc:
        return ProbeResult(probe.name, "error", -1, 0.0, str(exc), probe.cwd)
    text = (done.stdout or "") + (done.stderr or "")
    return ProbeResult(
        probe.name,
        "pass" if done.returncode == 0 else "fail",
        done.returncode,
        round(time.monotonic() - start, 1),
        summary_tail(text),
        probe.cwd,
    )


# lines that say why a run failed; they are kept even when far from the end
_KEY_LINE = re.compile(
    r"^(FAILED|ERROR)\b|Required test coverage|^=+ .*(passed|failed|error).* =+$"
    r"|^Found \d+ errors?|^error[:\[]|\berror: |^npm ERR!",
    re.IGNORECASE,
)
MAX_KEY_LINES = 15


_REASON = re.compile(
    r"^(FAILED|ERROR)\b|Required test coverage|^Found \d+ errors?|^error[:\[]"
    r"|\berror: |^npm ERR!|\d+ (failed|errors?)\b",
    re.IGNORECASE,
)


def reason_line(tail: str) -> str:
    """The line that best says why a probe failed (the last line otherwise)."""
    lines = tail.splitlines()
    hits = [ln for ln in lines if _REASON.search(ln)]
    return (hits or lines or [""])[-1]


def summary_tail(text: str) -> str:
    """Why-it-failed lines first, then the last lines, each line redacted.

    The last line is the summary (``2 failed, 10 passed``, ``Found 3 errors``);
    ``key[-1]`` is what the daily facts quote.
    """
    lines = [ln.rstrip() for ln in text.strip().splitlines() if ln.strip()]
    key = [ln for ln in lines if _KEY_LINE.search(ln)][-MAX_KEY_LINES:]
    rest = [ln for ln in lines[-TAIL_LINES:] if ln not in key]
    return "\n".join(_redact(ln) for ln in [*rest, *key])


MEASURED = ("pass", "fail")  # timeout and error give no answer about the code


def compare(
    today: list[ProbeResult],
    before: dict[str, str],
    measured: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """(regressions, recoveries): names that went pass->bad or bad->pass.

    ``measured``: each probe's last real answer (pass or fail). A timeout in
    between is no answer, so pass, timeout, fail is a regression too."""
    real = measured or {}
    reg = [
        r.name
        for r in today
        if (r.status != "pass" and before.get(r.name) == "pass")
        or (r.status == "fail" and real.get(r.name) == "pass")
    ]
    rec = [
        r.name
        for r in today
        if r.status == "pass" and before.get(r.name) not in (None, "pass")
    ]
    return reg, rec
