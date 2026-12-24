# SPDX-License-Identifier: Apache-2.0
"""Memory gate for local models: load a model only when it fits in free memory.

A scheduled model job on a 24 GB Mac asked Ollama (MLX) for a 7.6 GB reviewer
while a 13.8 GB writer was still loaded; the runner panicked with ``Insufficient
Memory`` and the job's model work was lost (evolve, 2026-12-21/22).

Before a chat or embed, :class:`MemoryGate` compares the model's size plus a
headroom with the memory this Mac can hand out now (free + inactive +
speculative pages). If the model does not fit it walks the developer's
``smaller`` chain in ``~/.agents/models.json`` to the first model that fits,
or raises :class:`NotEnoughMemory` (a ``ModelRuntimeError`` whose reason
starts with ``memory:``), so the job is deferred, not failed.

The gate is off by default: only a process started by a scheduled job whose
``requires`` holds ``memory`` gets it (``GATE_ENV``, set by the schedule
runner); the job itself waits while less than the headroom is free.
Settings (all optional)::

    "memory": {
      "headroom_gb": 2,          # added to the model's size
      "smaller": {"gpt-oss:20b": "qwen3.5:9b", "qwen3.5:9b": "qwen3.5:4b"}
    }
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from typing import Any

from workgraph.agents.context import HubPaths

# read in the hub layer (the schedule's `memory` requirement uses them too);
# imported here under the names this module has always offered
from workgraph.agents.hub.model_policy import (
    DEFAULT_HEADROOM_GB as DEFAULT_HEADROOM_GB,
)
from workgraph.agents.hub.model_policy import MemorySettings as MemorySettings
from workgraph.agents.hub.model_policy import free_bytes as free_bytes
from workgraph.agents.hub.model_policy import memory_settings as load_settings
from workgraph.agents.hub.model_policy import parse_vm_stat as parse_vm_stat
from workgraph.agents.localmodels.runtime import ModelRuntimeError

GATE_ENV = "WORKGRAPH_MEMORY_GATE"
GB = 1e9


class NotEnoughMemory(ModelRuntimeError):
    """The model does not fit in free memory now; run the work later."""

    # the surroundings, not a fault: a feature span logs ``later``
    featurelog_outcome = "later"


def enabled() -> bool:
    return os.environ.get(GATE_ENV, "").strip() == "1"


def _gb(n: float) -> str:
    return f"{n / GB:.1f} GB"


def _name(row: dict[str, Any]) -> str:
    return str(row.get("name") or row.get("model") or "")


def pick(
    model: str,
    sizes: dict[str, int],
    loaded: set[str],
    free: int | None,
    settings: MemorySettings,
) -> tuple[str, str]:
    """The model to load and a note (``""`` when ``model`` itself fits).

    Fits = already loaded, size unknown, free memory unknown, or size +
    headroom <= free. Otherwise the first model of the ``smaller`` chain that
    fits; none: :class:`NotEnoughMemory`."""
    headroom = settings.headroom_gb * GB
    seen: list[str] = []
    name = model
    while name and name not in seen:
        seen.append(name)
        size = sizes.get(name)
        if name in loaded or size is None or free is None or size + headroom <= free:
            if name == model:
                return model, ""
            return name, (
                f"memory: {model} needs {_gb(sizes[model] + headroom)}, "
                f"{_gb(free or 0)} free; using the smaller {name}"
            )
        name = settings.smaller.get(name, "")
    need = sizes.get(model, 0) + headroom
    tried = f" (smaller tried: {', '.join(seen[1:])})" if len(seen) > 1 else ""
    raise NotEnoughMemory(
        f"memory: {model} needs {_gb(need)} (size + {settings.headroom_gb:g} GB "
        f"headroom), {_gb(free or 0)} free{tried}; run again when memory is free"
    )


class MemoryGate:
    """A runtime that loads a model only when it fits (see module doc)."""

    def __init__(
        self,
        inner: Any,  # a Runtime (a test passes a smaller fake)
        paths: HubPaths,
        *,
        free: Callable[[], int | None] = free_bytes,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.inner = inner
        self.paths = paths
        self.url = inner.url
        self.label = inner.label
        self.can_install = inner.can_install
        self._free = free
        self._log = log or (lambda msg: print(msg, file=sys.stderr, flush=True))
        self.settings = load_settings(paths)

    def __getattr__(self, name: str) -> Any:  # version, installed, show, pull ...
        return getattr(self.inner, name)

    def choose(self, model: str) -> str:
        try:
            sizes = {
                _name(m): int(m["size"])
                for m in self.inner.installed()
                if m.get("size") and _name(m)
            }
            loaded = {_name(m) for m in self.inner.loaded()}
        except (ModelRuntimeError, OSError, ValueError, KeyError, TypeError):
            return model  # the runtime cannot say: today's behaviour
        name, note = pick(model, sizes, loaded, self._free(), self.settings)
        if note:
            self._log(note)
        return name

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        out: dict[str, Any] = self.inner.chat(self.choose(model), system, user, **kw)
        return out

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
        out: list[list[float]] = self.inner.embed(self.choose(model), texts, timeout)
        return out

    def pull(self, name: str) -> Iterator[dict[str, Any]]:
        out: Iterator[dict[str, Any]] = self.inner.pull(name)
        return out
