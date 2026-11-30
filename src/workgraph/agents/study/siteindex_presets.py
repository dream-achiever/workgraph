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
        "database internals, B-trees, transactions and isolation, compilers, "
        "computer architecture, CPU caches",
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
        "data pipelines, demos, stakeholder communication",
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
        "spec driven development, engineering with LLMs",
        "kinds": ["blog", "post", "tutorial", "lesson", "course", "docs", "paper"],
        "targets": {"read": 2, "learn": 1},
        "half_life": 365,
        "signals": "copilot, AI tools, coding agents, AI assisted, agentic, "
        "prompt engineering, developer productivity",
        "weight": 0.6,
    },
    "eng-blogs": {
        "text": "engineering blog, architecture case study, postmortem, "
        "incident review, how we scaled, migration, lessons learned, "
        "behind the scenes, infrastructure at scale",
        "kinds": ["blog", "post", "paper"],
        "targets": {"read": 3},
        "half_life": 1460,
        "signals": "scale, architecture, production, reliability, postmortem",
        "weight": 0.6,
    },
    "career": {
        "text": "software engineer resume, job offer negotiation, compensation, "
        "levels and leveling, referrals, interview process, hiring process, "
        "mock interview, career growth",
        "kinds": ["blog", "post", "interview", "question", "cheatsheet", "lesson"],
        "targets": {"read": 2},
        "signals": "offer, negotiation, compensation, resume, career",
        "weight": 0.4,
    },
}

# extra words that name a preset in a goal's text
EXTRA_ALIASES = {
    "computer science": "cs-fundamentals",
    "cs fundamental": "cs-fundamentals",
    "operating system": "cs-fundamentals",
    "computer network": "cs-fundamentals",
    "behavioral": "behavioral",
    "behavioural": "behavioral",
    "star method": "behavioral",
    "fde": "fde",
    "forward deployed": "fde",
    "solutions engineer": "fde",
    "ai era": "ai-era",
    "ai assisted": "ai-era",
    "coding agent": "ai-era",
    "engineering blog": "eng-blogs",
    "case stud": "eng-blogs",
    "postmortem": "eng-blogs",
    "offer": "career",
    "negotiation": "career",
    "resume": "career",
    "software engineering": "backend",
    "sde": "backend",
    "ai engineering": "ai-engineer",
    "machine learning": "ai-engineer",
}
# a phrase that stands for several presets at once (a goal tree builds one
# track per preset)
GROUPS = {
    "interview prep": ("dsa", "system-design", "lld", "behavioral"),
    "interview preparation": ("dsa", "system-design", "lld", "behavioral"),
    "sde": ("dsa", "backend", "system-design"),
    "software engineering": ("backend", "system-design", "lld"),
    "product compan": ("dsa", "system-design", "behavioral"),
}


def meta(name: str) -> dict[str, Any]:
    """Targets, half-life, signals and weight of any preset."""
    m = EXTRA.get(name) or META.get(name) or {}
    return {
        "targets": dict(m.get("targets") or DEFAULT_TARGETS),
        "half_life": int(m.get("half_life") or 0),
        "signals": str(m.get("signals") or ""),
        "weight": float(m.get("weight") or 0.7),
    }
