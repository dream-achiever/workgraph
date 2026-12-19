# SPDX-License-Identifier: Apache-2.0
"""Replay bench cases through a prompt or skill on a model (ADR-0075)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.bench.cases import Case, cases_hash, score
from workgraph.agents.context import HubPaths

Answer = Callable[[str, Case, list[str]], str]  # (system, case, fields) -> answer text
MAX_TOKENS = 800
NUM_CTX = 8192


def load_prompt(
    paths: HubPaths, prompt: str | None, skill: str | None
) -> tuple[str, Path]:
    """``(text, file)`` of the prompt file or the skill's SKILL.md."""
    if prompt:
        file = Path(prompt).expanduser()
    elif skill:
        if "/" in skill or skill.startswith("."):
            raise ValueError(f"bad skill name {skill!r}")
        file = paths.agents_dir / "skills" / skill / "SKILL.md"
    else:
        raise ValueError("give --prompt FILE or --skill NAME")
    try:
        return file.read_text(encoding="utf-8"), file.resolve()
    except OSError as exc:
        raise ValueError(f"cannot read {file}: {exc}") from exc


def system_prompt(text: str, fields: list[str]) -> str:
    return (
        f"{text.strip()}\n\nAnswer with one JSON object with these fields: "
        f"{', '.join(fields)}. No other text."
    )


def model_answer(paths: HubPaths, model: str, timeout: float = 180) -> Answer:
    """Answers from an installed local model (loopback runtime, ADR-0061)."""
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.localmodels.runtime import is_cloud_tag

    if is_cloud_tag(model):
        raise ValueError(f"{model} is a cloud tag; the bench runs local models only")
    rt = make_runtime(paths)

    def answer(system: str, case: Case, _fields: list[str]) -> str:
        reply = rt.chat(
            model,
            system,
            case.text,
            max_tokens=MAX_TOKENS,
            num_ctx=NUM_CTX,
            timeout=timeout,
        )
        return str(reply.get("text") or "")

    return answer


def command_answer(argv: list[str], timeout: float = 300) -> Answer:
    """Answers from a user command: JSON on stdin, answer text on stdout."""
    if not argv:
        raise ValueError("--command is empty")

    def answer(system: str, case: Case, fields: list[str]) -> str:
        payload = json.dumps({"system": system, "input": case.input, "fields": fields})
        proc = subprocess.run(
            argv,
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"command exited {proc.returncode}")
        return proc.stdout

    return answer


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def source_state(path: Path) -> tuple[str, bool]:
    """``(commit, clean)`` of the work tree holding ``path`` (``("", True)``
    outside git: the recorded hash pins a file no commit can)."""
    folder = path if path.is_dir() else path.parent
    top = _git(folder, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return "", True
    commit = _git(folder, "rev-parse", "HEAD").stdout.strip()
    dirty = _git(
        folder, "status", "--porcelain", "--untracked-files=all", "--", str(path)
    )
    return commit, not dirty.stdout.strip()


def run_suite(
    paths: HubPaths,
    *,
    suite: str,
    cases: list[Case],
    cases_dir: Path,
    prompt_text: str,
    prompt_file: Path,
    model: str,
    runner: str,
    answer: Answer,
    requires: list[str] | None = None,
    check_requirement: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Replay every case and return the ledger record (not yet appended)."""
    requires = requires or []
    if check_requirement is None:
        check_requirement = _default_check()
    pre_failures = {req: check_requirement(req) for req in requires}
    scores: dict[str, float] = {}
    missed: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    for case in cases:
        fields = list(case.expected)
        try:
            text = answer(system_prompt(prompt_text, fields), case, fields)
        except Exception as exc:  # one failed case is recorded, the run goes on
            report.exception("bench", "run_suite", exc, handled=report.Handled.ISOLATE)
            errors[case.id] = type(exc).__name__
            scores[case.id] = 0.0
            continue
        scores[case.id], miss = score(case, text)
        if miss:
            missed[case.id] = miss
    commit, cases_clean = source_state(cases_dir)
    _, prompt_clean = source_state(prompt_file)
    preconditions = {
        "all_answered": not errors,
        "sources_clean": cases_clean and prompt_clean,
    }
    preconditions.update({f"requires {r}": not why for r, why in pre_failures.items()})
    total = round(sum(scores.values()) / len(scores), 4) if scores else 0.0
    return {
        "id": dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3),
        "suite": suite,
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "commit": commit,
        "model": model,
        "runner": runner,
        "prompt": str(prompt_file),
        "prompt_hash": hashlib.sha256(prompt_text.encode()).hexdigest()[:16],
        "cases_hash": cases_hash(cases),
        "scores": scores,
        "missed": missed,
        "errors": errors,
        "total": total,
        "preconditions": preconditions,
        "valid": all(preconditions.values()),
    }


def _default_check() -> Callable[[str], str]:
    from workgraph.agents.schedule.conditions import Probes, check

    probes = Probes()
    return lambda req: check(req, probes)


def runner_label(model: str | None, command: str | None) -> tuple[str, str, list[str]]:
    """``(model label, runner, command argv)``."""
    if command:
        argv = shlex.split(command)
        return model or Path(argv[0]).name, "command", argv
    if model:
        return model, "local-model", []
    raise ValueError("give --model NAME or --command ARGV")
