# SPDX-License-Identifier: Apache-2.0
"""Config-file parsers for config_reference edges (exact member-name tokens)
and datasource_references (ADR-0032 Surface B Mongo/Kafka identity literals).

docker-compose files (``docker-compose.yml``/``.yaml``, ``compose.yml``/
``.yaml``, and ``<env>``-suffixed override variants) are excluded from the
generic per-line scan in :func:`find_config_references` and handled
exclusively by the field-aware :func:`_compose_service_hits` path instead
(Phase 10 slice 2) — narrower and more precise than matching a member-name
token anywhere in the file. They remain fully visible to
:func:`_iter_config_files` and therefore to :func:`find_datasource_references`,
which still scans them generically; only ``find_config_references``'s
handling changed.

GitHub Actions workflow files (``.github/workflows/*.yml``/``.yaml``) get
the same field-aware carve-out (Investigation 043), for an identical reason:
the generic per-line scan already walked these files (``.github`` was never
in ``_SKIP_DIR_NAMES``) and already produced false-positive hits on
``name:``/``run:``/comment lines that merely mention a sibling repo by name
— the same self-name-token-pollution class ADR-0029 documents for sibling
worktrees. :func:`_workflow_uses_hits` instead matches only three
structural GitHub Actions shapes: a job-level reusable-workflow ``uses:``,
a step-level composite/marketplace-action ``uses:``, and an
``actions/checkout`` step's explicit ``with: repository:`` override.

Kubernetes pod-spec manifests get the same carve-out too (Investigation
044), for the identical reason (no ``k8s``/``deploy``/``manifests``/
``helm``/``charts`` directory name is in ``_SKIP_DIR_NAMES`` either) —
but routed by **content**, not filename or a fixed directory, since K8s
manifests have no equivalent convention (``k8s/``, ``deploy/``,
``manifests/``, ``charts/templates/``, or repo root are all real choices):
:func:`_looks_like_k8s_manifest` checks for a bare ``containers:``/
``initContainers:`` key anywhere in the file's already-read lines, and
:func:`_k8s_manifest_hits` matches only ``image:`` fields on that list's
items — not ``env``/``envFrom`` values, ``command:``/``args:`` arrays, or
``configMapRef``/``secretRef`` names, which carry the identical free-text
false-positive risk ``name:``/``run:`` did for workflows.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlparse

from workgraph.graph.models import ConfigHit, DatasourceHit

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        "target",
        "node_modules",
        "graphify-out",
        ".codegraph",
        ".venv",
        "dist",
        "build",
        "__pycache__",
    }
)

_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9_.-]+")
_CONFIG_SUFFIXES = (".properties", ".yml", ".yaml")

_COMPOSE_NAME_RE = re.compile(
    r"^(docker-)?compose(\.[A-Za-z0-9_-]+)?\.ya?ml$", re.IGNORECASE
)
_COMPOSE_DEPENDS_ON_INLINE_RE = re.compile(r"^depends_on\s*:\s*\[(.*)\]\s*$")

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

# Investigation 044: a bare `containers:`/`initContainers:` key is the
# structural signal a YAML file is a K8s pod-spec manifest (Deployment/
# StatefulSet/Job/CronJob/Pod/DaemonSet all share this shape). No fixed
# filename or directory convention exists for K8s manifests the way it does
# for compose or GitHub Actions workflows, so routing is content-based.
_K8S_CONTAINERS_LIST_RE = re.compile(r"^(containers|initContainers)\s*:\s*$")


def _is_compose_file(name: str) -> bool:
    return bool(_COMPOSE_NAME_RE.match(name))


def _is_workflow_file(path: Path) -> bool:
    """True for a file whose immediate parent is ``.github/workflows/``.

    GitHub Actions only discovers workflows directly under that directory
    (never a nested subdirectory), so the check requires the exact
    ``.github/workflows/<file>`` shape via path *parts*, not just the
    filename — unlike :func:`_is_compose_file`, a bare filename match would
    also fire for an unrelated ``build.yml`` anywhere else in the repo.
    """
    parts = path.parts
    if len(parts) < 3:
        return False
    return parts[-2] == "workflows" and parts[-3] == ".github"


def _looks_like_k8s_manifest(lines: list[str]) -> bool:
    """Content-based routing check (Investigation 044) — unlike
    :func:`_is_compose_file`/:func:`_is_workflow_file`, this cannot be
    decided from the path alone, so the caller passes already-read lines
    rather than re-reading the file a second time.

    Accepted, stated risk: an unrelated YAML file that happens to define
    its own top-level ``containers:``/``initContainers:`` key would also be
    routed here — judged low-probability (compose already uses
    ``services:``, not ``containers:``) and, if wrong, produces no spurious
    hits anyway since :func:`_k8s_manifest_hits` only ever matches
    ``image:`` fields within that exact list.
    """
    return any(_K8S_CONTAINERS_LIST_RE.match(line.strip()) for line in lines)


def find_config_references(
    repo_path: Path,
    *,
    repo_name: str,
    member_names: Iterable[str],
) -> list[ConfigHit]:
    """Scan structured config for exact case-sensitive member-name tokens.

    Only matches **other** group members (not self). Comments are skipped.
    No fuzzy / substring matching beyond whole-token equality after splitting
    on non ``[A-Za-z0-9_.-]`` characters.

    docker-compose files are excluded from this generic per-line scan (see
    module docstring) and matched separately via :func:`_compose_service_hits`,
    scoped to ``services.<name>.{image,depends_on,build.context}`` only —
    narrower and more precise than a member-name token appearing anywhere in
    the file (e.g. in an ``environment:`` or ``labels:`` value).

    GitHub Actions workflow files (``.github/workflows/*.yml``/``.yaml``)
    get the same carve-out, matched via :func:`_workflow_uses_hits` instead
    (Investigation 043) — scoped to job/step ``uses:`` and a checkout
    step's ``with: repository:`` only, not any ``name:``/``run:``/comment
    line that happens to mention a member repo's name.

    Kubernetes pod-spec manifests get the same carve-out too (Investigation
    044), matched via :func:`_k8s_manifest_hits` instead — scoped to
    ``image:`` fields on a ``containers:``/``initContainers:`` list only,
    not ``env``/``command:``/``args:`` free text. Routed by content (a
    ``containers:``/``initContainers:`` key found while reading the file
    for the generic scan below), not by filename or a fixed directory —
    the file is read exactly once either way.
    """
    others = {n for n in member_names if n != repo_name}
    if not others:
        return []
    root = repo_path.resolve()
    hits: list[ConfigHit] = []
    compose_paths: list[Path] = []
    workflow_paths: list[Path] = []
    for path in _iter_config_files(root):
        if _is_compose_file(path.name):
            compose_paths.append(path)
            continue
        if _is_workflow_file(path):
            workflow_paths.append(path)
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        if _looks_like_k8s_manifest(lines):
            hits.extend(
                _k8s_manifest_hits(lines, rel, repo_name=repo_name, others=others)
            )
            continue
        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or _is_comment(stripped, path.suffix):
                continue
            tokens = [t for t in _TOKEN_SPLIT.split(stripped) if t]
            matched = sorted({t for t in tokens if t in others})
            if not matched:
                continue
            key = _config_key(stripped, path.suffix)
            for dst in matched:
                hits.append(
                    ConfigHit(
                        src_repo_name=repo_name,
                        dst_repo_name=dst,
                        file_path=rel,
                        line=line_no,
                        key=key,
                        raw_line=stripped[:240],
                    )
                )
    for path in compose_paths:
        rel = path.relative_to(root).as_posix()
        hits.extend(
            _compose_service_hits(path, rel, repo_name=repo_name, others=others)
        )
    for path in workflow_paths:
        rel = path.relative_to(root).as_posix()
        hits.extend(
            _workflow_uses_hits(path, rel, repo_name=repo_name, others=others)
        )
    return hits


def _compose_service_hits(
    path: Path, rel: str, *, repo_name: str, others: set[str]
) -> list[ConfigHit]:
    """Field-aware scan of a compose file's ``services:`` block.

    ``image``, ``depends_on`` (block-list, inline/flow, and
    condition-mapping forms), and ``build.context`` (shorthand string or
    nested mapping form) are matched. For the condition-mapping form
    (``depends_on:\\n  svc:\\n    condition: ...``), only the dependency
    name (``svc``) is matched; the nested ``condition:`` line/value is
    deliberately ignored — it's config, not a repo reference. Malformed/
    unexpected indentation under-extracts rather than raising, same posture
    as :func:`workgraph.graph.openapi_paths._parse_paths_block`.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    hits: list[ConfigHit] = []

    services_indent = -1
    in_services = False
    service_name: str | None = None
    service_indent = -1
    mode: str | None = None  # "depends_on" | "build" | None
    mode_indent = -1
    # Indent of the first dependency-name key seen in mapping-form
    # depends_on: (e.g. `svc:`), so a deeper-nested line (e.g. `condition:`)
    # can be told apart from a sibling dependency name at the same indent.
    depends_on_entry_indent = -1

    for line_no, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = _indent_width(line)

        if not in_services:
            if re.match(r"^services\s*:\s*$", stripped):
                in_services = True
                services_indent = indent
            continue

        if indent <= services_indent:
            break  # left the services: block entirely

        if service_name is None or indent <= service_indent:
            if stripped.endswith(":"):
                service_name = stripped[:-1].strip().strip("\"'")
                service_indent = indent
                mode = None
                mode_indent = -1
                depends_on_entry_indent = -1
            else:
                service_name = None
            continue

        if mode is not None and indent <= mode_indent:
            mode = None
            mode_indent = -1
            depends_on_entry_indent = -1

        if mode == "depends_on" and stripped.startswith("- "):
            value = stripped[2:].strip().strip("\"'")
            hits.extend(
                _compose_hit(
                    value,
                    repo_name=repo_name,
                    others=others,
                    file_path=rel,
                    line_no=line_no,
                    key=f"services.{service_name}.depends_on",
                    raw_line=stripped[:240],
                )
            )
            continue

        if mode == "depends_on" and stripped.endswith(":"):
            # Condition-mapping form: a dependency-name key one indent level
            # under `depends_on:` (e.g. `svc:`), vs. a nested `condition:`
            # key one level deeper still — only the former is a reference.
            if depends_on_entry_indent == -1:
                depends_on_entry_indent = indent
            if indent == depends_on_entry_indent:
                value = stripped[:-1].strip().strip("\"'")
                hits.extend(
                    _compose_hit(
                        value,
                        repo_name=repo_name,
                        others=others,
                        file_path=rel,
                        line_no=line_no,
                        key=f"services.{service_name}.depends_on",
                        raw_line=stripped[:240],
                    )
                )
            continue

        if mode == "build" and re.match(r"^context\s*:", stripped):
            value = stripped.split(":", 1)[1].strip().strip("\"'")
            hits.extend(
                _compose_hit(
                    value,
                    repo_name=repo_name,
                    others=others,
                    file_path=rel,
                    line_no=line_no,
                    key=f"services.{service_name}.build.context",
                    raw_line=stripped[:240],
                )
            )
            continue

        depends_on_inline_match = _COMPOSE_DEPENDS_ON_INLINE_RE.match(stripped)

        if re.match(r"^image\s*:", stripped):
            value = stripped.split(":", 1)[1].strip().strip("\"'")
            hits.extend(
                _compose_hit(
                    value,
                    repo_name=repo_name,
                    others=others,
                    file_path=rel,
                    line_no=line_no,
                    key=f"services.{service_name}.image",
                    raw_line=stripped[:240],
                )
            )
        elif depends_on_inline_match is not None:
            for raw_dep in depends_on_inline_match.group(1).split(","):
                value = raw_dep.strip().strip("\"'")
                if not value:
                    continue
                hits.extend(
                    _compose_hit(
                        value,
                        repo_name=repo_name,
                        others=others,
                        file_path=rel,
                        line_no=line_no,
                        key=f"services.{service_name}.depends_on",
                        raw_line=stripped[:240],
                    )
                )
        elif re.match(r"^depends_on\s*:\s*$", stripped):
            mode = "depends_on"
            mode_indent = indent
            depends_on_entry_indent = -1
        elif re.match(r"^build\s*:\s*$", stripped):
            mode = "build"
            mode_indent = indent
        elif re.match(r"^build\s*:", stripped):
            value = stripped.split(":", 1)[1].strip().strip("\"'")
            hits.extend(
                _compose_hit(
                    value,
                    repo_name=repo_name,
                    others=others,
                    file_path=rel,
                    line_no=line_no,
                    key=f"services.{service_name}.build.context",
                    raw_line=stripped[:240],
                )
            )

    return hits


def _compose_hit(
    value: str,
    *,
    repo_name: str,
    others: set[str],
    file_path: str,
    line_no: int,
    key: str,
    raw_line: str,
) -> list[ConfigHit]:
    tokens = [t for t in _TOKEN_SPLIT.split(value) if t]
    matched = sorted({t for t in tokens if t in others})
    return [
        ConfigHit(
            src_repo_name=repo_name,
            dst_repo_name=dst,
            file_path=file_path,
            line=line_no,
            key=key,
            raw_line=raw_line,
        )
        for dst in matched
    ]


def _k8s_manifest_hits(
    lines: list[str], rel: str, *, repo_name: str, others: set[str]
) -> list[ConfigHit]:
    """Field-aware scan of a K8s manifest's ``containers:``/
    ``initContainers:`` list(s) (Investigation 044).

    Only ``image:`` fields on list items are matched — delegated to
    :func:`_compose_hit` unchanged, since an image string needs the same
    whole-token-equality matching as compose's own ``image:`` field, not a
    new regex. ``env``/``envFrom`` values, ``configMapRef``/``secretRef``
    names, and ``command:``/``args:`` arrays are deliberately not matched
    (free-text app config / same-namespace resource references, not a
    declared cross-repo coupling fact).

    Takes already-read ``lines`` rather than a ``Path`` (unlike
    :func:`_compose_service_hits`/:func:`_workflow_uses_hits`) because the
    caller must read the file to decide routing in the first place
    (:func:`_looks_like_k8s_manifest`) — content-based routing, not
    filename/directory-based.

    A bare ``---`` document separator resets all tracked state — K8s
    manifests are routinely multi-document, unlike compose or GitHub
    Actions workflow files, which are always single-document. Malformed/
    unexpected indentation under-extracts rather than raising, same
    posture as the compose parser.
    """
    hits: list[ConfigHit] = []

    in_list: str | None = None  # "containers" | "initContainers" | None
    list_indent = -1
    item_indent = -1
    item_body_indent = -1
    item_index = -1

    def _handle_item_key(text: str, line_no: int) -> None:
        match = re.match(r"^image\s*:\s*(.*)$", text)
        if match is None:
            return
        value = match.group(1).strip().strip("\"'")
        hits.extend(
            _compose_hit(
                value,
                repo_name=repo_name,
                others=others,
                file_path=rel,
                line_no=line_no,
                key=f"{in_list}[{item_index}].image",
                raw_line=text[:240],
            )
        )

    for line_no, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped == "---":
            in_list = None
            list_indent = -1
            item_indent = -1
            item_body_indent = -1
            item_index = -1
            continue
        if stripped.startswith("#"):
            continue
        indent = _indent_width(raw)

        list_match = _K8S_CONTAINERS_LIST_RE.match(stripped)
        if list_match is not None:
            in_list = list_match.group(1)
            list_indent = indent
            item_indent = -1
            item_body_indent = -1
            item_index = -1
            continue

        if in_list is None:
            continue

        if indent <= list_indent:
            in_list = None
            item_indent = -1
            item_body_indent = -1
            item_index = -1
            continue

        if item_indent == -1:
            item_indent = indent

        if indent == item_indent and stripped.startswith("-"):
            item_index += 1
            rest = stripped[1:]
            leading_after_dash = len(rest) - len(rest.lstrip(" "))
            item_body_indent = indent + 1 + leading_after_dash
            embedded = rest.lstrip(" ")
            if embedded:
                _handle_item_key(embedded, line_no)
            continue

        if item_body_indent != -1 and indent == item_body_indent:
            _handle_item_key(stripped, line_no)

    return hits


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


def _iter_config_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(p in _SKIP_DIR_NAMES for p in path.parts):
            continue
        # docker-compose.yml / .yaml already covered via _CONFIG_SUFFIXES;
        # bare Dockerfile / Dockerfile.* need an explicit name match.
        name = path.name
        if (
            path.suffix.lower() in _CONFIG_SUFFIXES
            or name == "Dockerfile"
            or name.startswith("Dockerfile.")
        ):
            out.append(path)
    return sorted(out)


def _is_comment(stripped: str, suffix: str) -> bool:
    if suffix.lower() == ".properties":
        return stripped.startswith("#") or stripped.startswith("!")
    # YAML
    return stripped.startswith("#")


def _config_key(stripped: str, suffix: str) -> str:
    if suffix.lower() == ".properties" and "=" in stripped:
        return stripped.split("=", 1)[0].strip()
    if suffix.lower() in {".yml", ".yaml"} and ":" in stripped:
        return stripped.split(":", 1)[0].strip()
    return stripped[:80]


def _config_value(stripped: str, suffix: str) -> str | None:
    if suffix.lower() == ".properties" and "=" in stripped:
        return stripped.split("=", 1)[1].strip()
    if suffix.lower() in {".yml", ".yaml"} and ":" in stripped:
        return stripped.split(":", 1)[1].strip()
    return None


# --- ADR-0032 Surface B: datasources.identity_key -------------------------
#
# Definition resolved by Investigation 013 (plus two same-day addenda) before
# any of this was written as code — ported verbatim, not re-derived:
#
#   identity_key = f"{normalized_host}/{database_or_namespace}::{resource_name}"
#   identity_key = f"{normalized_host}::{resource_name}"   # kafka / no database
#
# Name alone is explicitly rejected (collides unrelated services sharing a
# common collection/topic name); normalized_host must be order-independent
# (sorted, deduped host list) and bracket-aware for IPv6 literals.


def extract_hosts(value: str) -> list[str]:
    """Sorted, deduped host list from a URI or bare comma-authority string.

    Investigation 013 + two addenda: ``urlparse(...).hostname`` only returns
    the first host of a multi-host authority and mis-parses Kafka's bare
    (no-``scheme://``) ``bootstrap.servers`` value entirely. This instead
    takes ``netloc`` when ``"://"`` is present (else treats the whole value
    as the authority), strips ``user:pass@`` userinfo, splits on ``,``, and
    is bracket-aware per token so an IPv6 literal (``[::1]:27017``) is not
    truncated at its own first internal colon.
    """
    authority = urlparse(value).netloc if "://" in value else value
    if "@" in authority:
        authority = authority.rsplit("@", 1)[1]
    hosts: list[str] = []
    for raw_token in authority.split(","):
        token = raw_token.strip()
        if not token:
            continue
        if token.startswith("["):
            end = token.find("]")
            host = token[: end + 1].lower() if end != -1 else token.lower()
        else:
            host = token.split(":", 1)[0].strip().lower()
        if host:
            hosts.append(host)
    return sorted(set(hosts))


def normalized_host(value: str) -> str:
    """Order-independent host-list component of ``identity_key``."""
    return ",".join(extract_hosts(value))


def datasource_identity_key(
    *,
    kind: str,
    host_value: str,
    database_or_namespace: str,
    resource_name: str,
) -> str:
    """``identity_key`` per Investigation 013's resolved definition.

    Known, accepted limitation (Investigation 013 addendum, left unfixed by
    design): a config declaring a *partial* host subset normalizes to a
    different key than one declaring the full replica-set host list for the
    same cluster — a false negative (missed hop), never a false positive.
    The flagged real fix (preferring a ``replicaSet=`` query parameter when
    present) is out of scope here, same as the investigation left it.
    """
    host = normalized_host(host_value)
    if kind == "kafka_topic" or not database_or_namespace:
        return f"{host}::{resource_name}"
    return f"{host}/{database_or_namespace}::{resource_name}"


_MONGO_URI_SUFFIXES = (".uri", ".url")
_MONGO_DATABASE_SUFFIX = ".database"
_MONGO_COLLECTION_NAME_SUFFIX = ".collection-name"
_MONGO_COLLECTION_DOTTED = re.compile(r"\.collection\.[A-Za-z0-9_-]+$", re.IGNORECASE)
# Investigation 022: real config uses bare `.collection` (no `-name` suffix)
# and camelCase compounds (`.usersCollection`, `.usersCouponCollection`) far
# more than the `.collection-name`/`.collection.<x>` shapes above. Matched
# against the already-lowercased key, so bare and camelCase are
# indistinguishable by casing alone — both just end in "collection".
_MONGO_COLLECTION_BARE_OR_CAMEL = re.compile(r"collection$", re.IGNORECASE)
_KAFKA_BOOTSTRAP_SUFFIXES = (".bootstrap-servers", ".bootstrap.servers")
# Investigation 022: real config uses a singular `.kafka.topic` *suffix* on
# an app-specific prefix (`cable.configuration.ledger.kafka.topic=<name>`),
# not only the plural `kafka.topics.<name>` prefix/namespace form.
_KAFKA_TOPIC_KEY = re.compile(r"(^|\.)kafka\.topics?(\.|$)", re.IGNORECASE)

_ConfigEntry = tuple[int, str, str, str]  # (line_no, key, value, raw_line)


def find_datasource_references(
    repo_path: Path, *, repo_name: str
) -> list[DatasourceHit]:
    """Extract Mongo/Kafka identity literals from the same config-file walk
    ``find_config_references`` already performs (ADR-0032 Surface B).

    Scope is deliberately limited to config-declared identities (not a
    connection-string parser, no live DB/broker introspection). Supported key
    shapes, matched case-insensitively, one file = one config context (a
    collection/topic key pairs with the nearest uri/bootstrap-servers key
    declared in the *same* file): ``*.mongodb.uri`` / ``*.mongodb.url``
    (host), ``*.mongodb.database`` (namespace), ``*.collection-name``,
    ``*.collection.<name>``, bare ``*.collection``, or camelCase
    ``*Collection`` (Mongo collection, Investigation 022 widened the latter
    two); ``*.bootstrap-servers`` (Kafka host), ``kafka.topics.*`` or a bare
    ``*.kafka.topic`` suffix (Kafka topic, Investigation 022 widened the
    latter).

    Known limitation, left unfixed by design (Investigation 022, mirroring
    the partial-host-subset posture in Investigation 013): one file is
    treated as one config context, so every matching collection/topic key in
    a file is attributed to that file's single (first-found) URI/
    bootstrap-servers entry. A file declaring several distinct logical
    clusters (e.g. one Mongo URI per region, each block with its own
    collection keys) has every region's collections misattributed to the
    one URI found — a real accuracy gap, not a false positive across
    unrelated repos, and strictly better than the prior zero-signal state.
    Fixing it requires block-scoped grouping within a file, a bigger change
    than this widening; out of scope here.
    """
    root = repo_path.resolve()
    hits: list[DatasourceHit] = []
    for path in _iter_config_files(root):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        entries: list[_ConfigEntry] = []
        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or _is_comment(stripped, path.suffix):
                continue
            value = _config_value(stripped, path.suffix)
            if value is None:
                continue
            key = _config_key(stripped, path.suffix)
            entries.append((line_no, key, value, stripped[:240]))
        hits.extend(_mongo_hits(entries, repo_name=repo_name, file_path=rel))
        hits.extend(_kafka_hits(entries, repo_name=repo_name, file_path=rel))
    return hits


def _mongo_hits(
    entries: list[_ConfigEntry], *, repo_name: str, file_path: str
) -> list[DatasourceHit]:
    uri_entry = next(
        (e for e in entries if e[1].lower().endswith(_MONGO_URI_SUFFIXES)), None
    )
    if uri_entry is None:
        return []
    uri_value = uri_entry[2]
    db_entry = next(
        (e for e in entries if e[1].lower().endswith(_MONGO_DATABASE_SUFFIX)), None
    )
    database = db_entry[2] if db_entry is not None else _database_from_uri(uri_value)
    out: list[DatasourceHit] = []
    for line_no, key, value, raw in entries:
        lowered = key.lower()
        is_collection = (
            lowered.endswith(_MONGO_COLLECTION_NAME_SUFFIX)
            or _MONGO_COLLECTION_DOTTED.search(lowered)
            or _MONGO_COLLECTION_BARE_OR_CAMEL.search(lowered)
        )
        if not is_collection or not value:
            continue
        identity = datasource_identity_key(
            kind="mongo_collection",
            host_value=uri_value,
            database_or_namespace=database,
            resource_name=value,
        )
        out.append(
            DatasourceHit(
                repo_name=repo_name,
                kind="mongo_collection",
                name=value,
                identity_key=identity,
                file_path=file_path,
                line=line_no,
                raw_line=raw,
            )
        )
    return out


def _kafka_hits(
    entries: list[_ConfigEntry], *, repo_name: str, file_path: str
) -> list[DatasourceHit]:
    bootstrap_entry = next(
        (e for e in entries if e[1].lower().endswith(_KAFKA_BOOTSTRAP_SUFFIXES)), None
    )
    if bootstrap_entry is None:
        return []
    bootstrap_value = bootstrap_entry[2]
    out: list[DatasourceHit] = []
    for line_no, key, value, raw in entries:
        if not _KAFKA_TOPIC_KEY.search(key.lower()) or not value:
            continue
        identity = datasource_identity_key(
            kind="kafka_topic",
            host_value=bootstrap_value,
            database_or_namespace="",
            resource_name=value,
        )
        out.append(
            DatasourceHit(
                repo_name=repo_name,
                kind="kafka_topic",
                name=value,
                identity_key=identity,
                file_path=file_path,
                line=line_no,
                raw_line=raw,
            )
        )
    return out


def _database_from_uri(uri: str) -> str:
    if "://" not in uri:
        return ""
    return urlparse(uri).path.lstrip("/").split("?", 1)[0]
