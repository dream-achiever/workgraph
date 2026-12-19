# SPDX-License-Identifier: Apache-2.0
"""Late binding without upward imports (ADR-0105).

- :func:`alias_module` keeps a moved module's old import path working: the old
  path becomes the same module object as the new one, so ``import old``,
  ``from old import name``, ``module:func`` references and test monkeypatches
  all reach the moved code. Under ``WORKGRAPH_WARN_SHIMS=1`` it also raises a
  :class:`DeprecationWarning`; by default it is silent, so pytest's
  ``filterwarnings = ["error"]`` and every caller outside this repo keep working.
- :func:`load_ref` resolves a ``"module:attr"`` reference at call time. A lower
  layer names a higher layer's hook this way (a registry) instead of importing it.

Standard library only: this is the platform layer.
"""

from __future__ import annotations

import importlib
import os
import sys
import warnings
from typing import Any

WARN_ENV = "WORKGRAPH_WARN_SHIMS"


def alias_module(old: str, new: str) -> None:
    """Make module path ``old`` the already-moved module ``new``.

    Call it as the only statement of the old module (``alias_module(__name__,
    "workgraph.x")``). The import system then returns the new module for
    ``old`` and binds it on the parent package."""
    if os.environ.get(WARN_ENV, "").strip() == "1":
        warnings.warn(
            f"{old} moved to {new}; import it from there (ADR-0105)",
            DeprecationWarning,
            stacklevel=3,
        )
    sys.modules[old] = importlib.import_module(new)


def load_ref(ref: str) -> Any:
    """The object a ``"package.module:attr"`` reference names.

    Raises ValueError for a reference without ``:``, and ImportError or
    AttributeError when the target does not exist."""
    module, sep, attr = ref.partition(":")
    if not sep or not module or not attr:
        raise ValueError(f"not a module:attr reference: {ref!r}")
    obj: Any = importlib.import_module(module)
    for part in attr.split("."):
        obj = getattr(obj, part)
    return obj
