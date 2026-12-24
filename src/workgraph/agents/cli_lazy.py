# SPDX-License-Identifier: Apache-2.0
"""Lazy `workgraph agents` command parsers (Stage F, ADR-0105).

Building every command's parser imported every feature, even for
``workgraph --version``. Inside :func:`only_commands`, a command the command
line does not name gets a placeholder parser with the same help, so ``--help``
reads the same; a named command gets its real parser. Outside it (tests, the
compat dump, the docs) every real parser is built, as before.
``tests/test_cli_lazy_parsers.py`` keeps :data:`LAZY` equal to the real parsers."""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import importlib
from collections.abc import Iterator, Sequence

# (command, help, module, registrar), in `workgraph agents --help` order; one
# registrar may add several commands (review: session and review)
LAZY: tuple[tuple[str, str, str, str], ...] = (
    (
        "work",
        "Shared work log: continue another agent's work",
        "workgraph.agents.worklog",
        "add_work_parser",
    ),
    (
        "components",
        "Component skills: file owners, context, staleness",
        "workgraph.agents.components",
        "add_parser",
    ),
    (
        "feedback",
        "Self-learning loop: signals -> fixes -> outcomes",
        "workgraph.agents.feedback",
        "add_parser",
    ),
    (
        "backup",
        "Back up the hub's portable core to your private git remote",
        "workgraph.agents.backup_cli",
        "add_backup_parser",
    ),
    (
        "session",
        "What waits at the start of a session (todo, lessons, work items)",
        "workgraph.agents.review",
        "add_review_parsers",
    ),
    (
        "review",
        "Write ~/.agents/pending/hub-review.md: everything to act on",
        "workgraph.agents.review",
        "add_review_parsers",
    ),
    (
        "inbox",
        "Everything that waits for you, in one prioritised list (read-only)",
        "workgraph.agents.inbox.cli",
        "add_inbox_parser",
    ),
    (
        "gate",
        "MCP gate: shared budget, breaker and audit trail",
        "workgraph.agents.mcp_wrap",
        "add_gate_parser",
    ),
    (
        "setup",
        (
            "Guided, resumable setup plan (built-in: connections, new-mac, "
            "personal-productivity, or a TOML path)"
        ),
        "workgraph.agents.setup_plan",
        "add_setup_parser",
    ),
    (
        "bundle",
        "Share your setup with a team (no secrets; staged on import)",
        "workgraph.agents.bundle",
        "add_bundle_parser",
    ),
    (
        "trigger",
        "Prompt triggers and repo reminders (developer only)",
        "workgraph.agents.trigger",
        "add_trigger_parser",
    ),
    (
        "verify-text",
        "Flag ids, paths, versions and numbers that no source contains",
        "workgraph.agents.verify_text",
        "add_verify_parser",
    ),
    (
        "lint",
        "Size budgets, strict front matter and owners of agent files",
        "workgraph.agents.lint",
        "add_lint_parser",
    ),
    (
        "split-doc",
        "Split a long skill or doc by heading into linked parts",
        "workgraph.agents.split_doc",
        "add_split_parser",
    ),
    (
        "pending",
        "Stage, review and apply changes to human-only hub files",
        "workgraph.agents.pending",
        "add_pending_parser",
    ),
    (
        "models",
        "Install, update and route free local models",
        "workgraph.agents.localmodels.cli",
        "add_models_parsers",
    ),
    (
        "delegate",
        "Hand a simple task to a local model",
        "workgraph.agents.localmodels.cli",
        "add_models_parsers",
    ),
    (
        "brief",
        "Pending work in chosen repos/branches, every morning and Friday night",
        "workgraph.agents.brief.cli",
        "add_brief_parser",
    ),
    (
        "study",
        (
            "Daily interview concept + Q&A cards on the lock screen, written by local "
            "models"
        ),
        "workgraph.agents.study.cli",
        "add_study_parser",
    ),
    (
        "career",
        "Brag log, debriefs, mocks, job leads and pipeline, private and local",
        "workgraph.agents.career.cli",
        "add_career_parser",
    ),
    (
        "goal",
        "Your goal file: study, career and jobs follow it",
        "workgraph.agents.goalsync",
        "add_goal_parser",
    ),
    (
        "evolve",
        "Daily self-check, grounded ideas and evidence-tracked progress",
        "workgraph.agents.evolve.cli",
        "add_evolve_parser",
    ),
    (
        "learn",
        "Turn tooling commits on a watched branch into product decisions",
        "workgraph.agents.learn.cli",
        "add_learn_parser",
    ),
    (
        "plan",
        "Plan trackers: status checked against evidence",
        "workgraph.agents.plan.cli",
        "add_plan_parser",
    ),
    (
        "precommit",
        "Pre-commit guard: secrets and data dumps stop before the commit",
        "workgraph.agents.precommit.cli",
        "add_precommit_parser",
    ),
    (
        "bench",
        "Scored replay bench for prompts, skills and models",
        "workgraph.agents.bench.cli",
        "add_bench_parser",
    ),
    (
        "search",
        "Search the hub's skills, memory, guides, lessons and folders",
        "workgraph.agents.hub_search",
        "add_search_parser",
    ),
    (
        "cap",
        "One slice of the capability map (a chain, skill or MCP server)",
        "workgraph.agents.capmap_lookup",
        "add_cap_parser",
    ),
    (
        "preflight",
        "Which MCP servers and connections are usable now (blockers first)",
        "workgraph.agents.source_preflight",
        "add_preflight_parser",
    ),
    (
        "schedule",
        "Your commands on a schedule, with preconditions, triggers and remedies",
        "workgraph.agents.schedule.cli",
        "add_schedule_parser",
    ),
    (
        "health",
        (
            "Did each daily feature really produce its result? 14-day grid, named "
            "causes, bounded automatic fixes (no models)"
        ),
        "workgraph.agents.health.cli",
        "add_health_parser",
    ),
    (
        "handoff",
        "Long-chat check, capsule for the next chat, and its hooks",
        "workgraph.agents.handoff.cli",
        "add_handoff_parser",
    ),
    (
        "adopt",
        (
            "Replace a personal ~/.agents/bin script with an alias to workgraph (dry "
            "run unless --yes)"
        ),
        "workgraph.agents.adopt",
        "add_adopt_parser",
    ),
    (
        "improve",
        (
            "Feature graph, dependents, cross features and quality metrics (ADR-0080, "
            "ADR-0082)"
        ),
        "workgraph.agents.improve.cli",
        "add_improve_parser",
    ),
)

_ONLY: contextvars.ContextVar[frozenset[str] | None] = contextvars.ContextVar(
    "workgraph_cli_only", default=None
)


@contextlib.contextmanager
def only_commands(words: Sequence[str]) -> Iterator[None]:
    """Build a lazy command's real parser only when ``words`` names it."""
    token = _ONLY.set(frozenset(words))
    try:
        yield
    finally:
        _ONLY.reset(token)


def add_parsers(asub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add every lazy command to ``asub``: real parsers, or placeholders."""
    only = _ONLY.get()
    groups: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for name, help_text, module, registrar in LAZY:
        groups.setdefault((module, registrar), []).append((name, help_text))
    for (module, registrar), commands in groups.items():
        if only is None or any(name in only for name, _ in commands):
            getattr(importlib.import_module(module), registrar)(asub)
            continue
        for name, help_text in commands:
            asub.add_parser(name, help=help_text)
