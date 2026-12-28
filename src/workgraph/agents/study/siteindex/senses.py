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
words of its own (``with``). A match is dropped when the text has more
other-meaning words than own-meaning words: an article on database
partitioning that also says "array" still counts (1 against several), but
*PyTorch Fully Sharded Data Parallel* (pytorch, fsdp, gpu, train against one
"key") does not. The topic's own words never count as own-meaning words:
"shard" is in every page the topic "sharding" matched, so it once rescued
them all (2026-12-09). Data only, no model; a topic without an entry
matches exactly as before.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from workgraph.agents.study.siteindex import terms

# preset -> topic (as written in the preset text) -> (other meaning, own meaning)
SENSES: dict[str, dict[str, tuple[str, str]]] = {
    "system-design": {
        "sharding": (
            "pytorch fsdp gpu gpus training tensor tensors",
            "database databases key keys range hash shard rebalancing",
        ),
        "caching": (
            "cpu l1 l2 l3 flush flushing processor processors numa",
            "redis memcached cdn distributed invalidation ttl eviction lru "
            "server servers database databases",
        ),
        "partitioning": (
            "palindrome subset subsets array equal sum string quicksort linked "
            "number numbers integer integers praxis",
            "database databases shard sharding kafka replica replicas cluster "
            "storage distributed horizontal",
        ),
    },
    "backend": {
        "caching": (
            "cpu l1 l2 l3 flush flushing processor processors numa",
            "redis memcached cdn distributed invalidation ttl eviction lru "
            "server servers database databases",
        ),
    },
    "system-design-cases": {
        "chat system": (
            "podcast episode conversation reasoning",
            "message messages messaging websocket websockets realtime delivery "
            "group groups",
        ),
        "leaderboard": (
            "chatbot arena llm llms benchmark benchmarks preference",
            "redis sorted rank ranking game games player players",
        ),
        "parking lot": (
            "rust mutex mutexes crate futex lock locks",
            "vehicle vehicles spot spots garage ticket tickets floor floors",
        ),
        "library management": (
            "memory cppreference allocator allocators c++ std heap",
            "book books member members borrow lld issue librarian",
        ),
        "snake ladder": (
            "leetcode bfs",
            "board dice player players class classes lld",
        ),
    },
    "eng-blogs": {
        "postmortem": (
            "soc gdpr hipaa compliance audit audits",
            "outage outages incident incidents root cause timeline lessons",
        ),
        "incident review": (
            "pricing pros cons alternatives vendor",
            "outage outages postmortem root cause timeline lessons",
        ),
    },
    "career": {
        "levels": (
            "abstraction abstractions function functions logging log logs page "
            "document documents extraction",
            "senior staff principal promotion ladder l4 l5 l6 l7 compensation "
            "engineer engineers career",
        ),
    },
    "dsa": {
        "heaps": (
            "jvm garbage allocation allocator dump",
            "priority queue min max kth heapify sort tree",
        ),
        "sorting": (
            "hibernate jpa sql orderby query queries",
            "algorithm algorithms quicksort mergesort array arrays complexity",
        ),
        "sliding window": (
            "tcp congestion packet packets ack protocol",
            "array subarray substring string leetcode maximum minimum longest sum",
        ),
    },
    "cs-fundamentals": {
        "processes": (
            "hiring interview interviews business onboarding llamaindex rag "
            "document documents vendor vendors extraction",
            "kernel thread threads fork pid scheduler operating os memory",
        ),
        "threads": (
            # "error"/"exception" are in every long Java article too: the own
            # words below (synchronized, race, pool, safety) must outnumber
            # them, or SimpleDateFormat thread safety is dropped (2026-12-09)
            "exception exceptions error errors fix nosuchmethoderror forum "
            "reply replies twitter tweet community conversation conversations",
            "kernel concurrency concurrent mutex scheduler operating lock locks "
            "synchronized race deadlock multithreading pool safety",
        ),
        "file systems": (
            "git monorepo",
            "inode inodes fsync kernel disk block blocks journaling",
        ),
        "virtual memory": (
            "gpu gpus cuda pandas rapids nvidia",
            "page pages paging tlb kernel os swap address operating",
        ),
        "isolation": (
            "workload workloads tenant tenants site browser sandbox sandboxing",
            "transaction transactions serializable acid snapshot committed mvcc",
        ),
        "database internals": (
            "git",
            "storage engine btree lsm wal postgres postgresql mysql innodb",
        ),
        "scheduling": (
            "interview interviews calendar meeting meetings appointment shift "
            "pilot pilots",
            "cpu process processes thread threads kernel operating preemptive "
            "round robin",
        ),
    },
    "behavioral": {
        "ownership": (
            "rust borrow borrowing borrowed lifetime lifetimes pointer pointers "
            "error errors codeowners alert alerts",
            "leadership team stakeholder story behavioral principle principles",
        ),
        "conflict resolution": (
            "git merge rebase crdt crdts replica replicas branch commit "
            "assembly assemblies dll nuget cassandra uuid write writes",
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
        "event sourcing": (
            "lambda cloudformation trigger triggers sam serverless mapping",
            "store aggregate aggregates cqrs replay append projection projections",
        ),
        "load shedding": (
            "electricity power eskom",
            "server servers request requests traffic overload service queue",
        ),
    },
}

# preset -> single-word topics that alone do not say what a page is about.
# Measured 2026-12-28 on 905 pages (15 per word and 200 random ones), each
# judged from its text by a reader who saw no score. A word is here when asking
# for a second sign drops more off-goal pages than good ones (good/off:
# "integrations" 0/11, "monitoring" 1/10, "performance" 4/10, "transformers"
# 1/7, "sorting" 2/6, "redis" 1/4). "aws" 2/0, "asyncio" 1/0, "http" 4/3,
# "kafka" 2/0 and "postgresql" 2/2 cost as many good pages or more, so they are
# enough alone. A listed word counts in full only when another topic of the
# track, clear topics of other tracks or the page's stored meaning back it
# (``siteindex_score``).
VAGUE: dict[str, str] = {
    "system-design": "scalability, caching",
    "backend": "performance, caching, observability, opentelemetry, grpc, mongodb, "
    "redis, rest",
    "devops": "networking, monitoring, linux, docker, terraform, ci, cd",
    "ai-engineer": "transformers",
    "fde": "integrations, demos",
    "inference": "pytorch",
    "high-scale": "autoscaling",
    "cs-fundamentals": "processes, threads, scheduling, dns, ip, compilers",
    "behavioral": "ownership",
    "eng-blogs": "migration",
    "dsa": "algorithms, sorting",
}

# preset -> products whose name is also a folder of their own manuals
# ("/guide/en/elasticsearch/.../rollup-search-limitations"). In a link's
# address the name counts only in the page's own part: as topics they
# doubled the unread "goal" links of one search vendor (9,257 to 18,682,
# 2026-12-28), nearly all reference pages.
SHELF: dict[str, str] = {"backend": "elasticsearch", "system-design": "cassandra"}


def _stems(text: str) -> list[str]:
    return sorted(set(terms.words(text)))


def of(preset: str) -> dict[tuple[str, ...], dict[str, list[str]]]:
    """Topic stems -> {"not": stems, "with": stems} for one preset."""
    out: dict[tuple[str, ...], dict[str, list[str]]] = {}
    for topic, (other, own) in SENSES.get(preset, {}).items():
        ph = terms.phrases(topic)
        if ph:
            mine = set(ph[0])
            out[ph[0]] = {
                "not": _stems(other),
                "with": [w for w in _stems(own) if w not in mine],
            }
    return out


def vague(preset: str) -> frozenset[tuple[str, ...]]:
    """Stems of the preset's topics that need a second sign (``VAGUE``)."""
    return frozenset(terms.phrases(VAGUE.get(preset, "")))


def shelf(preset: str) -> frozenset[tuple[str, ...]]:
    """Stems of the preset's topics that are also manual folders (``SHELF``)."""
    return frozenset(terms.phrases(SHELF.get(preset, "")))


def fits(topic: dict[str, Any], bag: Collection[str]) -> bool:
    """False when ``bag`` (stems) reads as the topic word's other meaning:
    more of its other-meaning words than of its own."""
    other = sum(1 for w in topic.get("not") or () if w in bag)
    if not other:
        return True
    return sum(1 for w in topic.get("with") or () if w in bag) >= other
