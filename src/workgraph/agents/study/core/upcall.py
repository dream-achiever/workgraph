# SPDX-License-Identifier: Apache-2.0
"""Late-bound calls up the study sub-package layers (ADR-0110 rule 4).

A study sub-package imports only sub-packages below it. The few places that
still call a module above them do it through :func:`module`, which imports it
at call time: the same lookup a function-local ``import`` did, so behaviour
and test monkeypatches are unchanged. Every target is listed in
:data:`UPCALLS`; ``tests/test_study_module_paths.py`` fails on a call site
whose target is not listed, so the list can only shrink. Shrink it by moving
the target (or the piece the caller needs) down a layer.
"""

from __future__ import annotations

import importlib
from types import ModuleType

UPCALLS = frozenset(
    {
        # browser/bookmarks_read and learnsites/sites -> the index's offline guard
        "workgraph.agents.study.siteindex.outage",
        # browser/bookmarks_read -> the goal judge
        "workgraph.agents.study.siteindex.goal_fit",
        # learnsites/sites -> sign-in fetches and goal_only hiding
        "workgraph.agents.study.siteindex.autosignin",
        "workgraph.agents.study.siteindex.signin",
        "workgraph.agents.study.siteindex.goal_index",
        # learnsites/sites -> bookmarked hosts
        "workgraph.agents.study.browser.bookmarks_read",
        # learnsites/sites_auto -> the pack's heal log
        "workgraph.agents.study.pack.heal",
        # siteindex/index_source -> concepts studied so far
        "workgraph.agents.study.pack.runner",
        # siteindex/goal -> the active interview target
        "workgraph.agents.study.pack.targets",
        # siteindex/daily -> the cause -> fix texts of `site status`
        "workgraph.agents.study.commands.cli_site",
        # cards/srs -> which answers may be rehearsed
        "workgraph.agents.study.pack.generate",
        # core/ads -> the page audit's paywall line
        "workgraph.agents.study.siteindex.pageaudit",
        # core/cookies -> the study Chrome profile's folder
        "workgraph.agents.study.siteindex.store",
    }
)


def module(name: str) -> ModuleType:
    """The module ``name``, imported now; it must be listed in :data:`UPCALLS`."""
    if name not in UPCALLS:
        raise ValueError(f"{name}: not a listed study upcall (ADR-0110)")
    return importlib.import_module(name)
