# SPDX-License-Identifier: Apache-2.0
"""Moved to :mod:`workgraph.agents.study.core.wallpaper_native` (ADR-0110).

This path stays an alias of that module, so old imports, ``module:func``
references and monkeypatches keep working (ADR-0105 rule 5).
``python -m`` on this path runs the moved module."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from workgraph.agents.study.core.wallpaper_native import *  # noqa: F403
elif __name__ == "__main__":
    import runpy

    runpy.run_module(
        "workgraph.agents.study.core.wallpaper_native",
        run_name="__main__",
        alter_sys=True,
    )
else:
    from workgraph.wiring import alias_module

    alias_module(__name__, "workgraph.agents.study.core.wallpaper_native")
