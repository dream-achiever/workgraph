# SPDX-License-Identifier: Apache-2.0
"""LeetCode: your submissions, failing test cases and the problem catalog.

LeetCode has no public API. Its web pages call ``/graphql``; this module asks
the same questions with your browser's sign-in cookie, for your own data only,
one request a second. When LeetCode changes a query, the error names it.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Any

from workgraph.agents.career.coding.net import Client, SiteError

HOST = "leetcode.com"
STATUS = {
    "Accepted": "AC",
    "Wrong Answer": "WA",
    "Time Limit Exceeded": "TLE",
    "Memory Limit Exceeded": "MLE",
    "Runtime Error": "RE",
    "Compile Error": "CE",
    "Output Limit Exceeded": "OLE",
}
CODE_LIMIT = 6000  # characters of code kept per submission
STATEMENT_LIMIT = 1500
PAGE = 20  # the most submissionList returns per page
CATALOG_PAGE = 100

Q_WHOAMI = "{ userStatus { username isSignedIn isPremium } }"
Q_SUBMISSIONS = """query($offset:Int!,$limit:Int!){ submissionList(offset:$offset,
 limit:$limit){ hasNext submissions{ id title titleSlug statusDisplay lang
 timestamp runtime memory } } }"""
Q_DETAILS = """query($id:Int!){ submissionDetails(submissionId:$id){
 runtimePercentile memoryPercentile lastTestcase codeOutput expectedOutput
 runtimeError compileError totalCorrect totalTestcases } }"""
Q_CODE = """query($id:Int!){ submissionDetails(submissionId:$id){
 code lang { name } question { titleSlug content } } }"""
Q_CATALOG = """query($skip:Int,$limit:Int){ questionList(categorySlug:"",
 limit:$limit, skip:$skip, filters:{}){ totalNum data { questionFrontendId
 title titleSlug difficulty acRate isPaidOnly status topicTags{ slug } } } }"""
Q_CONTEST = """query($u:String!){ userContestRanking(username:$u){
 attendedContestsCount rating topPercentage } }"""
Q_RECENT = """query($u:String!){ recentAcSubmissionList(username:$u, limit:1){
 id timestamp } }"""


def status_code(display: str) -> str:
    return STATUS.get(display, "OTHER")


class LeetCode:
    def __init__(
        self,
        client: Client,
        cookies: dict[str, str] | None = None,
        host: str = HOST,
    ) -> None:
        self.client = client
        self.cookies = cookies or {}
        self.url = f"https://{host}/graphql"
        self.referer = f"https://{host}/"

    def gql(
        self, query: str, variables: dict[str, Any] | None = None, auth: bool = True
    ) -> dict[str, Any]:
        headers = {"Referer": self.referer}
        if auth and self.cookies:
            headers["Cookie"] = "; ".join(
                f"{k}={v}" for k, v in sorted(self.cookies.items())
            )
            headers["x-csrftoken"] = self.cookies.get("csrftoken", "")
        out = self.client.call(
            self.url, {"query": query, "variables": variables or {}}, headers
        )
        if not isinstance(out, dict):
            raise SiteError("leetcode: unexpected answer (not JSON object)")
        if out.get("errors") and not out.get("data"):
            msg = "; ".join(str(e.get("message", e)) for e in out["errors"][:2])
            raise SiteError(
                f"leetcode: query refused ({msg}); LeetCode may have changed its API"
            )
        data = out.get("data")
        return data if isinstance(data, dict) else {}

    def whoami(self) -> tuple[str, bool]:
        """``(username, premium)``; raises when the cookie is not signed in."""
        st = self.gql(Q_WHOAMI).get("userStatus") or {}
        if not st.get("isSignedIn") or not st.get("username"):
            raise SiteError(
                "leetcode: not signed in. Sign in to leetcode.com in your browser "
                "(the profile in `career coding config --profile`), then sync"
            )
        return str(st["username"]), bool(st.get("isPremium"))

    def submissions(
        self,
        known: set[str],
        log: Callable[[str], None] = lambda m: None,
        max_pages: int = 2000,
    ) -> list[dict[str, Any]]:
        """New submissions, newest first, until one already ``known``."""
        out: list[dict[str, Any]] = []
        for page in range(max_pages):
            got = self.gql(Q_SUBMISSIONS, {"offset": page * PAGE, "limit": PAGE})
            block = got.get("submissionList") or {}
            rows = block.get("submissions") or []
            for row in rows:
                sid = str(row.get("id", ""))
                if not sid:
                    continue
                if sid in known:
                    return out
                out.append(normalise(row))
            if page and page % 10 == 0:
                log(f"leetcode: {len(out)} new submissions so far")
            if not block.get("hasNext") or not rows:
                break
        return out

    def details(self, sid: str) -> dict[str, Any]:
        d = self.gql(Q_DETAILS, {"id": int(sid)}).get("submissionDetails") or {}
        return {
            "testcase": _clip(d.get("lastTestcase")),
            "expected": _clip(d.get("expectedOutput")),
            "output": _clip(d.get("codeOutput")),
            "runtime_error": _clip(d.get("runtimeError")),
            "compile_error": _clip(d.get("compileError")),
            "passed": d.get("totalCorrect"),
            "total": d.get("totalTestcases"),
            "runtime_pct": d.get("runtimePercentile"),
            "memory_pct": d.get("memoryPercentile"),
            "testcase_len": len(str(d.get("lastTestcase") or "")),
        }

    def code(self, sid: str) -> dict[str, str]:
        """Your code of one submission and the problem statement (plain text)."""
        d = self.gql(Q_CODE, {"id": int(sid)}).get("submissionDetails") or {}
        q = d.get("question") or {}
        return {
            "code": _clip(d.get("code"), CODE_LIMIT),
            "lang": str((d.get("lang") or {}).get("name") or ""),
            "statement": plain_text(str(q.get("content") or ""))[:STATEMENT_LIMIT],
        }

    def catalog(self, log: Callable[[str], None] = lambda m: None) -> dict[str, Any]:
        """Every problem: difficulty, tags, acceptance and your status on it."""
        out: dict[str, Any] = {}
        skip, total = 0, None
        while total is None or skip < total:
            got = self.gql(Q_CATALOG, {"skip": skip, "limit": CATALOG_PAGE})
            block = got.get("questionList") or {}
            total = int(block.get("totalNum") or 0)
            rows = block.get("data") or []
            if not rows:
                break
            for q in rows:
                out[str(q["titleSlug"])] = {
                    "id": str(q.get("questionFrontendId") or ""),
                    "title": str(q.get("title") or q["titleSlug"]),
                    "difficulty": str(q.get("difficulty") or ""),
                    "tags": [t["slug"] for t in q.get("topicTags") or []],
                    "ac_rate": round(float(q.get("acRate") or 0), 1),
                    "paid": bool(q.get("isPaidOnly")),
                    # "ac" solved, "notac" tried and not solved, None untouched
                    "status": q.get("status"),
                }
            skip += len(rows)
            if skip % 1000 < CATALOG_PAGE:
                log(f"leetcode: catalog {skip}/{total}")
        return out

    def contest(self, username: str) -> dict[str, Any]:
        r = self.gql(Q_CONTEST, {"u": username}).get("userContestRanking") or {}
        return {
            "contests": int(r.get("attendedContestsCount") or 0),
            "rating": round(float(r.get("rating") or 0)),
            "top_pct": r.get("topPercentage"),
        }

    def latest_public(self, username: str) -> int:
        """Newest accepted submission time, from the public profile: no
        cookie, no Keychain. 0 when there is none."""
        rows = (
            self.gql(Q_RECENT, {"u": username}, auth=False).get(
                "recentAcSubmissionList"
            )
            or []
        )
        return max((int(r.get("timestamp") or 0) for r in rows), default=0)


def normalise(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "slug": str(row.get("titleSlug") or ""),
        "title": str(row.get("title") or row.get("titleSlug") or ""),
        "status": status_code(str(row.get("statusDisplay") or "")),
        "lang": str(row.get("lang") or ""),
        "ts": int(row.get("timestamp") or 0),
        "runtime": str(row.get("runtime") or ""),
    }


def _clip(value: Any, limit: int = 600) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + f"... ({len(text)} chars)"


def plain_text(markup: str) -> str:
    """A problem statement's HTML as plain text (tags dropped, entities read)."""
    text = re.sub(r"<(br|/p|/li|/pre)[^>]*>", "\n", markup, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return re.sub(r"\n\s*\n+", "\n", text).strip()
