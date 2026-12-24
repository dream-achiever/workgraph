# SPDX-License-Identifier: Apache-2.0
"""What the job asks for: read a target's job description (ADR-0077 §34).

A guess from the job title (``history_jobs.rounds_for``) misses what the
posting itself says: "LLM evaluation", "work on site with customers",
"design patterns", "on-call". ``study target jd COMPANY`` reads the posting
and lists the skills it names and the interview rounds they point to;
``--apply`` adds those rounds to the target.

Applicant-tracking sites publish postings as JSON, which is cleaner than
their pages: Lever, Ashby and Greenhouse are read through their
public posting APIs; any other URL is fetched as a page and stripped to
text. Only public hosts are fetched (``feeds.public_url``), nothing is sent
but the GET, and no model is involved.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, study_dir
from workgraph.state import write_text_atomic

Fetch = Callable[[str], bytes]
TEXT_CAP = 20000

# skill -> pattern in the posting; ``ROUND_OF`` says which round tests it
SKILLS: dict[str, str] = {
    "llm apps": r"\bllms?\b|large language model|genai|generative ai",
    "rag": r"\brag\b|retrieval[- ]augmented|vector (db|database|search)|embedding",
    "agents": r"\bagent(s|ic)?\b|tool[- ]use|function calling|\bmcp\b",
    "evals": r"\bevals?\b|evaluation (framework|harness|pipeline)|llm[- ]as[- ]a",
    "ml": r"machine learning|\bml\b|pytorch|fine[- ]tun",
    "customer-facing": r"customer[- ]facing|client[- ]facing|with customers|"
    r"forward[- ]deployed|on[- ]site|stakeholder",
    "distributed systems": r"distributed systems?|scalab|high[- ]throughput|"
    r"microservices|system design",
    "data pipelines": r"\bkafka\b|stream(ing)? processing|\betl\b|data pipelines?",
    "databases": r"\bsql\b|postgres|mysql|mongodb|\bnosql\b|data model",
    "oop and design patterns": r"object[- ]oriented|\boop\b|design patterns|"
    r"low[- ]level design|\bsolid\b|clean code",
    "algorithms": r"algorithms?|data structures|problem[- ]solving|competitive",
    "production ownership": r"on[- ]call|incident|production (systems|issues)|"
    r"\bsre\b|reliability|observability|debugg",
    "cloud": r"\baws\b|\bgcp\b|azure|kubernetes|\bk8s\b|terraform",
    "leadership": r"mentor|lead (a|the) team|technical leadership|ownership|"
    r"cross[- ]functional",
}
ROUND_OF: dict[str, str] = {
    "llm apps": "ai",
    "rag": "ai",
    "agents": "agentic",
    "evals": "ai",
    "ml": "ai",
    "customer-facing": "fde",
    "distributed systems": "hld",
    "data pipelines": "hld",
    "databases": "hld",
    "oop and design patterns": "lld",
    "algorithms": "dsa",
    "production ownership": "scenario",
    "cloud": "hld",
    "leadership": "behavioural",
}
MIN_HITS = 2  # a skill counts when the posting names it at least this often


def api_url(url: str) -> tuple[str, str]:
    """``(json api url, job id)`` for a known applicant-tracking page, else
    ``(url, "")`` to read the page itself."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower()
    segs = [s for s in p.path.split("/") if s]
    tail = {"apply", "application", "thanks", "success"}
    ids = [s for s in segs[1:] if s.lower() not in tail]
    if host.endswith("lever.co") and len(segs) >= 2 and ids:
        return f"https://api.lever.co/v0/postings/{segs[0]}/{ids[0]}", ids[0]
    if host.endswith("ashbyhq.com") and len(segs) >= 2 and ids:
        return f"https://api.ashbyhq.com/posting-api/job-board/{segs[0]}", ids[0]
    if host.endswith("greenhouse.io") and "jobs" in segs:
        i = segs.index("jobs")
        if i + 1 < len(segs) and segs[i + 1].isdigit():
            return (
                f"https://boards-api.greenhouse.io/v1/boards/{segs[0]}/jobs/"
                f"{segs[i + 1]}",
                segs[i + 1],
            )
    return url, ""


def _from_json(data: Any, job_id: str) -> str:
    from workgraph.agents.study.feeds import text_of

    if isinstance(data, dict) and isinstance(data.get("jobs"), list):  # Ashby board
        data = next(
            (j for j in data["jobs"] if str(j.get("id", "")) == job_id), {}
        ) or next((j for j in data["jobs"] if job_id in str(j.get("jobUrl", ""))), {})
    if not isinstance(data, dict):
        return ""
    parts = []
    for key in ("title", "text", "descriptionPlain", "description", "content",
                "descriptionHtml", "requirements", "benefits"):  # fmt: skip
        v = data.get(key)
        if isinstance(v, str):
            parts.append(text_of(v.replace("&lt;", "<").replace("&gt;", ">")))
    for block in data.get("lists") or []:  # Lever: requirement lists
        if isinstance(block, dict):
            parts.append(str(block.get("text", "")))
            parts.append(text_of(str(block.get("content", ""))))
    if isinstance(data.get("additionalPlain"), str):
        parts.append(data["additionalPlain"])
    return " ".join(p for p in parts if p).strip()


def posting_text(url: str, get: Fetch) -> str:
    """The posting's text (raises OSError/ValueError when it cannot be read)."""
    from workgraph.agents.study.feeds import public_url, text_of

    api, job_id = api_url(url)
    public_url(api)
    raw = get(api).decode("utf-8", "replace")
    if job_id:
        try:
            text = _from_json(json.loads(raw), job_id)
        except json.JSONDecodeError:
            text = text_of(raw)
    else:
        text = text_of(raw)
    if len(text) < 200:
        raise ValueError("posting text too short (sign-in wall or removed)")
    return text[:TEXT_CAP]


def skills(text: str) -> dict[str, int]:
    """Skill -> how often the posting names it (only skills named enough)."""
    low = text.lower()
    out = {s: len(re.findall(rx, low)) for s, rx in SKILLS.items()}
    return {s: n for s, n in sorted(out.items(), key=lambda x: -x[1]) if n >= MIN_HITS}


def rounds_from(found: dict[str, int], base: list[str]) -> list[str]:
    """``base`` rounds plus the rounds the posting's skills point to."""
    out = list(base)
    for s in found:
        r = ROUND_OF.get(s, "")
        if r and r not in out:
            out.append(r)
    if "behavioural" in out:  # always last: the loop usually ends with it
        out = [r for r in out if r != "behavioural"] + ["behavioural"]
    return out


def store_path(paths: HubPaths, company: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-") or "company"
    return study_dir(paths) / "targets-jd" / f"{slug}.json"


def save(paths: HubPaths, company: str, row: dict[str, Any]) -> Path:
    p = store_path(paths, company)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(row, indent=1, ensure_ascii=False) + "\n")
    return p


def load(paths: HubPaths, company: str) -> dict[str, Any]:
    return read_obj(store_path(paths, company))
