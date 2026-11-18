# SPDX-License-Identifier: Apache-2.0
"""Pick the model runtime adapter (ADR-0071).

Order: ``WORKGRAPH_MODELS_RUNTIME`` (env), then ``"runtime"`` in
``~/.agents/models.json``, then ``ollama``. The URL comes from
``WORKGRAPH_MODELS_URL``, then ``"url"`` in models.json, then the runtime's
default port on 127.0.0.1. Every adapter refuses a non-loopback URL.
"""

from __future__ import annotations

import os

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.localmodels.openai_compat import PRODUCTS, OpenAICompat
from workgraph.agents.localmodels.runtime import (
    Ollama,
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


def make_runtime(paths: HubPaths) -> Runtime:
    settings = policy.load_settings(paths, ram_bytes=0)  # no sysctl just to pick
    name = runtime_name(settings)
    url = os.environ.get("WORKGRAPH_MODELS_URL") or settings.url
    if name == "ollama":
        return Ollama(url=loopback_url(url) if url else runtime_url())
    return OpenAICompat(product=name, url=url, licences=settings.licences)
