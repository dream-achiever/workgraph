# SPDX-License-Identifier: Apache-2.0
"""Per-problem attempt history and what kind of mistake each failure was.

Rules only (no model): the verdict, the failing test case's shape and the
runtime error text decide the label, so the same data always gives the same
report and every label can be traced to a submission.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

FAIL = ("WA", "TLE", "MLE", "RE", "CE", "OLE")

# label -> (what it means, what to do about it)
LABELS: dict[str, tuple[str, str]] = {
    "edge-tiny": (
        "Empty or one-element input",
        "Before submitting, trace n=0, n=1 and an empty string by hand.",
    ),
    "edge-extreme": (
        "Values at the limits (overflow, INT_MIN/INT_MAX)",
        "Read the constraints; use long (or Python ints) for sums and products, "
        "and compute mid as lo + (hi - lo) / 2.",
    ),
    "edge-negative": (
        "Negative numbers",
        "Check every 'max starts at 0' or 'sum > 0' assumption against an "
        "all-negative input.",
    ),
    "large-wrong": (
        "Wrong only on a large input",
        "Usually overflow or an O(n^2) shortcut that drops cases; test with "
        "the largest values the constraints allow.",
    ),
    "logic": (
        "Wrong on an ordinary case",
        "The idea itself was off. Write the invariant (what is true after each "
        "step) before coding, and dry-run the failing case.",
    ),
    "too-slow": (
        "Time limit: right idea, wrong complexity",
        "From the constraints, find the allowed complexity first (n=1e5 means "
        "O(n log n) or better), then pick the pattern that fits.",
    ),
    "memory": (
        "Memory limit",
        "Cut a dimension from the DP table, or keep only the previous row.",
    ),
    "index": (
        "Index out of range",
        "Check loop bounds and i+1 / i-1 accesses at both ends of the array.",
    ),
    "null": (
        "Null / None access",
        "Check the empty tree, the end of a linked list, and missing map keys.",
    ),
    "recursion": (
        "Recursion too deep (stack overflow)",
        "Make the base case reachable; for deep inputs use an explicit stack.",
    ),
    "runtime": (
        "Other runtime error",
        "Read the error line; run the failing case locally.",
    ),
    "compile": (
        "Compile / syntax error",
        "Practise writing in your interview language without autocomplete.",
    ),
    "hidden-case": (
        "Passed the samples, failed a hidden test",
        "Edge cases or limits: list n=1, all-equal, sorted, reverse-sorted and "
        "maximum-size inputs before submitting.",
    ),
    "unknown": (
        "Failed; no test case recorded",
        "Open the submission on the site to see the failing case.",
    ),
}

_INT = re.compile(r"-?\d+")
_RUNTIME = (
    ("index", re.compile(r"index|out of (range|bounds)|IndexError|subscript", re.I)),
    ("null", re.compile(r"null|NoneType|nil|segmentation", re.I)),
    ("recursion", re.compile(r"recursion|StackOverflow|stack overflow", re.I)),
    ("edge-extreme", re.compile(r"overflow|signed integer", re.I)),
    ("memory", re.compile(r"OutOfMemory|bad_alloc|memory", re.I)),
)


@dataclass
class Problem:
    key: str  # "site:slug"
    site: str
    slug: str
    title: str
    subs: list[dict[str, Any]] = field(default_factory=list)  # oldest first

    @property
    def solved(self) -> bool:
        return any(s["status"] == "AC" for s in self.subs)

    @property
    def fails_before_ac(self) -> int:
        n = 0
        for s in self.subs:
            if s["status"] == "AC":
                return n
            if s["status"] in FAIL:
                n += 1
        return n

    @property
    def first_try(self) -> bool:
        return self.solved and self.fails_before_ac == 0

    @property
    def last_ts(self) -> int:
        return max((s["ts"] for s in self.subs), default=0)

    @property
    def solved_ts(self) -> int:
        return max((s["ts"] for s in self.subs if s["status"] == "AC"), default=0)

    def fix_minutes(self) -> float | None:
        """Minutes from the first failed submission to the first accepted one."""
        first_fail = next((s["ts"] for s in self.subs if s["status"] in FAIL), 0)
        first_ac = next((s["ts"] for s in self.subs if s["status"] == "AC"), 0)
        if not first_fail or not first_ac or first_ac < first_fail:
            return None
        return (first_ac - first_fail) / 60

    def failures(self) -> list[dict[str, Any]]:
        return [s for s in self.subs if s["status"] in FAIL]


def problems(subs: list[dict[str, Any]]) -> dict[str, Problem]:
    out: dict[str, Problem] = {}
    for s in sorted(subs, key=lambda r: (r["ts"], r["id"])):
        key = f"{s.get('site', 'leetcode')}:{s['slug']}"
        p = out.get(key)
        if p is None:
            p = out[key] = Problem(
                key, s.get("site", "leetcode"), s["slug"], s["title"]
            )
        p.subs.append(s)
    return out


def label(status: str, detail: dict[str, Any] | None) -> str:
    """One label for one failed submission."""
    detail = detail or {}
    if status == "TLE":
        return "too-slow"
    if status == "MLE":
        return "memory"
    if status == "CE":
        return "compile"
    if status == "RE":
        text = str(detail.get("runtime_error") or "")
        for name, rx in _RUNTIME:
            if rx.search(text):
                return name
        return "runtime"
    case = str(detail.get("testcase") or "")
    if not case:
        return "unknown"
    return _wa_shape(case, int(detail.get("testcase_len") or len(case)))


def _wa_shape(case: str, length: int) -> str:
    compact = re.sub(r"\s+", "", case)
    nums = [int(n) for n in _INT.findall(compact[:600]) if len(n) < 25]
    if any(abs(n) >= 10**9 for n in nums):
        return "edge-extreme"
    if _tiny(case):
        return "edge-tiny"
    if length > 1500:
        return "large-wrong"
    if nums and any(n < 0 for n in nums) and sum(n < 0 for n in nums) >= len(nums) / 2:
        return "edge-negative"
    return "logic"


_ONE = re.compile(r'\[[^,\[\]]*\]|"[^"]?"|\[\[\]\]')


def _tiny(case: str) -> bool:
    """A parameter (one line) that is empty or has one element, or a whole
    input that is a single 0, 1 or 2."""
    lines = [ln.strip() for ln in case.splitlines() if ln.strip()]
    if any(_ONE.fullmatch(ln) for ln in lines):
        return True
    return len(lines) == 1 and re.fullmatch(r"-?[012]", lines[0]) is not None


def summary(
    probs: dict[str, Problem], details: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Mistake labels (latest failure per problem), verdicts, habits."""
    labels: Counter[str] = Counter()
    examples: dict[str, list[str]] = {}
    verdicts: Counter[str] = Counter()
    for p in probs.values():
        fails = p.failures()
        for s in fails:
            verdicts[s["status"]] += 1
        if not fails:
            continue
        last = fails[-1]
        name = label(last["status"], details.get(f"{p.site}:{last['id']}"))
        if name == "unknown" and last.get("failed_test"):
            name = "logic" if int(last["failed_test"]) <= 2 else "hidden-case"
        labels[name] += 1
        examples.setdefault(name, []).append(p.key)
    solved = [p for p in probs.values() if p.solved]
    fixes = sorted(m for p in solved if (m := p.fix_minutes()) is not None)
    return {
        "labels": labels,
        "examples": {k: v[-3:] for k, v in examples.items()},
        "verdicts": verdicts,
        "first_try_rate": _rate(sum(p.first_try for p in solved), len(solved)),
        "trial_and_error": sum(p.fails_before_ac >= 3 for p in solved),
        "median_fix_min": round(fixes[len(fixes) // 2]) if fixes else None,
        "gave_up": sum(1 for p in probs.values() if not p.solved and p.failures()),
    }


def _rate(n: int, d: int) -> float:
    return round(n / d, 2) if d else 0.0
