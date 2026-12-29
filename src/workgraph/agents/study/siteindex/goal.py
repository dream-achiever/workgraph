# SPDX-License-Identifier: Apache-2.0
"""What the website index is for: the person's goals (ADR-0077 §39, goal crawl).

A goal is a set of weighted topic phrases plus the page kinds and level it
wants. Where goals come from, all merged:

- ``manual``: ``study site goal "senior backend system design"`` (or a
  ``--preset``), kept in ``siteindex/goals.json``; free text that names a
  preset or one of its aliases ("hld", "leetcode", "llm") brings that
  preset's topics in as synonyms;
- ``target``: the active interview target (``targets.py``): the curriculum
  concepts of its rounds' roles;
- ``roles``: only with ``site_goal_crawl = "on"`` and no other goal, the
  configured study roles' concepts;
- ``feedback``: titles of pages you mark useful for the goal
  (``study site mark``) add their words with a small weight. A mark of the
  random audit only measures: it pins its own page and teaches nothing.

``site_goal_crawl``: ``auto`` (default) uses the goal crawl only when a
manual or target goal exists, so an index without goals reads exactly as
before; ``on`` always; ``off`` never.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import presets as _presets
from workgraph.agents.study.siteindex import store, terms
from workgraph.agents.study.siteindex.common_words import COMMON, EVERYWHERE
from workgraph.state import write_text_atomic

MODES = ("auto", "on", "off")
LEVELS = ("", "foundation", "intermediate", "expert")
LEARN_KINDS = (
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
)
PRESETS: dict[str, dict[str, Any]] = {
    "system-design": {
        "text": "system design, distributed systems, scalability, caching, "
        "sharding, partitioning, replication, consistent hashing, load "
        "balancing, message queues, rate limiting, database indexing, CAP "
        "theorem, consensus, high availability, design docs, "
        "exponential backoff, circuit breaker, cascading failures, distributed "
        "locks, optimistic locking, pessimistic locking, fencing tokens, race "
        "conditions, two phase commit, change data capture, stream processing, "
        "batch processing, materialized views, read replicas, object storage, "
        "horizontal scaling, vertical scaling, stateless servers, high level "
        "design, mapreduce, lambda architecture, OLTP OLAP, latency throughput, "
        "event driven architecture, cassandra, CDN, WebSockets, service mesh, "
        "connection pooling",
        "kinds": [
            "course",
            "lesson",
            "tutorial",
            "blog",
            "post",
            "interview",
            "question",
            "cheatsheet",
            "roadmap",
        ],
    },
    "dsa": {
        "text": "data structures, algorithms, dynamic programming, graph "
        "algorithms, binary trees, binary search, sliding window, two pointers, "
        "heaps, recursion, backtracking, sorting, linked lists, leetcode",
        "kinds": [
            "problem",
            "problem-list",
            "course",
            "lesson",
            "tutorial",
            "cheatsheet",
            "interview",
            "question",
        ],
    },
    "lld": {
        "text": "low level design, object oriented design, design patterns, "
        "SOLID principles, UML class diagram, machine coding, clean code, "
        "decorator pattern, factory pattern, strategy pattern, observer pattern, "
        "singleton pattern",
        "kinds": [
            "course",
            "lesson",
            "tutorial",
            "blog",
            "post",
            "interview",
            "question",
            "cheatsheet",
        ],
    },
    "backend": {
        "text": "backend engineering, API design, REST, gRPC, SQL databases, "
        "transactions, concurrency, microservices, kafka, redis, caching, "
        "MongoDB, MySQL, PostgreSQL, Elasticsearch, observability, OpenTelemetry, "
        "performance, "
        "API authentication, API authorization, API pagination, hibernate, JPA, "
        "spring boot",
        "kinds": list(LEARN_KINDS),
    },
    "ai-engineer": {
        "text": "large language models, LLM, retrieval augmented generation, "
        "RAG, embeddings, vector database, prompt engineering, fine tuning, "
        "LLM evaluation, AI agents, transformers, LangChain, knowledge base, "
        "AI evals, LLM evals, LLM as a judge, eval set, LLM observability, "
        "LLM guardrails, LoRA",
        "kinds": list(LEARN_KINDS),
    },
    "frontend": {
        "text": "javascript, typescript, react, CSS, browser rendering, web "
        "performance, accessibility",
        "kinds": list(LEARN_KINDS),
    },
    "devops": {
        "text": "kubernetes, docker, terraform, CI/CD, linux, networking, "
        "monitoring, cloud infrastructure, AWS",
        "kinds": list(LEARN_KINDS),
    },
}
ALIASES = {
    "system design": "system-design",
    "hld": "system-design",
    "high level design": "system-design",
    "distributed system": "system-design",
    "dsa": "dsa",
    "leetcode": "dsa",
    "algorithm": "dsa",
    "data structure": "dsa",
    "lld": "lld",
    "low level design": "lld",
    "machine coding": "lld",
    "object oriented": "lld",
    "design pattern": "lld",
    "backend": "backend",
    "llm": "ai-engineer",
    "genai": "ai-engineer",
    "ai engineer": "ai-engineer",
    "rag": "ai-engineer",
    "frontend": "frontend",
    "react": "frontend",
    "devops": "devops",
    "kubernetes": "devops",
}
for _n, _p in _presets.EXTRA.items():  # more presets (siteindex_presets)
    PRESETS.setdefault(_n, {"text": _p["text"], "kinds": list(_p["kinds"])})
for _a, _n in _presets.EXTRA_ALIASES.items():
    ALIASES.setdefault(_a, _n)
_DOMAIN: set[str] = set()
# preset words too broad to make a topic of their own in a learned phrase
_VAGUE = frozenset(
    [
        "tool",
        "method",
        "guid",
        "case",
        "studi",
        "best",
        "practic",
        "interview",
        "question",
        "design",
        "system",
        "engin",
        "data",
        "model",
        "servic",
        "time",
        "level",
        "process",
        "first",
        "solution",
        "file",
    ]
)


def _domain() -> set[str]:
    """Stems of every preset's topics: the words that name a study topic."""
    if not _DOMAIN:
        for p in PRESETS.values():
            for ph in terms.phrases(p["text"]):
                _DOMAIN.update(ph)
    return _DOMAIN


