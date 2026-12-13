# SPDX-License-Identifier: Apache-2.0
"""Pages written for another job, and salary pages: not study pages (§39.8).

Topic words alone let two kinds of page count for a track they do not serve.
Seen in the real coverage grid:

- **another role**: *Data Analyst Behavioral Interview Questions* filled the
  behavioural topic "STAR method" of a software engineer's goal, and *30 data
  science interview questions* the FDE topic "stakeholder communication";
- **pay**: *Airbnb Solutions Architecture Salary* (a salary table) filled the
  FDE topic "solution architecture";
- **vendor pages**: *Rootly incident management review 2026: pros, cons* and
  *Postmortem software security: SOC 2, GDPR guide* (a tool vendor's buyer
  guides) filled the blog topics "incident review" and "postmortem" (marked
  not useful, 2026-12-09).
- **release notes**: *Release: llm-mistral 0.16* (simonwillison.net, 19
  such pages) and *Svix Changelog February 2026* counted for the AI and
  backend tracks (random audit, 2026-12-13);
- **another language**: *Abstract Factory in Swift / Design Patterns*
  counted for LLD, though the goal studies Python and Java or Go.

``penalty`` gives a factor for a page's (or link's) own title and URL: a
title naming a role the goal does not name, or a salary page for a goal that
is not about pay, keeps ``OFF`` of its score. The goal's own words win: a
goal that says "data analyst" or "compensation" keeps those pages. Fixed
rules only (no model), so the same page always gets the same score.
"""

from __future__ import annotations

import re
import urllib.parse

from workgraph.agents.study.siteindex_goal import Goal

OFF = 0.4  # share of its score an off-track page keeps

# job titles a software engineering track does not prepare for (singular)
ROLES = (
    "data analyst", "business analyst", "data scientist", "data science",
    "product manager", "product management", "project manager",
    "program manager", "scrum master", "product owner", "ux designer",
    "ui designer", "ux researcher", "graphic designer", "marketing manager",
    "digital marketing", "recruiter", "accountant", "nurse", "teacher",
    "human resources", "customer service", "manual tester",
)  # fmt: skip
_ROLE = re.compile(
    r"\b(" + "|".join(r.replace(" ", r"[\s-]+") for r in ROLES) + r")s?\b", re.I
)
_PAY_TITLE = re.compile(
    r"\b(?:salar(?:y|ies)|compensation|pay scale|pay range|\bctc\b)\b", re.I
)
_PAY_URL = re.compile(r"/(?:salar(?:y|ies)|compensation|payscale)(?:/|$|-)", re.I)
_PAY_GOAL = re.compile(r"salar|compensation|negotiat|\bpay\b|\bctc\b", re.I)
# a product review, comparison or buyer's guide ("X review 2026: pros, cons",
# "best incident tools", "Datadog alternatives"), or a compliance checklist
_VENDOR = re.compile(
    r"\breview\s+20\d\d\b|\bpros\s*(?:,|and|&)\s*cons\b|\balternatives\b|"
    r"\b(?:best(?!\s+practices?)|top\s+\d+)\b.{0,40}"
    r"\b(?:tools|software(?!\s+(?:engineer|develop|design|architect))|platforms|vendors)\b|"
    r"\bpricing\b|\bsoc\s*2\b|\bgdpr\b|\bhipaa\b|\biso\s*27001\b",
    re.I,
)
# "Design a Parking Lot Pricing System" is an LLD problem, not a price list
_DESIGN_PROBLEM = re.compile(r"\bdesign\b", re.I)
_VENDOR_GOAL = re.compile(r"\bvendor|\bcomplian|\bpricing|\bgdpr|\bsoc 2", re.I)
# a package's release note or a product changelog ("Release: llm-mistral
# 0.16", "Svix Changelog February 2026"): a version list, not a lesson.
# "Release Management for Microservices" is an article (no colon after it).
_RELEASE = re.compile(
    r"^release:\s|^(?!.*\bannotated\b).*\brelease notes?\b|\bchange-?log\b", re.I
)
_RELEASE_GOAL = re.compile(r"release note|changelog", re.I)
# the same lesson for a language the goal does not study, as a catalogue's
# variant page: refactoring.guru/.../abstract-factory/swift/example,
# sourcemaking.com/design_patterns/decorator/php (random audit,
# 2026-12-13). Only the address decides: a title "Monitors in C#
# Concurrency" teaches a concept any language uses, so it stays. C++, Scala,
# Rust, Go, Java and Python are never listed (CUDA kernels, Spark, the goal).
_LANG_SEGMENT = {
    "swift": "swift", "php": "php", "ruby": "ruby", "kotlin": "kotlin",
    "dart": "dart", "perl": "perl", "objective-c": "objective-c",
    "delphi": "delphi", "elixir": "elixir", "haskell": "haskell",
    "csharp": "c#", "c-sharp": "c#", "c-sharp-dot-net": "c#",
    "typescript": "typescript", "javascript": "javascript",
}  # fmt: skip


def _other_language(words: str, path: str) -> str:
    segs = [s.lower() for s in path.split("/") if s]
    lang = next((_LANG_SEGMENT[s] for s in segs if s in _LANG_SEGMENT), "")
    if not lang:
        return ""
    known = re.search(r"(?<![\w#+])" + re.escape(lang) + r"(?![\w#+])", words)
    return "" if known else lang


def _goal_words(goal: Goal) -> str:
    labels = " ".join(str(t.get("label") or "") for t in goal.topics)
    return f"{goal.text} {labels}".lower()


def penalty(goal: Goal, title: str, url: str = "") -> tuple[float, str]:
    """(factor, reason): 1.0 and "" when the page is on track for ``goal``."""
    words = _goal_words(goal)
    m = _ROLE.search(title or "")
    if m:
        role = re.sub(r"[\s-]+", " ", m.group(1).lower())
        if role not in words:
            return OFF, f"written for another role: {role}"
    path = urllib.parse.urlsplit(url).path if url else ""
    if (_PAY_TITLE.search(title or "") or _PAY_URL.search(path)) and not (
        _PAY_GOAL.search(words)
    ):
        return OFF, "salary page"
    t = title or ""
    if (
        _VENDOR.search(t)
        and not _DESIGN_PROBLEM.search(t)
        and not _VENDOR_GOAL.search(words)
    ):
        return OFF, "vendor review or buyer's guide"
    if _RELEASE.search(t) and not _RELEASE_GOAL.search(words):
        return OFF, "release note or changelog"
    lang = _other_language(words, path)
    if lang:
        return OFF, f"written for another language: {lang}"
    return 1.0, ""
