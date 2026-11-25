# SPDX-License-Identifier: Apache-2.0
"""AtCoder through AtCoder Problems' public API (no sign-in needed).

AtCoder itself has no API; AtCoder Problems (kenkoooo.com) mirrors every
public submission and estimates each problem's difficulty. Its terms ask for
at least a second between requests and gzip, which :class:`Client` does.
AtCoder problems carry no topic tags, so they count in the snapshot, habits
and mistakes, not in the topic table.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.career.coding.net import Client, SiteError

API = "https://kenkoooo.com/atcoder"
STATUS = {
    "AC": "AC",
    "WA": "WA",
    "TLE": "TLE",
    "MLE": "MLE",
    "RE": "RE",
    "CE": "CE",
    "OLE": "OLE",
    "QLE": "OLE",
}
PAGE = 500  # the most one submissions call returns
GZIP = {"Accept-Encoding": "gzip"}


def difficulty(estimate: float | None) -> str:
    """AtCoder Problems' rating-like estimate as Easy / Medium / Hard."""
    if estimate is None:
        return ""
    return "Easy" if estimate < 800 else "Medium" if estimate < 1600 else "Hard"


class AtCoder:
    def __init__(self, client: Client, user: str) -> None:
        self.client = client
        self.user = user

    def _get(self, path: str) -> Any:
        return self.client.call(f"{API}/{path}", headers=GZIP)

    def _page(self, since: int) -> list[dict[str, Any]]:
        rows = self._get(
            f"atcoder-api/v3/user/submissions?user={self.user}&from_second={since}"
        )
        if not isinstance(rows, list):
            raise SiteError("atcoder: unexpected answer (not a list)")
        return rows

    def submissions(
        self, known: set[str], since: int = 0, max_pages: int = 200
    ) -> list[dict[str, Any]]:
        """Submissions from ``since`` (epoch seconds) on, oldest first."""
        out: list[dict[str, Any]] = []
        for _ in range(max_pages):
            rows = self._page(since)
            for r in rows:
                sid = str(r.get("id", ""))
                status = str(r.get("result") or "")
                if not sid or sid in known or status in ("WJ", "IE", ""):
                    continue  # known, being judged, or a judge error
                known.add(sid)
                out.append(
                    {
                        "id": sid,
                        "slug": str(r.get("problem_id") or ""),
                        "title": str(r.get("problem_id") or ""),
                        "status": STATUS.get(status, "OTHER"),
                        "lang": str(r.get("language") or ""),
                        "ts": int(r.get("epoch_second") or 0),
                        "runtime": f"{r.get('execution_time', '')} ms",
                        "contest": str(r.get("contest_id") or ""),
                    }
                )
            if len(rows) < PAGE:
                break
            since = max(int(r.get("epoch_second") or 0) for r in rows) + 1
        return out

    def catalog(self, slugs: set[str]) -> dict[str, Any]:
        """Title and difficulty of the problems you touched (``slugs``)."""
        if not slugs:
            return {}
        problems = self._get("resources/problems.json") or []
        models = self._get("resources/problem-models.json") or {}
        out: dict[str, Any] = {}
        for p in problems if isinstance(problems, list) else []:
            pid = str(p.get("id") or "")
            if pid not in slugs:
                continue
            est = (models.get(pid) or {}).get("difficulty")
            out[pid] = {
                "id": pid,
                "title": str(p.get("title") or p.get("name") or pid),
                "contest": str(p.get("contest_id") or ""),
                "difficulty": difficulty(est),
                "rating": None if est is None else round(float(est)),
                "tags": [],
                "ac_rate": 0.0,
                "paid": False,
                "status": None,
            }
        return out

    def latest_public(self, since: int) -> int:
        """Newest submission time after ``since``; 0 when there is none."""
        rows = self._page(since + 1)
        return max((int(r.get("epoch_second") or 0) for r in rows), default=0)
