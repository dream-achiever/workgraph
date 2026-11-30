# SPDX-License-Identifier: Apache-2.0
"""One topic word, two meanings: keep the one a track means (ADR-0077 §39.7).

A topic matches by its words alone (``siteindex_terms.match``), so a word
with a second meaning counts pages of another field. Seen in the real
index: the system-design topic "partitioning" was "covered" by *Leetcode:
Palindrome Partitioning*, a string problem. Other everyday clashes: TCP's
sliding window vs the array technique, Rust's ownership vs owning your
work, a git merge conflict vs a conflict with a colleague, power-cut load
shedding vs a server shedding requests.

Each preset may name, per topic, words of the *other* meaning (``not``) and
words of its own (``with``). A match is dropped only when the text has an
other-meaning word and none of its own: an article on database partitioning
that also says "array" still counts. Data only, no model; a topic without
an entry matches exactly as before.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from workgraph.agents.study import siteindex_terms as terms

# preset -> topic (as written in the preset text) -> (other meaning, own meaning)
SENSES: dict[str, dict[str, tuple[str, str]]] = {
    "system-design": {
        "partitioning": (
            "palindrome subset subsets array equal sum string quicksort linked "
            "number numbers integer integers praxis",
            "database databases shard sharding kafka replica replicas cluster "
            "storage distributed horizontal",
        ),
    },
    "dsa": {
        "heaps": (
            "jvm garbage allocation allocator dump",
            "priority queue min max kth heapify sort tree",
        ),
        "sliding window": (
            "tcp congestion packet packets ack protocol",
            "array subarray substring string leetcode maximum minimum longest sum",
        ),
    },
    "cs-fundamentals": {
        "scheduling": (
            "interview interviews calendar meeting meetings appointment shift",
            "cpu process processes thread threads kernel operating preemptive "
            "round robin",
        ),
    },
    "behavioral": {
        "ownership": (
            "rust borrow borrowing borrowed lifetime lifetimes pointer pointers",
            "leadership team stakeholder story behavioral principle principles",
        ),
        "conflict resolution": (
            "git merge rebase crdt crdts replica replicas branch commit",
            "team colleague coworker manager disagreement stakeholder behavioral "
            "interpersonal",
        ),
    },
    "fde": {
        "integrations": (
            "continuous ci unit test testing",
            "customer customers partner api saas enterprise client clients",
        ),
    },
    "ai-engineer": {
        "fine tuning": (
            "jvm garbage sql query index kernel",
            "model models llm lora training dataset",
        ),
    },
    "high-scale": {
        "hot keys": (
            "keyboard shortcut shortcuts vim vscode emacs editor",
            "cache redis partition shard traffic memcached",
        ),
        "circuit breaker": (
            "electrical wiring amp amps voltage",
            "service services microservice microservices timeout retry "
            "resilience hystrix fallback",
        ),
        "load shedding": (
            "electricity power eskom",
            "server servers request requests traffic overload service queue",
        ),
    },
}


def _stems(text: str) -> list[str]:
    return sorted(set(terms.words(text)))


def of(preset: str) -> dict[tuple[str, ...], dict[str, list[str]]]:
    """Topic stems -> {"not": stems, "with": stems} for one preset."""
    out: dict[tuple[str, ...], dict[str, list[str]]] = {}
    for topic, (other, own) in SENSES.get(preset, {}).items():
        ph = terms.phrases(topic)
        if ph:
            out[ph[0]] = {"not": _stems(other), "with": _stems(own)}
    return out


def fits(topic: dict[str, Any], bag: Collection[str]) -> bool:
    """False when ``bag`` (stems) reads as the topic word's other meaning."""
    other = topic.get("not") or ()
    if not other or not any(w in bag for w in other):
        return True
    return any(w in bag for w in topic.get("with") or ())
