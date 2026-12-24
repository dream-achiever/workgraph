# SPDX-License-Identifier: Apache-2.0
"""Moved to :mod:`workgraph.agents.study.learnsites.sites_bookmarks` (ADR-0110).

This path stays an alias of that module, so old imports, ``module:func``
references and monkeypatches keep working (ADR-0105 rule 5)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from workgraph.agents.study.learnsites.sites_bookmarks import *  # noqa: F403
else:
    from workgraph.wiring import alias_module

    alias_module(__name__, "workgraph.agents.study.learnsites.sites_bookmarks")
