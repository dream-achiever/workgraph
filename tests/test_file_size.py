# SPDX-License-Identifier: Apache-2.0
"""Stage D of ADR-0105: no source file over 800 lines.

The files that were longer when Stage D started are listed in :data:`OVER`
with their length then. The list may only shrink: a listed file may not grow
past its number, a file that is split under the limit must leave the list,
and a file not listed may never pass the limit. A split keeps every old name
(the old module imports the moved names back), checked in :data:`SPLITS`.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

import workgraph

SRC = Path(workgraph.__file__).resolve().parent
LIMIT = 800

# path under src/workgraph -> its line count when Stage D started (a ceiling)
OVER: dict[str, int] = {
    "agents/career/cli_leads.py": 1210,
}


def _lengths() -> dict[str, int]:
    return {
        str(f.relative_to(SRC)): len(f.read_text(encoding="utf-8").splitlines())
        for f in SRC.rglob("*.py")
        if "__pycache__" not in f.parts
    }


def test_no_file_passes_the_limit_or_its_old_length() -> None:
    bad = {
        rel: n
        for rel, n in _lengths().items()
        if n > LIMIT and (rel not in OVER or n > OVER[rel])
    }
    assert bad == {}, f"split these under {LIMIT} lines (ADR-0105)"


def test_a_file_split_under_the_limit_leaves_the_list() -> None:
    lengths = _lengths()
    done = sorted(rel for rel in OVER if lengths.get(rel, 0) <= LIMIT)
    assert done == [], "remove these from OVER: they are under the limit now"


# (old module, name, new module): names a split moved; the old module keeps them
# (old module, new module, names it moved); one row per split, newest last
MOVED: list[tuple[str, str, tuple[str, ...]]] = [
    ("agents.backup", "agents.backup_export", ("build_export", "Export", "never")),
    ("agents.backup", "agents.backup_filter", ("filter_json", "Filter", "MAX_FILE")),
    ("agents.backup_export", "agents.backup_filter", ("filter_json", "scan_file")),
    ("agents.backup", "agents.backup_cli", ("cmd_backup", "_cmd_run", "_cmd_restore")),
    ("agents.backup", "agents.backup_restore", ("plan_restore", "prune_plan")),
    (
        "agents.worklog",
        "agents.worklog_cli",
        ("cmd_work", "add_work_parser", "_dispatch"),
    ),
    (
        "agents.worklog",
        "agents.worklog_store",
        ("_save", "_load", "claim_live", "to_markdown"),
    ),
    (
        "agents.study.check",
        "agents.study.check_review",
        ("panel_review", "confirm"),
    ),
    (
        "agents.study.cli_manage",
        "agents.study.cli_config",
        ("_config",),
    ),
    (
        "agents.study.siteindex_autosignin",
        "agents.study.siteindex_cdp",
        ("Cdp",),
    ),
    (
        "agents.study.sites",
        "agents.study.sites_listing",
        ("listing",),
    ),
    (
        "agents.projects",
        "agents.projects_hide",
        ("unhide_project", "hide_project", "rehide_status"),
    ),
    (
        "agents.schedule.runner",
        "agents.schedule.step",
        ("run_step",),
    ),
    (
        "graph.blast_radius",
        "graph.coupled_repos",
        ("build_coupled_repos", "format_coupled_repos", "coupled_edges_for_repo"),
    ),
    (
        "agents.study.bookmarks",
        "agents.study.bookmarks_company",
        ("company_of",),
    ),
    (
        "agents.study.generate",
        "agents.study.generate_outline",
        ("outline",),
    ),
    (
        "agents.study.history",
        "agents.study.history_classify",
        ("classify", "classify_why"),
    ),
    (
        "agents.feedback",
        "agents.feedback_score",
        ("score", "watch"),
    ),
    (
        "agents.study.siteindex_pageaudit",
        "agents.study.siteindex_pagefix",
        ("fix_offline",),
    ),
    (
        "agents.study.siteindex_run",
        "agents.study.siteindex_job",
        ("job", "sources_step", "doctor_step"),
    ),
    (
        "agents.study.siteindex_crawl",
        "agents.study.siteindex_seed",
        ("seed", "candidates", "_api_read"),
    ),
    (
        "graph.config_refs",
        "graph.workflow_refs",
        ("_workflow_uses_hits",),
    ),
    (
        "runconfigs",
        "runconfigs_manifest",
        ("load_manifest",),
    ),
    (
        "runconfigs",
        "runconfigs_render",
        ("render_eclipse", "render_intellij", "render_script"),
    ),
    (
        "agents.doctor",
        "agents.doctor_checks",
        ("check_hooks", "check_models", "check_launchers"),
    ),
    (
        "agents.doctor",
        "agents.doctor_skills",
        ("check_skills", "check_skill_size", "check_skill_hygiene"),
    ),
    (
        "agents.mcp_gate",
        "agents.mcp_gate_policy",
        ("load_policy", "classify", "fingerprint"),
    ),
    (
        "agents.mcp_gate",
        "agents.mcp_gate_store",
        ("Store", "AuditLog"),
    ),
    (
        "agents.mcp_gate",
        "agents.mcp_gate_cli",
        ("run_cli", "cmd_status", "cmd_report"),
    ),
    (
        "agents.guard",
        "agents.guard_shell",
        ("_split",),
    ),
    (
        "agents.guard",
        "agents.guard_rules",
        ("load_policy", "prod_read_only", "SHELL_RULES"),
    ),
    (
        "agents.study.cli",
        "agents.study.cli_jobs",
        ("_tick", "_lockscreen"),
    ),
    (
        "agents.study.cli",
        "agents.study.cli_status",
        ("_status", "_progress", "_follow"),
    ),
    (
        "agents.study.cli",
        "agents.study.cli_generate",
        ("_generate", "_prepare", "_generate_now"),
    ),
    (
        "agents.study.cli_site",
        "agents.study.cli_site_signin",
        ("_signin", "open_from_link", "_auto_signin"),
    ),
    (
        "agents.study.cli_site",
        "agents.study.cli_site_status",
        ("_status",),
    ),
    (
        "agents.study.runner",
        "agents.study.runner_pick",
        ("target_roles", "reference_passages", "course_pick"),
    ),
    (
        "agents.study.runner",
        "agents.study.runner_steps",
        ("write_back", "republish", "publish_pdfs"),
    ),
    (
        "agents.study.runner",
        "agents.study.runner_partial",
        ("load_partial", "save_partial", "adopt_stale_partial"),
    ),
    (
        "agents.study.runner",
        "agents.study.runner_bonus",
        ("basics_picker", "_goal_gap_bonus", "_round_bonus"),
    ),
    (
        "daemon",
        "daemon_update",
        ("local_install_is_newer", "resolve_self_update_source", "SelfUpdateResult"),
    ),
    (
        "daemon",
        "daemon_launchd",
        ("render_plist", "install_launch_agent", "uninstall_launch_agent"),
    ),
    (
        "daemon",
        "daemon_reindex",
        ("ReindexResult", "reindex_repos", "reindex_pid_path"),
    ),
    (
        "agents.cli",
        "agents.cli_parser",
        ("add_agents_parser",),
    ),
    (
        "agents.cli",
        "agents.cli_mcp",
        ("_cmd_mcp", "_mcp_call", "_cmd_mcp_update"),
    ),
    (
        "agents.cli",
        "agents.cli_lessons",
        ("_cmd_lessons", "_lesson_ids", "_review_lesson_groups"),
    ),
    (
        "__main__",
        "main_parser",
        ("build_parser", "_add_daemon_verb_args"),
    ),
    (
        "__main__",
        "main_repos",
        ("_cmd_repos_health", "_cmd_worktree", "_cmd_worktree_check_newer"),
    ),
    (
        "__main__",
        "main_daemon",
        (
            "_cmd_watch",
            "_cmd_daemon_install",
            "_cmd_daemon_uninstall",
            "_DAEMON_DISPATCH",
        ),
    ),
    (
        "__main__",
        "main_update",
        ("_cmd_reindex", "_cmd_update"),
    ),
    (
        "__main__",
        "main_ops",
        ("_cmd_doctor", "_cmd_jobs", "_cmd_stats"),
    ),
    (
        "agents.career.leads.board",
        "agents.career.leads.board_assets",
        ("_CSS", "_JS", "_QUEUE_CSS"),
    ),
    (
        "agents.hub.study_config",
        "agents.hub.study_config_io",
        ("read_obj", "read_rows", "write_json"),
    ),
]
SPLITS = [
    (f"workgraph.{old}", name, f"workgraph.{new}")
    for old, new, names in MOVED
    for name in names
]


@pytest.mark.parametrize(("old", "name", "new"), SPLITS)
def test_split_name_is_the_same_object_at_the_old_path(
    old: str, name: str, new: str
) -> None:
    assert getattr(importlib.import_module(old), name) is getattr(
        importlib.import_module(new), name
    )


def _layer_of(module: str) -> int:
    import sys

    scripts = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import import_contracts as ic

    return int(ic.layer_of(module))


@pytest.mark.parametrize(("old", "new"), sorted({(o, n) for o, n, _ in MOVED}))
def test_split_module_is_in_the_layer_of_its_source(old: str, new: str) -> None:
    assert _layer_of(f"workgraph.{new}") == _layer_of(f"workgraph.{old}")


def test_a_main_block_is_the_last_statement() -> None:
    """``python -m workgraph`` runs ``if __name__ == "__main__":`` as soon as it
    is read: a split that appends code after it (``_here()``, the
    ``moved_names`` hooks) leaves that code undefined when ``main()`` runs."""
    import ast

    bad = []
    for f in sorted(SRC.rglob("*.py")):
        body = ast.parse(f.read_text(encoding="utf-8")).body
        for i, n in enumerate(body):
            if (
                isinstance(n, ast.If)
                and isinstance(n.test, ast.Compare)
                and isinstance(n.test.left, ast.Name)
                and n.test.left.id == "__name__"
                and i != len(body) - 1
            ):
                bad.append(f"{f.relative_to(SRC)}:{n.lineno}")
    assert bad == [], "move the __main__ block to the end"


def _imports(module: str) -> set[str]:
    """Every module ``module`` imports, at any depth (a function-level import
    counts: import-linter's no-package-cycles contract sees it too)."""
    import ast

    path = SRC / (module.removeprefix("workgraph.").replace(".", "/") + ".py")
    out: set[str] = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            out.add(n.module)
            out |= {f"{n.module}.{a.name}" for a in n.names}
    return out


@pytest.mark.parametrize(("old", "new"), sorted({(o, n) for o, n, _ in MOVED}))
def test_split_modules_do_not_import_each_other(old: str, new: str) -> None:
    """A split must not make an import cycle (ADR-0105): when the new module
    reads the old one (``_base``), the old one keeps the moved names through
    ``wiring.moved_names`` instead of importing them back."""
    o, n = f"workgraph.{old}", f"workgraph.{new}"
    assert not (n in _imports(o) and o in _imports(n))