_EXPERT = re.compile(
    r"\b(senior|staff|principal|advanced|expert|deep[- ]dive|sde-?[34])\b", re.I
)
_FOUNDATION = re.compile(r"\b(beginner|basics?|fundamentals?|intro|newbie)\b", re.I)
AUDIT = "audit"  # ``via`` of a mark made by the random audit
W_MANUAL, W_PRESET, W_TARGET, W_FOCUS, W_LEARNED = 1.0, 0.7, 0.8, 0.5, 0.4


@dataclass
class Goal:
    name: str
    source: str  # manual | target | roles | default
    text: str = ""
    topics: list[dict[str, Any]] = field(default_factory=list)  # label, stems, w
    kinds: list[str] = field(default_factory=list)
    level: str = ""
    exclude: list[str] = field(default_factory=list)  # stems
    useful: list[str] = field(default_factory=list)  # urls marked useful
    not_useful: list[str] = field(default_factory=list)
    # goal tree (siteindex_presets): the plan this track belongs to ("" a
    # plain goal), its weight, page-role targets per topic, page half-life
    plan: str = ""
    weight: float = 1.0
    targets: dict[str, int] = field(
        default_factory=lambda: dict(_presets.DEFAULT_TARGETS)
    )
    half_life: int = 0

    def learn(self, title: str) -> None:
        """Topics from the title of a page marked useful: only phrases that
        name a study topic and add to the goal's own. The whole title once
        became topics, site name and all: "Why They Happen and How to Fix
        Them" gave "they happen" and "fix them"; "Consistent Hashing | Interview
        Cake" gave "consistent hash interview cake" (2026-12-09)."""
        from workgraph.agents.study.siteindex.extract import own_title

        have = [set(t["stems"]) for t in self.topics]
        dom = _domain() - _VAGUE
        for p in terms.phrases(own_title(title)):
            ws = [w for w in p if len(w) > 1]  # "kernel's" -> kernel, s
            while ws and ws[0] not in dom:  # "create embeddings" -> "embeddings"
                ws.pop(0)
            while ws and ws[-1] not in dom:
                ws.pop()
            p = tuple(ws)
            if not p:
                continue  # no study word: "they happen", "methods & tools"
            if not set(p) & dom - EVERYWHERE or (len(p) == 1 and p[0] in COMMON):
                continue  # words of any page: "solution", "database file"
            inside = set().union(*(h for h in have if h <= set(p)))
            if not (set(p) - inside) & dom:
                continue  # "consistent hash" again; "kafka exactly once" stays
            self.add(" ".join(p), W_LEARNED)
            have.append(set(p))

    def add(self, text: str, weight: float, preset: str = "") -> None:
        """Topics of ``text``; a preset's topics get the words that tell their
        meaning from another one (``siteindex_senses``)."""
        from workgraph.agents.study.siteindex import senses

        sense = senses.of(preset) if preset else {}
        vague = senses.vague(preset) if preset else frozenset()
        shelf = senses.shelf(preset) if preset else frozenset()
        have = {tuple(t["stems"]): t for t in self.topics}
        for p in terms.phrases(text):
            t = have.get(p)
            if t is None:
                t = {"label": " ".join(p), "stems": list(p), "w": weight}
                self.topics.append(t)
                have[p] = t
            if p in sense and "not" not in t:
                t.update(sense[p])
            if p in vague:
                t["vague"] = True
            if p in shelf:
                t["shelf"] = True

    @property
    def version(self) -> str:
        """What a score depends on for every page: topics, kinds, level,
        excluded words. Marks on single pages are left out: ``marks`` scores
        just those pages again (ADR-0115)."""
        blob = json.dumps(
            [
                self.topics,
                self.kinds,
                self.level,
                self.exclude,
            ]
            + ([self.half_life] if self.half_life else []),
            sort_keys=True,
        )
        return hashlib.sha1(blob.encode()).hexdigest()[:12]

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "text": self.text,
            "kinds": self.kinds,
            "level": self.level,
            "version": self.version,
            "topics": [t["label"] for t in self.topics],
            "plan": self.plan,
            "weight": self.weight,
            "targets": self.targets,
            "half_life": self.half_life,
        }


