# SPDX-License-Identifier: Apache-2.0
"""Pick the model runtime adapter (ADR-0071).

Order: ``WORKGRAPH_MODELS_RUNTIME`` (env), then ``"runtime"`` in
``~/.agents/models.json``, then ``ollama``. The URL comes from
``WORKGRAPH_MODELS_URL``, then ``"url"`` in models.json, then the runtime's
default port on 127.0.0.1. Every adapter refuses a non-loopback URL.

Background work (``WORKGRAPH_BACKGROUND=1``) gets the adapter behind
:class:`HoursGate`: outside the model hours (ADR-0087) chat, embed and pull
raise :class:`OutsideModelHours`, which callers already treat as "runtime
unavailable". Cheap reads (version, installed, loaded) always pass.
So does every process when the hours apply to all work or work-from-home
days are set (ADR-0089): on a WFH day no model work runs at all.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import guard, hours, memory, policy
from workgraph.agents.localmodels.openai_compat import PRODUCTS, OpenAICompat
from workgraph.agents.localmodels.runtime import (
    ModelRuntimeError,
    Ollama,
    RegistryInfo,
    Runtime,
    loopback_url,
    runtime_url,
)

RUNTIMES = ("ollama", *PRODUCTS)


def runtime_name(settings: policy.Settings) -> str:
    name = (
        (os.environ.get("WORKGRAPH_MODELS_RUNTIME") or settings.runtime).strip().lower()
    )
    name = name.replace(".", "").replace("-", "").replace(" ", "")
    if name not in RUNTIMES:
        raise ValueError(
            f"unknown model runtime {name!r}; use one of: {', '.join(RUNTIMES)}"
        )
    return name


def make_runtime(paths: HubPaths, feature: str | None = None) -> Runtime:
    """The runtime adapter, behind the hours gate when it applies, with every
    chat and embed passing the guard (input budget, usage row). ``feature``
    names the caller in the usage rows; by default the calling module's
    feature (``study``, ``evolve``, ``delegate``, ...)."""
    if feature is None:
        feature = guard.feature_of(sys._getframe(1).f_globals.get("__name__", ""))
    settings = policy.load_settings(paths, ram_bytes=0)  # no sysctl just to pick
    name = runtime_name(settings)
    url = os.environ.get("WORKGRAPH_MODELS_URL") or settings.url
    rt: Runtime
    if name == "ollama":
        rt = Ollama(url=loopback_url(url) if url else runtime_url())
    else:
        rt = OpenAICompat(product=name, url=url, licences=settings.licences)
    out: Runtime = HoursGate(rt, paths) if hours.gated(paths) else rt
    if memory.enabled():  # a scheduled job that asked for `memory` (off by default)
        out = memory.MemoryGate(out, paths)
    return guard.install(out, paths, feature)  # type: ignore[no-any-return]


class OutsideModelHours(ModelRuntimeError):
    """Background model work asked for outside the model hours."""

    # the work waits for the next model hours; a feature span logs ``later``
    featurelog_outcome = "later"


class HoursGate:
    """A runtime whose model work waits for the model hours (ADR-0087)."""

    def __init__(self, inner: Runtime, paths: HubPaths) -> None:
        self.inner = inner
        self.paths = paths
        self.url = inner.url
        self.label = inner.label
        self.can_install = inner.can_install

    def _check(self) -> None:
        why = hours.closed_reason(self.paths)
        if why:
            raise OutsideModelHours(why)

    def version(self) -> str:
        return self.inner.version()

    def installed(self) -> list[dict[str, Any]]:
        return self.inner.installed()

    def loaded(self) -> list[dict[str, Any]]:
        return self.inner.loaded()

    def show(self, name: str) -> dict[str, Any]:
        return self.inner.show(name)

    def delete(self, name: str) -> None:
        self.inner.delete(name)

    def registry_info(self, name: str) -> RegistryInfo:
        return self.inner.registry_info(name)

    def pull(self, name: str) -> Iterator[dict[str, Any]]:
        self._check()
        return self.inner.pull(name)

    def chat(
        self,
        model: str,
        system: str,
        user: str,
        *,
        max_tokens: int,
        num_ctx: int,
        timeout: float,
        think: bool = False,
        fmt: dict[str, Any] | None = None,
        messages: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        self._check()
        if messages is None:  # the call every runtime takes
            return self.inner.chat(
                model,
                system,
                user,
                max_tokens=max_tokens,
                num_ctx=num_ctx,
                timeout=timeout,
                think=think,
                fmt=fmt,
            )
        return self.inner.chat(
            model,
            system,
            user,
            max_tokens=max_tokens,
            num_ctx=num_ctx,
            timeout=timeout,
            think=think,
            fmt=fmt,
            messages=messages,
        )

    def embed(self, model: str, texts: list[str], timeout: float) -> list[list[float]]:
        self._check()
        return self.inner.embed(model, texts, timeout)
