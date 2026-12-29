# SPDX-License-Identifier: Apache-2.0
"""Ready topic sets for website-index goals beyond the first seven (ADR-0077 §39.4).

Each preset is data: its topic text, the page kinds it wants, how much of
each page *role* one topic needs to count as covered (``targets``), how fast
its pages age (``half_life`` days; 0 = never), the words that point to it in
a job description (``signals``) and its default weight in a goal tree.

Page roles group page kinds the way a learner uses them:

- ``learn``: course, lesson, tutorial, docs, roadmap (explains it);
- ``read``: blog, post, paper (articles, case studies, write-ups);
- ``practice``: problem, problem-list, interview, question;
- ``recall``: cheatsheet;
- ``video``: video.
"""

from __future__ import annotations

from typing import Any

ROLES: dict[str, tuple[str, ...]] = {
    "learn": ("course", "lesson", "tutorial", "docs", "roadmap"),
    "read": ("blog", "post", "paper"),
    "practice": ("problem", "problem-list", "interview", "question"),
    "recall": ("cheatsheet",),
    "video": ("video",),
}
ROLE_OF = {k: r for r, ks in ROLES.items() for k in ks}
DEFAULT_TARGETS = {"learn": 1, "read": 1}

_ALL = [
    "course",
    "lesson",
    "tutorial",
    "blog",
    "post",
    "interview",
    "question",
    "cheatsheet",
    "roadmap",
    "problem-list",
    "problem",
    "docs",
    "paper",
]

# targets/half_life/signals/weight for the first seven presets (their text
# and kinds stay in ``siteindex_goal.PRESETS``)
META: dict[str, dict[str, Any]] = {
    "system-design": {
        "targets": {"learn": 1, "read": 1, "practice": 2, "recall": 1},
        "signals": "system design, distributed systems, scalability, "
        "high availability, microservices architecture",
        "weight": 1.0,
    },
    "dsa": {
        "targets": {"learn": 1, "practice": 3, "recall": 1},
        "signals": "data structures, algorithms, problem solving, leetcode, "
        "competitive programming",
        "weight": 1.0,
    },
    "lld": {
        "targets": {"learn": 1, "practice": 2},
        "signals": "object oriented design, design patterns, low level design, "
        "machine coding, clean code",
        "weight": 0.8,
        # SOLID or UML is practised by solving these (siteindex_pool)
        "practice_pool": "low level design, object oriented design, "
        "design patterns, machine coding",
        "katas": True,
    },
    "backend": {
        "targets": {"learn": 1, "read": 1},
        "signals": "backend, API, REST, gRPC, SQL, databases, microservices, "
        "kafka, redis, java, go, python, spring",
        "weight": 0.9,
    },
    "ai-engineer": {
        "targets": {"learn": 1, "read": 2},
        "half_life": 540,
        "signals": "LLM, large language models, RAG, retrieval, embeddings, "
        "vector database, generative AI, machine learning, agents, prompt",
        "weight": 0.9,
    },
    "frontend": {
        "targets": {"learn": 1, "read": 1},
        "signals": "react, typescript, javascript, frontend, CSS, browser",
        "weight": 0.6,
    },
    "devops": {
        "targets": {"learn": 1, "read": 1},
        "signals": "kubernetes, docker, terraform, CI/CD, cloud, AWS, GCP, "
        "infrastructure, SRE",
        "weight": 0.6,
    },
}

