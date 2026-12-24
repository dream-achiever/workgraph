# SPDX-License-Identifier: Apache-2.0
"""Only senior-level topics on your goal become a daily pack.

The daily pack serves one goal: offers for senior SDE, FDE and agentic-AI
roles. A concept that a model proposes, a fresh paper suggests or a missing
prerequisite names can still be off that goal ("Go: Hello World", "Machine
learning deep dive"). ``why_not`` says why such a concept is not a pack:

- a beginner topic (hello world, setup, "introduction to", syntax) is below a
  senior interview;
- a broad survey (deep dive, overview, crash course) cannot be
  taught in one day so that it stays learned;
- with goals set, the concept must name one of your goal topics, or share at
  least ``ROLE_WORDS`` words with the role's focus and curriculum.

Curriculum concepts are yours (``curriculum.toml``), so they are not judged
here; course chapters have their own check (``course_fit``). Local, no model.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from workgraph import report
from workgraph.agents.study.pack.course_fit import _BEGINNER
from workgraph.agents.study.siteindex import terms

# not "fundamentals": computer-science fundamentals are part of the goal
_SURVEY = re.compile(
    r"deep[\s-]*dive|\boverview\b|crash course|everything about|\blandscape\b", re.I
)

ROLE_WORDS = 2  # shared words with the role's focus + curriculum that make it fit
GOAL_MATCH = 0.6  # siteindex_terms.match score that counts as naming a goal topic

Fit = Callable[[object, str], str]  # (role, concept) -> "" when it fits, else why


def role_words(role: object) -> set[str]:
    text = " ".join(
        [str(getattr(role, "focus", "") or "")]
        + [str(c) for c in getattr(role, "concepts", ()) or ()]
    )
    return set(terms.words(text))


def why_not(
    concept: str, topics: Iterable[tuple[str, ...]], role: object = None
) -> str:
    """Empty when ``concept`` is a senior topic on your goal, else a reason."""
    if _BEGINNER.search(concept or ""):
        return "a beginner topic: below a senior interview"
    if _SURVEY.search(concept or ""):
        return "a broad survey: one day cannot teach it so that it stays learned"
    goal = [t for t in topics if t]
    if not goal:
        return ""
    bag = set(terms.words(concept))
    if any(terms.match(t, bag) >= GOAL_MATCH for t in goal):
        return ""
    if role is not None and len(bag & role_words(role)) >= ROLE_WORDS:
        return ""
    return "not one of your goal topics"


def for_run(paths: object, cfg: object, log: Callable[[str], None]) -> Fit:
    """The gate for this run: goal topics from the site-index goals, or only
    the beginner and survey rules when no goals are set."""
    from workgraph.agents.study.pack import course_fit
    from workgraph.agents.study.siteindex import frontier as siteindex_frontier

    topics: list[tuple[str, ...]] = []
    if getattr(cfg, "site_index", False):
        try:
            topics = course_fit.topics_of(siteindex_frontier.for_run(paths, cfg))
        except Exception as exc:  # the goal is optional for the daily pack
            report.exception("study", "for_run", exc)
            log(f"topic gate: goals not read ({type(exc).__name__}: {exc})")
    return lambda role, concept: why_not(concept, topics, role)