def goals_path(paths: HubPaths) -> Path:
    return store.root(paths) / "goals.json"


def feedback_path(paths: HubPaths) -> Path:
    return store.root(paths) / "feedback.json"


def _read(p: Path) -> dict[str, Any]:
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(p: Path, data: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def level_of(text: str) -> str:
    if _EXPERT.search(text):
        return "expert"
    return "foundation" if _FOUNDATION.search(text) else ""


def presets_in(text: str) -> list[str]:
    low = " " + " ".join(terms.words(text)) + " "
    raw = " " + text.lower() + " "
    out = []
    for alias, name in ALIASES.items():
        a = " ".join(terms.words(alias))
        if (f" {a} " in low or f" {alias} " in raw) and name not in out:
            out.append(name)
    return out


def from_text(
    name: str,
    text: str,
    kinds: list[str] | None = None,
    level: str = "",
    exclude: list[str] | None = None,
    preset: str = "",
) -> Goal:
    """A manual goal from free text and/or a preset."""
    if preset and preset not in PRESETS:
        raise ValueError(f"unknown preset {preset!r} (one of {', '.join(PRESETS)})")
    if level not in LEVELS:
        raise ValueError(f"level must be one of {', '.join(x for x in LEVELS if x)}")
    bad = [k for k in kinds or [] if k not in store.KINDS]
    if bad:
        raise ValueError(
            f"unknown page kind {bad[0]!r} (one of {', '.join(store.KINDS)})"
        )
    g = Goal(name=name, source="manual", text=text.strip())
    g.add(text, W_MANUAL)
    for p in ([preset] if preset else []) + presets_in(text):
        g.add(PRESETS[p]["text"], W_MANUAL if p == preset else W_PRESET, preset=p)
        if not kinds and not g.kinds:
            g.kinds = list(PRESETS[p]["kinds"])
    if not g.topics:
        raise ValueError("the goal has no topic words; say what you want to learn")
    g.kinds = list(kinds or g.kinds or LEARN_KINDS)
    first = ([preset] if preset else []) + presets_in(text)
    if first:
        m = _presets.meta(first[0])
        g.targets, g.half_life = m["targets"], m["half_life"]
    g.level = level or level_of(text)
    g.exclude = sorted({w for x in exclude or [] for w in terms.words(x)})
    return g


def _manual(paths: HubPaths) -> list[Goal]:
    from workgraph.agents.study.siteindex import goaltree as tree

    out: list[Goal] = []
    for row in _read(goals_path(paths)).get("goals") or []:
        if row.get("tracks"):  # a goal tree: one goal per track
            out += tree.goals_of(row)
            continue
        try:
            out.append(
                from_text(
                    str(row["name"]),
                    str(row.get("text") or ""),
                    list(row.get("kinds") or []),
                    str(row.get("level") or ""),
                    list(row.get("exclude") or []),
                    str(row.get("preset") or ""),
                )
            )
        except (KeyError, ValueError):
            continue
    return out


def save(
    paths: HubPaths, goal: Goal, preset: str = "", exclude: list[str] | None = None
) -> None:
    data = _read(goals_path(paths))
    rows = [r for r in data.get("goals") or [] if r.get("name") != goal.name]
    rows.append(
        {
            "name": goal.name,
            "text": goal.text,
            "kinds": goal.kinds,
            "level": goal.level,
            "exclude": list(exclude or []),
            "preset": preset,
        }
    )
    _write(goals_path(paths), {"goals": rows})


def clear(paths: HubPaths, name: str = "") -> int:
    data = _read(goals_path(paths))
    rows = data.get("goals") or []
    keep = [r for r in rows if name and r.get("name") != name]
    _write(goals_path(paths), {"goals": keep})
    return len(rows) - len(keep)


def _roles_goal(
    paths: HubPaths, name: str, source: str, roles: list[str]
) -> Goal | None:
    from workgraph.agents.hub import curriculum

    try:
        known = curriculum.load_roles(paths)
    except (OSError, ValueError):
        return None
    g = Goal(name=name, source=source, kinds=list(LEARN_KINDS))
    for r in roles:
        role = known.get(r)
        if role is None:
            continue
        for c in role.concepts:
            g.add(c, W_TARGET)
        g.add(role.focus, W_FOCUS)
        g.level = g.level or level_of(role.title)
        g.text = (g.text + "; " if g.text else "") + role.title
    return g if g.topics else None


def _target(paths: HubPaths, today: dt.date) -> Goal | None:
    from workgraph.agents.study.core import upcall

    targets = upcall.module("workgraph.agents.study.pack.targets")

    try:
        t = targets.active(paths, today)
    except (OSError, ValueError):
        return None
    if t is None:
        return None
    roles = [targets.ROLE_OF[r] for r in t.rounds if r in targets.ROLE_OF]
    return (
        _roles_goal(paths, f"target:{t.company.lower()}", "target", roles)
        if roles
        else None
    )


def _fits_best(goals: list[Goal], title: str) -> list[Goal]:
    """The goal a page marked useful for any goal (``*``) belongs to: the one
    whose own topics its title names best, [] when it names none. A lone goal
    is always it."""
    from workgraph.agents.study.siteindex import score
    from workgraph.agents.study.siteindex.extract import own_title

    if len(goals) < 2:
        return list(goals)
    got = [(score.field_score(g, own_title(title))[0], g) for g in goals]
    top = max(s for s, _ in got)
    return [next(g for s, g in got if s == top)] if top > 0 else []


def _feedback(paths: HubPaths, goals: list[Goal]) -> None:
    """Your marks on the goals. A page useful for any goal (``*``) counts for,
    and teaches its words to, the goal it fits. It taught every goal before:
    the career and AI-era goals held "binary tree", "leetcode", "solution" and
    "file", so any page with such a word gained points in all 17 (2026-12-26).
    A page no goal's topics name stays useful everywhere and teaches none.
    A mark of the random audit (``via`` "audit") teaches none either: measuring
    the index must not change what it is measured against (ADR-0115)."""
    fb = _read(feedback_path(paths)).get("marks") or {}
    fits = {  # judged before any goal learns
        url: _fits_best(goals, str(row.get("title") or ""))
        for url, row in fb.items()
        if row.get("goal") == "*" and row.get("mark") == "useful"
    }
    for g in goals:
        for url, row in sorted(fb.items()):
            if row.get("goal") not in (g.name, "*"):
                continue
            if row.get("mark") == "useful":
                best = fits.get(url)
                if best and all(x is not g for x in best):
                    continue
                g.useful.append(url)
                if (best is None or best) and row.get("via") != AUDIT:
                    g.learn(str(row.get("title") or ""))
            elif row.get("mark") == "not-useful":
                g.not_useful.append(url)


def mark(
    paths: HubPaths,
    url: str,
    verdict: str,
    goal: str = "*",
    title: str = "",
    via: str = "",
) -> None:
    """``via``: where the mark came from (``AUDIT`` = a page the random audit
    picked: it counts toward fair per-site precision and teaches no topic;
    "" = by hand)."""
    if verdict not in ("useful", "not-useful", "clear"):
        raise ValueError("mark is useful, not-useful or clear")
    data = _read(feedback_path(paths))
    marks = data.setdefault("marks", {})
    if verdict == "clear":
        marks.pop(url, None)
    else:
        marks[url] = {"mark": verdict, "goal": goal, "title": title[:200]}
        if via:
            marks[url]["via"] = via
    _write(feedback_path(paths), data)


def active(
    paths: HubPaths,
    mode: str = "auto",
    roles: list[str] | None = None,
    today: dt.date | None = None,
) -> list[Goal]:
    """The goals the index crawls for now; [] means the classic crawl."""
    if mode not in MODES:
        raise ValueError(f"site_goal_crawl must be one of {', '.join(MODES)}")
    if mode == "off":
        return []
    today = today or clock.today()
    goals = _manual(paths)
    t = _target(paths, today)
    if t is not None:
        goals.append(t)
    if not goals and mode == "on":
        r = _roles_goal(paths, "study-roles", "roles", list(roles or []))
        if r is not None:
            goals.append(r)
    _feedback(paths, goals)
    return goals


SET_GOAL = 'workgraph agents study site goal "your goal" --tree'


MODE_ON = "workgraph agents study site goal --mode auto"


def goal_gap(
    paths: HubPaths,
    mode: str = "auto",
    roles: list[str] | None = None,
    today: dt.date | None = None,
) -> tuple[str, str]:
    """(problem, fix command) when websites are indexed but no goal steers
    the crawl, else ("", "").

    Without goals the index reads pages by a fixed word list: the goal
    crawl, coverage grid and gap planner stay idle, silently. ``status`` and
    the daily brief show this so that state is never invisible."""
    if not store.hosts(paths):
        return "", ""  # site index not in use: nothing to warn about
    if mode == "off":
        return (
            "goal crawl is off (site_goal_crawl = off): pages are picked by a "
            "fixed word list, not your goals",
            MODE_ON,
        )
    try:
        if active(paths, mode, roles, today):
            return "", ""
    except (OSError, ValueError):
        return "", ""
    return (
        "goal crawl idle: no goals set, so pages are picked by a fixed word list",
        SET_GOAL,
    )


def warning(
    paths: HubPaths,
    mode: str = "auto",
    roles: list[str] | None = None,
    today: dt.date | None = None,
) -> str:
    """``goal_gap`` as one line with its fix, or ""."""
    text, cmd = goal_gap(paths, mode, roles, today)
    return f"{text}; fix: {cmd}" if text else ""


# Bump when the scoring rules change (siteindex_score, _offtrack, _senses):
# every index is then scored again offline on its next crawl, like a goal change.
RULES = 14  # 3: siteindex_terms.COMPOUND ("fanout" -> "fan out"); 4: siteindex_promo;
# 5: siteindex_promo false positives (docs paths, articles that name a sale)
# 6: promo.preview_why (members-only previews: "Member-only story" + few words)
# 7: score.cap_listing (a tag page's meaning no longer lifts it over the cap)
# 9: score._TAXONOMY_DEEP (nested category and /tagged/ pages are lists); marks left
# the version, audit marks teach nothing (ADR-0115)
# 10: senses.VAGUE, siteindex_notlesson, _backed, quality.dated, "LLMs" = "LLM"
# 11: senses.VAGUE from judged pages, more headings that start a list of other posts
# 12: senses.SHELF (a product's manual folder in a link), previews.paid_end
# 13: score._essay, notlesson.reference and _DEAL, "CDN" and other missing topics
# 14: score._essay for lessons, numbered issues with a subject, promo.WORDS_PER_MIN,
# "prompt caching" and "NAT"


def version(goals: list[Goal]) -> str:
    return hashlib.sha1(
        ("|".join(g.name + g.version for g in goals) + f"|rules{RULES}").encode()
    ).hexdigest()[:12]