EXTRA: dict[str, dict[str, Any]] = {
    "cs-fundamentals": {
        "text": "operating systems, processes and threads, virtual memory, "
        "scheduling, file systems, computer networks, TCP/IP, DNS, HTTP, "
        "database internals, B-trees, write ahead log, write ahead logging, "
        "transactions and isolation, semaphores, deadlocks, compilers, "
        "computer architecture, CPU caches, page replacement, thread safety, "
        "memory leaks, NAT",
        "kinds": [
            "course",
            "lesson",
            "tutorial",
            "blog",
            "post",
            "cheatsheet",
            "interview",
            "question",
            "docs",
            "paper",
        ],
        "targets": {"learn": 1, "read": 1, "practice": 1},
        "signals": "computer science, operating systems, networking, compilers, "
        "database internals, CS fundamentals",
        "weight": 0.7,
    },
    "behavioral": {
        "text": "behavioral interview, STAR method, leadership principles, "
        "tell me about a time, conflict resolution, ownership, impact stories, "
        "hiring manager round, culture fit",
        "kinds": [
            "blog",
            "post",
            "interview",
            "question",
            "cheatsheet",
            "lesson",
            "tutorial",
            "course",
        ],
        "targets": {"read": 1, "practice": 2},
        "signals": "behavioral, leadership principles, communication, "
        "collaboration, ownership, stakeholders",
        "weight": 0.8,
    },
    "fde": {
        "text": "forward deployed engineer, customer facing engineering, "
        "solutions engineering, solutions architecture, technical discovery, "
        "integrations, rapid prototyping, deploying AI to customers, "
        "data pipelines, demos, stakeholder communication, webhooks, "
        "data integration, system integration",
        "kinds": list(_ALL),
        "targets": {"read": 2, "practice": 1},
        "half_life": 720,
        "signals": "forward deployed, customer facing, solutions engineer, "
        "solutions architect, client, deployment, field engineering, "
        "implementation, consulting",
        "weight": 0.7,
    },
    "ai-era": {
        "text": "AI assisted coding, coding agents, agentic workflows, "
        "AI pair programming, reviewing AI generated code, evaluating LLM "
        "tools, developer productivity with AI, model context protocol, "
        "spec driven development, engineering with LLMs, context engineering, "
        "agent skills, agent harness, agents md",
        "kinds": ["blog", "post", "tutorial", "lesson", "course", "docs", "paper"],
        "targets": {"read": 2, "learn": 1},
        "half_life": 365,
        "signals": "copilot, AI tools, coding agents, AI assisted, agentic, "
        "prompt engineering, developer productivity",
        "weight": 0.6,
    },
    "eng-blogs": {
        "text": "engineering blog, architecture case study, postmortem, "
        "incident review, outage, incident report, how we scaled, migration, "
        "lessons learned, incident response, "
        "behind the scenes, infrastructure at scale",
        "kinds": ["blog", "post", "paper"],
        "targets": {"read": 3},
        "half_life": 1460,
        "signals": "scale, architecture, production, reliability, postmortem",
        "weight": 0.6,
    },
    # Worked "design X" problems (HLD and LLD), not the concepts of
    # ``system-design`` / ``lld``. Topics avoid "system" and "design" as two of
    # three words: ``terms.match`` gives 2 of 3 words a part score, so
    # "design chat system" would match every system design page.
    # Worked "design X" problems (HLD and LLD), not the concepts of
    # ``system-design`` / ``lld``. Topics are split on commas and "and"
    # (``terms.phrases``). A 2-word topic needs both words, so a bare product
    # name gets "design" ("design whatsapp": a lone "whatsapp" matched a chat
    # group post). A 3-word topic matches on 2 words, so none has "system" and
    # "design" as two of three ("design chat system" = every design page).
    "system-design-cases": {
        "text": "system design case study, system design interview walkthrough, "
        "url shortener, news feed, chat system, design whatsapp, design uber, "
        "ride hailing, design youtube, design netflix, design dropbox, "
        "rate limiter, key value store, web crawler, notification service, "
        "search autocomplete, payment system, ticket booking, "
        "collaborative editing, distributed cache, unique id generator, "
        "proximity service, leaderboard, parking lot, elevator system, "
        "splitwise, vending machine, library management, snake ladder, "
        "chess game, machine coding round",
        "kinds": [
            "blog",
            "post",
            "interview",
            "question",
            "problem",
            "lesson",
            "tutorial",
            "course",
            "paper",
        ],
        "targets": {"read": 1, "practice": 1},
        "half_life": 1460,
        "signals": "system design interview, high level design, low level design, "
        "machine coding, architecture design",
        "weight": 0.9,
    },
    # Very high scale and very low latency: what keeps a system up at
    # billions of requests, beyond the concepts of ``system-design``.
    # Topics that are everyday words elsewhere (hot keys, circuit breaker,
    # load shedding) carry their meaning in ``siteindex_senses``.
    "high-scale": {
        "text": "tail latency, p99 latency, low latency, high throughput, "
        "billions of requests, hot partitions, hot keys, backpressure, "
        "load shedding, circuit breaker, multi region, geo replication, raft, "
        "paxos, leader election, quorum, CRDT, cache stampede, thundering herd, "
        "fan out on write, LSM tree, write amplification, idempotency, "
        "exactly once delivery, event sourcing, CQRS, autoscaling, "
        "capacity planning, graceful degradation, logical clocks, vector clocks, "
        "hybrid clock, flame graphs",
        "kinds": [
            "blog",
            "post",
            "paper",
            "lesson",
            "tutorial",
            "course",
            "docs",
            "interview",
            "question",
            "cheatsheet",
        ],
        "targets": {"learn": 1, "read": 2},
        "half_life": 1460,
        "signals": "high scale, low latency, high throughput, distributed systems, "
        "billions of users, requests per second, performance, reliability",
        "weight": 1.0,
    },
    # Serving models fast and cheap (inference engineer roles), not using
    # them (``ai-engineer``). Topics of 2 words need both, so "continuous
    # batching" never matches a page that only batches database writes.
    "inference": {
        "text": "LLM inference, inference engineering, model serving, "
        "inference optimization, KV cache, continuous batching, "
        "speculative decoding, quantization, paged attention, flash attention, "
        "vLLM, TensorRT, model parallelism, GPU utilization, "
        "time to first token, tokens per second, inference cost, "
        "inference engine, LLM serving, GPU memory, GPU scheduling, "
        "GPU architecture, cost per token, tensor parallelism, CUDA, "
        "GPU kernels, mixture of experts, PyTorch, prompt caching",
        "kinds": [
            "blog",
            "post",
            "paper",
            "course",
            "lesson",
            "tutorial",
            "docs",
            "interview",
            "question",
        ],
        "targets": {"learn": 1, "read": 2},
        "half_life": 540,
        "signals": "inference, model serving, vLLM, TensorRT, CUDA, GPU, "
        "quantization, KV cache, latency, throughput, tokens per second",
        "weight": 0.9,
    },
    # Languages at senior depth: runtime internals, concurrency and memory
    # models, query planning; never "hello world" syntax. Bare "go" is not a
    # topic (a common word): Golang and goroutines name it.
    "languages": {
        "text": "Python internals, Python GIL, asyncio, Java JVM, JVM garbage "
        "collection, Java concurrency, Golang, goroutines, Go channels, "
        "Rust ownership, borrow checker, Rust async, SQL query optimization, "
        "SQL window functions, query execution plan, database indexes",
        "kinds": [
            "blog",
            "post",
            "course",
            "lesson",
            "tutorial",
            "docs",
            "interview",
            "question",
            "cheatsheet",
        ],
        "signals": "python, java, jvm, golang, goroutine, rust, borrow checker, "
        "sql, query plan, concurrency, garbage collection",
        "weight": 0.8,
    },
    # Building agents (agentic AI roles): tools, memory, planning,
    # orchestration and their evaluation; ``ai-era`` is engineering *with*
    # coding agents.
    "agentic-ai": {
        "text": "agentic AI, AI agents, multi agent systems, tool calling, "
        "function calling, agent memory, agent planning, ReAct agents, "
        "agent orchestration, LangGraph, agent evaluation, agent guardrails, "
        "human in the loop, agent observability, model context protocol, "
        "prompt injection",
        "kinds": [
            "blog",
            "post",
            "paper",
            "course",
            "lesson",
            "tutorial",
            "docs",
            "interview",
            "question",
        ],
        "targets": {"learn": 1, "read": 2},
        "half_life": 365,
        "signals": "agentic, AI agents, multi agent, tool calling, function "
        "calling, LangGraph, orchestration, autonomous agents",
        "weight": 0.9,
    },
    "career": {
        "text": "software engineer resume, job offer negotiation, salary "
        "negotiation, compensation, "
        "job levels, leveling expectations, levels fyi, promotion process, ATS resume, "
        "resume bullets, referrals, interview process, hiring process, "
        "mock interview, career growth, career ladder, staff engineer, staff plus "
        "engineering, engineering promotion, promotion packet, brag document, "
        "technical leadership, influence without authority, mentoring engineers, "
        "switching jobs",
        "kinds": ["blog", "post", "interview", "question", "cheatsheet", "lesson"],
        "targets": {"read": 2},
        "signals": "offer, negotiation, compensation, resume, career, career growth, "
        "promotion, staff engineer, technical leadership, mentoring",
        # 0.4 until 2026-12-26: career growth (senior to staff/principal) became
        # a goal area of its own (goal v4, area 13), not only the job hunt
        "weight": 0.6,
    },
}

