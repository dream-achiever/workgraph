# SPDX-License-Identifier: Apache-2.0
"""Config references in GitHub workflow files: reusable workflows, actions and
checked-out repositories named in 'uses:' and 'repository:'.

Split out of :mod:`workgraph.graph.config_refs` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import re
from pathlib import Path

from workgraph.graph.models import ConfigHit

# Investigation 043: reusable-workflow call, e.g.
# `uses: owner/repo/.github/workflows/build.yml@main` — job-level only,
# GitHub's own syntax requirement (a job cannot have both `uses:` and
# `steps:`). Tried first; falls through to the action-ref shape below.
_GHA_REUSABLE_WORKFLOW_RE = re.compile(
    r"^([\w.-]+)/([\w.-]+)/\.github/workflows/[^/@\s]+\.ya?ml@\S+$"
)


# Composite/marketplace action reference, e.g. `uses: owner/repo@v1` or
# `uses: owner/repo/subpath@v1` — step-level. Local (`./action`) and
# container (`docker://...`) forms never match (no leading `owner/`).
_GHA_ACTION_REF_RE = re.compile(r"^([\w.-]+)/([\w.-]+)(?:/[^@\s]+)?@\S+$")


_GHA_CHECKOUT_ACTION_PREFIX = "actions/checkout"


def _workflow_ref_hit(
    value: str,
    *,
    repo_name: str,
    others: set[str],
    file_path: str,
    line_no: int,
    key: str,
    raw_line: str,
    allow_reusable: bool,
) -> list[ConfigHit]:
    """Match a ``uses:`` value against Pattern A (job-level, reusable
    workflow) then Pattern B (step-level, composite/marketplace action),
    and produce a hit only when the extracted ``repo`` segment names an
    actual group member (``others``) — never a bare ``owner/repo`` string
    on its own, matching this module's existing member-name-token
    convention (``_compose_hit``, generic scan).
    """
    cleaned = value.strip().strip("\"'")
    match = _GHA_REUSABLE_WORKFLOW_RE.match(cleaned) if allow_reusable else None
    if match is None:
        match = _GHA_ACTION_REF_RE.match(cleaned)
    if match is None:
        return []
    repo = match.group(2)
    if repo not in others:
        return []
    return [
        ConfigHit(
            src_repo_name=repo_name,
            dst_repo_name=repo,
            file_path=file_path,
            line=line_no,
            key=key,
            raw_line=raw_line,
        )
    ]


def _workflow_repository_hit(
    value: str,
    *,
    repo_name: str,
    others: set[str],
    file_path: str,
    line_no: int,
    key: str,
    raw_line: str,
) -> list[ConfigHit]:
    """Match a checkout step's ``repository:`` value (``owner/repo``, no
    ``@ref``/subpath) against ``others``. Caller has already confirmed the
    same step's ``uses:`` is ``actions/checkout``.
    """
    cleaned = value.strip().strip("\"'")
    parts = cleaned.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return []
    repo = parts[1]
    if repo not in others:
        return []
    return [
        ConfigHit(
            src_repo_name=repo_name,
            dst_repo_name=repo,
            file_path=file_path,
            line=line_no,
            key=key,
            raw_line=raw_line,
        )
    ]


def _workflow_uses_hits(
    path: Path, rel: str, *, repo_name: str, others: set[str]
) -> list[ConfigHit]:
    """Field-aware scan of a GitHub Actions workflow's ``jobs:`` block.

    Three shapes matched, each with its own ``key`` (Investigation 043):

    - Job-level ``uses:`` — a reusable-workflow call
      (``owner/repo/.github/workflows/x.yml@ref``), never step-level (a job
      cannot have both ``uses:`` and ``steps:``): ``jobs.<job>.uses``.
    - Step-level ``uses:`` — a composite/marketplace action
      (``owner/repo[/subpath]@ref``): ``jobs.<job>.steps[N].uses``.
    - A step's ``with: repository:`` override, only trusted when that same
      step's ``uses:`` starts with ``actions/checkout`` — absence of
      ``repository:`` is not a hit (GitHub's default checks out the current
      repo): ``jobs.<job>.steps[N].with.repository``.

    Indent tracking mirrors :func:`_compose_service_hits`'s dynamic-capture
    style (job → steps-list-item → step-body-key → with-body-key), one
    level deeper. Malformed/unexpected indentation under-extracts rather
    than raising, same posture as the compose parser.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    hits: list[ConfigHit] = []

    jobs_indent = -1
    in_jobs = False
    job_name: str | None = None
    job_indent = -1
    job_body_indent = -1
    in_steps = False
    steps_indent = -1
    step_list_indent = -1
    step_body_indent = -1
    step_index = -1
    current_step_uses: str | None = None
    in_with = False
    with_indent = -1
    with_body_indent = -1

    def _reset_job_state() -> None:
        nonlocal job_body_indent, in_steps, steps_indent, step_list_indent
        nonlocal step_body_indent, step_index, current_step_uses
        nonlocal in_with, with_indent, with_body_indent
        job_body_indent = -1
        in_steps = False
        steps_indent = -1
        step_list_indent = -1
        step_body_indent = -1
        step_index = -1
        current_step_uses = None
        in_with = False
        with_indent = -1
        with_body_indent = -1

    def _reset_step_state() -> None:
        nonlocal step_list_indent, step_body_indent, step_index
        nonlocal current_step_uses, in_with, with_indent, with_body_indent
        step_list_indent = -1
        step_body_indent = -1
        step_index = -1
        current_step_uses = None
        in_with = False
        with_indent = -1
        with_body_indent = -1

    def _handle_step_key(text: str, indent: int, line_no: int) -> None:
        nonlocal current_step_uses, in_with, with_indent
        uses_match = re.match(r"^uses\s*:\s*(.*)$", text)
        if uses_match is not None:
            value = uses_match.group(1).strip()
            current_step_uses = value.strip("\"'")
            hits.extend(
                _workflow_ref_hit(
                    value,
                    repo_name=repo_name,
                    others=others,
                    file_path=rel,
                    line_no=line_no,
                    key=f"jobs.{job_name}.steps[{step_index}].uses",
                    raw_line=text[:240],
                    allow_reusable=False,
                )
            )
            return
        if re.match(r"^with\s*:\s*$", text):
            in_with = True
            with_indent = indent

    for line_no, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = _indent_width(raw)

        if not in_jobs:
            if re.match(r"^jobs\s*:\s*$", stripped):
                in_jobs = True
                jobs_indent = indent
            continue

        if indent <= jobs_indent:
            break  # left the jobs: block entirely

        if job_name is None or indent <= job_indent:
            if stripped.endswith(":"):
                job_name = stripped[:-1].strip().strip("\"'")
                job_indent = indent
                _reset_job_state()
            else:
                job_name = None
            continue

        if job_body_indent == -1:
            job_body_indent = indent

        if in_steps and indent <= steps_indent:
            _reset_step_state()
            in_steps = False

        if indent == job_body_indent and not in_steps:
            if re.match(r"^uses\s*:", stripped):
                value = stripped.split(":", 1)[1].strip()
                hits.extend(
                    _workflow_ref_hit(
                        value,
                        repo_name=repo_name,
                        others=others,
                        file_path=rel,
                        line_no=line_no,
                        key=f"jobs.{job_name}.uses",
                        raw_line=stripped[:240],
                        allow_reusable=True,
                    )
                )
            elif re.match(r"^steps\s*:\s*$", stripped):
                in_steps = True
                steps_indent = indent
            continue

        if not in_steps:
            continue  # some other job-level key (runs-on, env, secrets, …)

        if step_list_indent == -1:
            step_list_indent = indent

        if indent == step_list_indent and stripped.startswith("-"):
            step_index += 1
            rest = stripped[1:]
            leading_after_dash = len(rest) - len(rest.lstrip(" "))
            step_body_indent = indent + 1 + leading_after_dash
            in_with = False
            with_indent = -1
            with_body_indent = -1
            embedded = rest.lstrip(" ")
            if embedded:
                _handle_step_key(embedded, step_body_indent, line_no)
            continue

        if step_body_indent != -1 and indent == step_body_indent:
            in_with = False
            with_body_indent = -1
            _handle_step_key(stripped, indent, line_no)
            continue

        if in_with:
            if with_body_indent == -1 and indent > with_indent:
                with_body_indent = indent
            if with_body_indent != -1 and indent == with_body_indent:
                repo_match = re.match(r"^repository\s*:\s*(.*)$", stripped)
                if (
                    repo_match is not None
                    and current_step_uses is not None
                    and current_step_uses.startswith(_GHA_CHECKOUT_ACTION_PREFIX)
                ):
                    hits.extend(
                        _workflow_repository_hit(
                            repo_match.group(1),
                            repo_name=repo_name,
                            others=others,
                            file_path=rel,
                            line_no=line_no,
                            key=(
                                f"jobs.{job_name}.steps[{step_index}]"
                                ".with.repository"
                            ),
                            raw_line=stripped[:240],
                        )
                    )

    return hits


def _indent_width(line: str) -> int:
    n = 0
    for ch in line:
        if ch == " ":
            n += 1
        elif ch == "\t":
            n += 2
        else:
            break
    return n
