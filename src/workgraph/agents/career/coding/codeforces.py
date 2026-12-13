# SPDX-License-Identifier: Apache-2.0
"""Codeforces through its official public API (no sign-in needed)."""

from __future__ import annotations

from typing import Any

from workgraph.agents.career.coding.net import Client, SiteError

API = "https://codeforces.com/api"
STATUS = {
    "OK": "AC",
    "WRONG_ANSWER": "WA",
    "TIME_LIMIT_EXCEEDED": "TLE",
    "MEMORY_LIMIT_EXCEEDED": "MLE",
    "RUNTIME_ERROR": "RE",
    "COMPILATION_ERROR": "CE",
    "IDLENESS_LIMIT_EXCEEDED": "TLE",
}
# Codeforces tags in the shared (LeetCode-style) vocabulary, so one topic
# table covers both sites
TAGS = {
    "dp": "dynamic-programming",
    "binary search": "binary-search",
    "graphs": "graph",
    "dfs and similar": "depth-first-search",
    "trees": "tree",
    "strings": "string",
    "two pointers": "two-pointers",
    "sortings": "sorting",
    "number theory": "number-theory",
    "math": "math",
    "greedy": "greedy",
    "bitmasks": "bit-manipulation",
    "dsu": "union-find",
    "shortest paths": "shortest-path",
    "implementation": "simulation",
    "brute force": "enumeration",
    "combinatorics": "combinatorics",
    "hashing": "hash-function",
    "divide and conquer": "divide-and-conquer",
    "games": "game-theory",
    "geometry": "geometry",
    "probabilities": "probability-and-statistics",
    "data structures": "data-structures",
    "constructive algorithms": "constructive",
    "interactive": "interactive",
    "matrices": "matrix",
    "graph matchings": "graph",
}


def difficulty(rating: int | None) -> str:
    if not rating:
        return ""
    return "Easy" if rating <= 1200 else "Medium" if rating <= 1900 else "Hard"


class Codeforces:
    def __init__(self, client: Client, handle: str) -> None:
        self.client = client
        self.handle = handle

    def _get(self, method: str, query: str) -> Any:
        out = self.client.call(f"{API}/{method}?{query}")
        if not isinstance(out, dict) or out.get("status") != "OK":
            comment = out.get("comment") if isinstance(out, dict) else out
            raise SiteError(f"codeforces {method}: {comment}")
        return out.get("result")

    def submissions(
        self, known: set[str], count: int = 10000
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """``(new submissions, catalog of the problems in them)``."""
        rows = self._get("user.status", f"handle={self.handle}&from=1&count={count}")
        subs: list[dict[str, Any]] = []
        catalog: dict[str, Any] = {}
        for r in rows or []:
            p = r.get("problem") or {}
            slug = f"{p.get('contestId', '')}{p.get('index', '')}"
            if not slug:
                continue
            catalog.setdefault(
                slug,
                {
                    "id": slug,
                    "title": str(p.get("name") or slug),
                    "difficulty": difficulty(p.get("rating")),
                    "rating": p.get("rating"),
                    "tags": sorted(
                        {TAGS.get(t, t.replace(" ", "-")) for t in p.get("tags") or []}
                    ),
                    "ac_rate": 0.0,
                    "paid": False,
                    "status": None,
                },
            )
            sid = str(r.get("id", ""))
            if not sid or sid in known or r.get("verdict") in (None, "TESTING"):
                continue  # known, or still being judged
            subs.append(
                {
                    "id": sid,
                    "slug": slug,
                    "title": catalog[slug]["title"],
                    "status": STATUS.get(str(r["verdict"]), "OTHER"),
                    "lang": str(r.get("programmingLanguage") or ""),
                    "ts": int(r.get("creationTimeSeconds") or 0),
                    "runtime": f"{r.get('timeConsumedMillis', '')} ms",
                    "failed_test": (
                        (r.get("passedTestCount") or 0) + 1
                        if r["verdict"] != "OK"
                        else None
                    ),
                }
            )
        return subs, catalog

    def latest_public(self) -> int:
        rows = self._get("user.status", f"handle={self.handle}&from=1&count=1")
        return max(
            (int(r.get("creationTimeSeconds") or 0) for r in rows or []), default=0
        )

    def rating(self) -> dict[str, Any]:
        rows = self._get("user.rating", f"handle={self.handle}") or []
        last = rows[-1] if rows else {}
        return {"contests": len(rows), "rating": last.get("newRating", 0)}