# extra words that name a preset in a goal's text
EXTRA_ALIASES = {
    "programming language": "languages",
    "languages": "languages",
    "golang": "languages",
    "rust": "languages",
    "jvm": "languages",
    "python": "languages",
    "java": "languages",
    "sql": "languages",
    # tools a goal names on their own map to the preset that holds them
    "kafka": "backend",
    "redis": "backend",
    "mongo": "backend",
    "mongodb": "backend",
    "mysql": "backend",
    "docker": "devops",
    "langchain": "ai-engineer",
    "knowledge base": "ai-engineer",
    "mcp": "agentic-ai",
    "mcps": "agentic-ai",
    # goal v4 words (FDE, AI platform): map to the preset that holds them
    "guardrail": "agentic-ai",
    "prompt injection": "agentic-ai",
    "transformer": "ai-engineer",
    "embeddings": "ai-engineer",
    "fine tuning": "ai-engineer",
    "vector database": "ai-engineer",
    "ml basics": "ai-engineer",
    "observability": "backend",
    "opentelemetry": "backend",
    "postgresql": "backend",
    "aws": "devops",
    "context engineering": "ai-era",
    "customer discovery": "fde",
    "demo": "fde",
    "integration": "fde",
    "design docs": "system-design",
    # aliases are compared as stems (``terms.words``): "studies" -> "study",
    # so a cut word like "stud" never matches
    "system design case study": "system-design-cases",
    "design case study": "system-design-cases",
    "hld case": "system-design-cases",
    "lld case": "system-design-cases",
    "design problem": "system-design-cases",
    "url shortener": "system-design-cases",
    "high scale": "high-scale",
    "low latency": "high-scale",
    "high throughput": "high-scale",
    "billions of": "high-scale",
    "computer science": "cs-fundamentals",
    "cs fundamental": "cs-fundamentals",
    "operating system": "cs-fundamentals",
    "computer network": "cs-fundamentals",
    "behavioral": "behavioral",
    "behavioural": "behavioral",
    "star method": "behavioral",
    "star format": "behavioral",
    "star story": "behavioral",
    "fde": "fde",
    "forward deployed": "fde",
    "solutions engineer": "fde",
    "ai era": "ai-era",
    "ai assisted": "ai-era",
    "coding agent": "ai-era",
    "engineering blog": "eng-blogs",
    "case study": "eng-blogs",
    "postmortem": "eng-blogs",
    "offer": "career",
    "negotiation": "career",
    "resume": "career",
    "career growth": "career",
    "career path": "career",
    "career ladder": "career",
    "technical leadership": "career",
    "influence without authority": "career",
    "brag document": "career",
    "promotion packet": "career",
    "mentoring": "career",
    "software engineering": "backend",
    "sde": "backend",
    "ai engineering": "ai-engineer",
    "machine learning": "ai-engineer",
    "inference engineering": "inference",
    "inference engineer": "inference",
    "llm inference": "inference",
    "model serving": "inference",
    "llm serving": "inference",
    "agentic ai": "agentic-ai",
    "agentic engineering": "agentic-ai",
    "ai agent": "agentic-ai",
    "multi agent": "agentic-ai",
    "oop": "lld",
    "solid principle": "lld",
}
# a phrase that stands for several presets at once (a goal tree builds one
# track per preset)
GROUPS = {
    "interview prep": (
        "dsa",
        "system-design",
        "lld",
        "system-design-cases",
        "behavioral",
    ),
    "interview preparation": (
        "dsa",
        "system-design",
        "lld",
        "system-design-cases",
        "behavioral",
    ),
    "sde": ("dsa", "backend", "system-design"),
    "software engineering": ("backend", "system-design", "lld"),
    "product compan": ("dsa", "system-design", "behavioral"),
    # an incident you handled is told as a STAR story; others' postmortems
    # (engineering blogs) are the material for it
    "prod incident": ("behavioral", "eng-blogs"),
    "production incident": ("behavioral", "eng-blogs"),
}


def meta(name: str) -> dict[str, Any]:
    """Targets, half-life, signals and weight of any preset."""
    m = EXTRA.get(name) or META.get(name) or {}
    return {
        "targets": dict(m.get("targets") or DEFAULT_TARGETS),
        "half_life": int(m.get("half_life") or 0),
        "signals": str(m.get("signals") or ""),
        "weight": float(m.get("weight") or 0.7),
        "practice_pool": str(m.get("practice_pool") or ""),
        "katas": bool(m.get("katas")),
    }
