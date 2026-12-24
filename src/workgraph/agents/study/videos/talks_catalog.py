# SPDX-License-Identifier: Apache-2.0
"""Goal channels followed by themselves (``talks_catalog``).

A built-in list of free YouTube channels per offer track (distributed
systems, high-scale design, inference, agentic AI, interviews, CS
fundamentals, incidents). ``sync`` follows each one once: in
``subscriptions`` mode also the talk finder's ``DEFAULTS`` (that mode reads
only your subscriptions). A channel you stop following
(``study talks follow URL --remove``) is never followed again: every
catalog channel is remembered in ``catalog`` once offered. Off (default):
nothing changes.
"""

from __future__ import annotations

from workgraph.agents.context import HubPaths
from workgraph.agents.study.videos import talks_discover as disc

_YT = "https://www.youtube.com/@"

# (handle, track); handles checked to resolve on 2026-12-12
CATALOG: tuple[tuple[str, str], ...] = (
    ("kleppmann", "distributed systems"),
    ("ScyllaDB", "low latency (P99 CONF)"),
    ("AWSEventsChannel", "high scale (re:Invent)"),
    ("Confluent", "streaming, Kafka"),
    ("gkcs", "system design"),
    ("hellointerview", "system design interviews"),
    ("NeetCode", "coding interviews"),
    ("NeetCodeIO", "coding interviews"),
    ("takeUforward", "DSA"),
    ("GPUMODE", "inference, GPU kernels"),
    ("vllm-project", "inference serving"),
    ("NVIDIADeveloper", "inference"),
    ("PyTorch", "inference, training"),
    ("EfficientNLP", "inference"),
    ("umarjamilai", "transformers from scratch"),
    ("stanfordonline", "CS and ML courses"),
    ("LatentSpacePod", "AI engineering"),
    ("Deeplearningai", "agentic AI"),
    ("LangChain", "agentic AI"),
    ("anthropic-ai", "agentic AI"),
    ("OpenAI", "AI engineering"),
)


def urls(mode: str = "defaults") -> list[str]:
    """Catalog channels; in ``subscriptions`` mode the ``DEFAULTS`` first."""
    base = list(disc.DEFAULTS) if mode != "defaults" else []
    return base + [f"{_YT}{h}" for h, _ in CATALOG if f"{_YT}{h}" not in base]


def sync(paths: HubPaths, mode: str = "defaults") -> list[str]:
    """Follow the catalog channels never offered before; the ones added."""
    data = disc._load(paths)
    seen = set(data.get("catalog") or [])
    gone = set(data["unfollow"])
    new = [u for u in urls(mode) if u not in seen]
    added = []
    for url in new:
        if url not in gone and disc.follow(paths, url, mode=mode)[1]:
            added.append(url)
    if new:
        data = disc._load(paths)
        data["catalog"] = sorted(seen | set(new))
        disc._save(paths, data)
    return added
