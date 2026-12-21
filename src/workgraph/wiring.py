# SPDX-License-Identifier: Apache-2.0
"""Late binding without upward imports (ADR-0105).

- :func:`alias_module` keeps a moved module's old import path working: the old
  path becomes the same module object as the new one, so ``import old``,
  ``from old import name``, ``module:func`` references and test monkeypatches
  all reach the moved code. Under ``WORKGRAPH_WARN_SHIMS=1`` it also raises a
  :class:`DeprecationWarning`; by default it is silent, so pytest's
  ``filterwarnings = ["error"]`` and every caller outside this repo keep working.
- :func:`moved_names` keeps names that moved out of a module that stays (a
  module split to break a cycle) reachable as attributes of the old module,
  loaded on first use (PEP 562), so the old module need not import the new one.
- :func:`load_ref` resolves a ``"module:attr"`` reference at call time. A lower
  layer names a higher layer's hook this way (a registry) instead of importing it.

Standard library only: this is the platform layer.
"""

from __future__ import annotations

import importlib
import os
import sys
import warnings
from collections.abc import Callable, Mapping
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


def moved_names(
    old: str, names: Mapping[str, str]
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """``(__getattr__, __dir__)`` for module ``old``: each name in ``names``
    (name -> module it moved to) resolves from its new module on first use.

    Assign both at the end of the old module::

        __getattr__, __dir__ = moved_names(__name__, {"f": "workgraph.new"})

    The old module then does not import the new one, so a split breaks the
    import cycle, while ``from old import f`` and ``old.f`` keep working."""
    module = sys.modules[old]

    def getattr_(name: str) -> Any:
        target = names.get(name)
        if target is None:
            raise AttributeError(f"module {old!r} has no attribute {name!r}")
        if os.environ.get(WARN_ENV, "").strip() == "1":
            warnings.warn(
                f"{old}.{name} moved to {target}; import it from there (ADR-0105)",
                DeprecationWarning,
                stacklevel=2,
            )
        return getattr(importlib.import_module(target), name)

    def dir_() -> list[str]:
        return sorted(set(vars(module)) | set(names))

    return getattr_, dir_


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
