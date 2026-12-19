# SPDX-License-Identifier: Apache-2.0
"""Moved to :mod:`workgraph.agents.hub.career_pipeline` (ADR-0105). This path
stays an alias of that module, so old imports and ``module:func`` references
keep working."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from workgraph.agents.hub.career_pipeline import *  # noqa: F403
else:
    from workgraph.wiring import alias_module

    alias_module(__name__, "workgraph.agents.hub.career_pipeline")
