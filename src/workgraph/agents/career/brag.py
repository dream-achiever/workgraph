# SPDX-License-Identifier: Apache-2.0
"""Brag log (plan v5 G6, ADR-0081): daily work evidence, confirmed by hand.

A daily job reads what the developer already produced, with no model:

* their own commits in their repos (``git log --author``),
* work items they closed (``agents work``),
* learn decisions they made (``agents learn``),
* RCA reports they wrote (Markdown files in ``rca_dirs``).

The writer model turns that evidence into 0-3 **draft** entries in STAR shape
(situation, task, action, result) with tags. Every entry cites the evidence
it came from; a number in an entry that appears in no evidence text is
flagged (``unsourced``), never trusted. Without a model, each piece of
evidence becomes a plain draft with an empty result.

Only ``confirmed`` entries are used later (résumé, behavioural mocks, skill
map). The developer confirms, edits or drops each draft
(``career brag review``). Entries never leave the Mac.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import store
from workgraph.agents.context import HubPaths

TAGS = (
    "leadership",
    "incident",
    "design",
    "mentoring",
    "cost",
    "performance",
    "reliability",
    "delivery",
    "quality",
    "automation",
    "collaboration",
)
FIELDS = ("title", "situation", "task", "action", "result", "number")
STATUSES = ("draft", "confirmed", "dropped")
MAX_EVIDENCE = 40  # pieces offered to the model per run
MAX_LOOKBACK_DAYS = 14
MAX_TEXT = 400
_NUM = re.compile(r"\d+(?:[.,]\d+)?")

Chat = Callable[[str, str, str, int], str]


@dataclass(frozen=True)
class Evidence:
    id: str  # stable: the same commit or item gives the same id
    kind: str  # commit | work | learn | rca
    text: str
    link: str
    at: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def brag_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "brag.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(brag_path(paths))
    if not isinstance(data.get("entries"), list):
        data["entries"] = []
    if not isinstance(data.get("seen"), list):
        data["seen"] = []
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    store.write_obj(brag_path(paths), data)


def _short(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------- evidence


def own_commits(
    repos: list[Path], authors: list[str], since: dt.datetime
) -> list[Evidence]:
    """The developer's own non-merge commits since ``since`` in ``repos``."""
    if not authors:
        return []
    out: list[Evidence] = []
    for repo in repos:
        if not (repo / ".git").exists():
            continue
        argv = [
            "git",
            "-C",
            str(repo),
            "log",
            "--no-merges",
            f"--since={since.isoformat(timespec='seconds')}",
            "--format=%H%x1f%s%x1f%b%x1f%aI%x1e",
            *(f"--author={re.escape(a)}" for a in authors),
        ]
        try:
            done = subprocess.run(
                argv, capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for record in done.stdout.split("\x1e"):
            parts = record.strip("\n").split("\x1f")
            if len(parts) < 4 or not parts[0].strip():
                continue
            sha, subject, body, at = (p.strip() for p in parts[:4])
            text = subject + (f" — {body}" if body else "")
            out.append(
                Evidence(
                    f"commit:{repo.name}:{sha[:12]}",
                    "commit",
                    _short(f"{repo.name}: {text}"),
                    f"{repo}@{sha[:12]}",
                    at,
                )
            )
    return out


def closed_work(paths: HubPaths, since: dt.datetime) -> list[Evidence]:
    """Work items (``agents work``) marked done since ``since``."""
    from workgraph.agents import worklog

    try:
        items = worklog._all_items(paths, None, include_done=True)
    except (OSError, ValueError):
        return []
    out: list[Evidence] = []
    for item in items:
        if item.get("status") != "done":
            continue
        stamp = str(item.get("updated") or "")
        if not _after(stamp, since):
            continue
        done = [worklog._text(d) for d in item.get("done") or []][-3:]
        text = str(item.get("title") or "") + (
            f" — done: {'; '.join(done)}" if done else ""
        )
        out.append(
            Evidence(
                f"work:{item.get('id')}",
                "work",
                _short(text),
                f"workgraph agents work show {item.get('id')}",
                stamp,
            )
        )
    return out


def learn_decisions(paths: HubPaths, since: dt.datetime) -> list[Evidence]:
    """Tooling commits the developer decided into the product plan."""
    try:
        from workgraph.agents.hub import learn_ledger as ledger
    except ImportError:  # pragma: no cover - always shipped
        return []
    try:
        rows = ledger.rows(ledger.load(paths))
    except (OSError, ValueError):
        return []
    out: list[Evidence] = []
    for row in rows:
        if row.get("status") not in ("adopted", "planned"):
            continue
        stamp = str(row.get("decided_at") or "")
        if not _after(stamp, since):
            continue
        out.append(
            Evidence(
                f"learn:{str(row.get('sha'))[:12]}",
                "learn",
                _short(
                    f"turned a daily fix into product item {row.get('item')}: "
                    f"{row.get('subject', '')}"
                ),
                f"learn {row.get('source')}@{str(row.get('sha'))[:12]}",
                stamp,
            )
        )
    return out


def rca_reports(dirs: list[Path], since: dt.datetime) -> list[Evidence]:
    """Markdown RCA reports written or changed since ``since``."""
    out: list[Evidence] = []
    for folder in dirs:
        if not folder.is_dir():
            continue
        for f in sorted(folder.rglob("*.md")):
            try:
                mtime = clock.local_at(f.stat().st_mtime)
                head = f.read_text(encoding="utf-8", errors="replace")[:1500]
            except OSError:
                continue
            if mtime < since.replace(tzinfo=None):
                continue
            title = next(
                (ln.lstrip("# ").strip() for ln in head.splitlines() if ln.strip()),
                f.stem,
            )
            out.append(
                Evidence(
                    f"rca:{store.short_id(str(f))}",
                    "rca",
                    _short(f"RCA: {title} — {head}"),
                    str(f),
                    mtime.isoformat(timespec="seconds"),
                )
            )
    return out


def _after(stamp: str, since: dt.datetime) -> bool:
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if moment.tzinfo and not since.tzinfo:
        moment = moment.astimezone().replace(tzinfo=None)
    elif since.tzinfo and not moment.tzinfo:
        moment = moment.astimezone()
    return moment >= since


def gather(
    paths: HubPaths,
    repos: list[Path],
    authors: list[str],
    rca_dirs: list[Path],
    since: dt.datetime,
) -> list[Evidence]:
    """All evidence since ``since``: closed work and RCAs first (fewer, larger),
    then learn decisions, then commits; newest first inside each kind."""
    groups = [
        closed_work(paths, since),
        rca_reports(rca_dirs, since),
        learn_decisions(paths, since),
        own_commits(repos, authors, since),
    ]
    out: list[Evidence] = []
    for g in groups:
        out += sorted(g, key=lambda e: e.at, reverse=True)
    return out


# ------------------------------------------------------------------ drafts

DRAFT = """Below is evidence of one engineer's recent work, each line with an id.

{evidence}

Write at most {n} brag-log entries for their career record: the work a hiring
manager would care about (impact, ownership, hard problems, helping others).
Merge related lines into one entry. Skip routine noise (typos, version bumps).
Use only facts in the evidence: never invent numbers, names or outcomes. If
the result is not in the evidence, leave "result" empty.

Reply with one JSON object only:
{{"entries": [{{"title": "short headline",
  "situation": "context", "task": "what they had to do",
  "action": "what THEY did", "result": "outcome from the evidence or empty",
  "number": "one number from the evidence that shows impact, or empty",
  "tags": [one or more of: {tags}],
  "evidence": ["E1", "E3"]}}]}}
An empty list is fine when nothing stands out.
"""

DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    **{k: {"type": "string"} for k in FIELDS},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
                "required": [*FIELDS, "tags", "evidence"],
            },
        }
    },
    "required": ["entries"],
}


def numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUM.findall(text)}


def unsourced(entry: dict[str, Any], cited: list[Evidence]) -> list[str]:
    """Numbers the entry states that no cited evidence contains."""
    known: set[str] = set()
    for e in cited:
        known |= numbers(e.text)
    said = set()
    for key in FIELDS:
        said |= numbers(str(entry.get(key) or ""))
    return sorted(said - known)


def _clean_entry(
    raw: dict[str, Any], by_label: dict[str, Evidence], origin: str
) -> dict[str, Any] | None:
    labels = [str(x).strip() for x in raw.get("evidence") or []]
    cited = [by_label[x] for x in labels if x in by_label]
    if not cited:
        return None  # an entry with no evidence is a guess: dropped
    entry: dict[str, Any] = {k: _short(str(raw.get(k) or ""), 600) for k in FIELDS}
    if not entry["title"] or not entry["action"]:
        return None
    entry["tags"] = sorted({str(t).lower() for t in raw.get("tags") or []} & set(TAGS))
    entry["evidence"] = [e.to_json() for e in cited]
    entry["unsourced"] = unsourced(entry, cited)
    entry["origin"] = origin
    return entry


def draft_with_model(
    chat: Chat, model: str, evidence: list[Evidence], n: int
) -> list[dict[str, Any]]:
    from workgraph.agents.hub.llm import _json_call

    if not evidence or n <= 0:
        return []
    by_label = {f"E{i}": e for i, e in enumerate(evidence, 1)}
    listing = "\n".join(f"{k} [{e.kind}] {e.text}" for k, e in by_label.items())
    data = _json_call(
        chat,
        model,
        "You write accurate, modest career records from evidence only.",
        DRAFT.format(evidence=listing, n=n, tags=", ".join(TAGS)),
        1800,
        DRAFT_SCHEMA,
    )
    raw = data.get("entries")
    if not isinstance(raw, list):
        raw = []
    out = []
    for r in raw:
        if isinstance(r, dict):
            entry = _clean_entry(r, by_label, f"model:{model}")
            if entry:
                out.append(entry)
    return out[:n]


_KIND_TAG = {"rca": ["incident"], "learn": ["automation"]}


def draft_plain(evidence: list[Evidence], n: int) -> list[dict[str, Any]]:
    """No model: the first ``n`` pieces of evidence, one plain draft each."""
    out = []
    for e in evidence[: max(0, n)]:
        out.append(
            {
                "title": _short(e.text, 120),
                "situation": "",
                "task": "",
                "action": e.text,
                "result": "",
                "number": "",
                "tags": _KIND_TAG.get(e.kind, []),
                "evidence": [e.to_json()],
                "unsourced": [],
                "origin": "rule",
            }
        )
    return out


def _add(data: dict[str, Any], entry: dict[str, Any], status: str, now: str) -> str:
    eid = store.short_id(
        entry.get("title", ""), *(e["id"] for e in entry.get("evidence", [])), now
    )
    taken = {e.get("id") for e in data["entries"]}
    while eid in taken:
        eid = store.short_id(eid, "again")
    data["entries"].append({"id": eid, "status": status, "created": now, **entry})
    return eid


@dataclass
class Collected:
    evidence: int
    new: int
    drafted: list[str]
    since: str
    model: str


def collect(
    paths: HubPaths,
    repos: list[Path],
    authors: list[str],
    rca_dirs: list[Path],
    *,
    now: dt.datetime,
    n: int,
    since: dt.datetime | None = None,
    model: tuple[Chat, str] | None = None,
) -> Collected:
    """Draft up to ``n`` entries from evidence not offered before."""
    data = load(paths)
    if since is None:
        last = str(data.get("last_collect") or "")
        try:
            since = dt.datetime.fromisoformat(last)
        except ValueError:
            since = now - dt.timedelta(days=1)
    since = max(since, now - dt.timedelta(days=MAX_LOOKBACK_DAYS))
    seen = set(data["seen"])
    found = gather(paths, repos, authors, rca_dirs, since)
    fresh = [e for e in found if e.id not in seen][:MAX_EVIDENCE]
    origin = ""
    if model is not None and fresh:
        chat, name = model
        drafts = draft_with_model(chat, name, fresh, n)
        origin = name
    else:
        drafts = draft_plain(fresh, n)
        origin = "rule"
    stamp = store.now_iso(now)
    ids = [_add(data, d, "draft", stamp) for d in drafts]
    data["seen"] = sorted(seen | {e.id for e in fresh})[-5000:]
    data["last_collect"] = stamp
    save(paths, data)
    return Collected(len(found), len(fresh), ids, since.isoformat(), origin)


# ---------------------------------------------------------------- decisions


def find(data: dict[str, Any], ref: str) -> dict[str, Any]:
    hits: list[dict[str, Any]] = [
        e for e in data["entries"] if str(e.get("id", "")).startswith(ref)
    ]
    if not ref or not hits:
        raise ValueError(f"no brag entry {ref!r}")
    if len(hits) > 1:
        raise ValueError(f"{ref!r} matches {len(hits)} entries; give more of the id")
    return hits[0]


def entries(data: dict[str, Any], status: str | None = None) -> list[dict[str, Any]]:
    return [e for e in data["entries"] if status in (None, e.get("status"))]


def confirm(
    paths: HubPaths,
    ref: str,
    edits: dict[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Confirm a draft, with the developer's edits. Edited text counts as the
    developer's own words, so its numbers are no longer flagged."""
    data = load(paths)
    entry = find(data, ref)
    for key, value in (edits or {}).items():
        if key in FIELDS:
            entry[key] = _short(str(value), 600)
            entry.setdefault("edited", []).append(key)
        elif key == "tags":
            entry["tags"] = sorted({str(t).lower() for t in value} & set(TAGS))
    if edits:
        own = set()
        for key in entry.get("edited", []):
            own |= numbers(str(entry.get(key) or ""))
        entry["unsourced"] = [x for x in entry.get("unsourced", []) if x not in own]
    entry["status"] = "confirmed"
    entry["decided"] = store.now_iso(now)
    save(paths, data)
    return entry


def drop(paths: HubPaths, ref: str, now: dt.datetime | None = None) -> dict[str, Any]:
    data = load(paths)
    entry = find(data, ref)
    entry["status"] = "dropped"
    entry["decided"] = store.now_iso(now)
    save(paths, data)
    return entry


def add_manual(
    paths: HubPaths, fields: dict[str, Any], now: dt.datetime | None = None
) -> str:
    """An entry the developer writes themselves: confirmed, its own evidence."""
    entry: dict[str, Any] = {k: _short(str(fields.get(k) or ""), 600) for k in FIELDS}
    if not entry["title"] or not entry["action"]:
        raise ValueError("a brag entry needs at least --title and --action")
    entry["tags"] = sorted(
        {str(t).lower() for t in fields.get("tags") or []} & set(TAGS)
    )
    link = str(fields.get("link") or "")
    entry["evidence"] = [
        Evidence(
            f"manual:{store.short_id(entry['title'], link)}",
            "manual",
            "entered by the developer",
            link,
            store.now_iso(now),
        ).to_json()
    ]
    entry["unsourced"] = []
    entry["origin"] = "manual"
    data = load(paths)
    stamp = store.now_iso(now)
    eid = _add(data, entry, "confirmed", stamp)
    data["entries"][-1]["decided"] = stamp
    save(paths, data)
    return eid


def to_markdown(rows: list[dict[str, Any]]) -> str:
    """Confirmed entries as STAR Markdown, each with its evidence links."""
    out = ["# Brag log", ""]
    for e in rows:
        out.append(f"## {e.get('title')}")
        tags = ", ".join(e.get("tags") or [])
        out.append(
            f"*{str(e.get('created', ''))[:10]}*" + (f" · {tags}" if tags else "")
        )
        out.append("")
        for key, label in (
            ("situation", "Situation"),
            ("task", "Task"),
            ("action", "Action"),
            ("result", "Result"),
        ):
            if e.get(key):
                out.append(f"- **{label}:** {e[key]}")
        if e.get("number"):
            out.append(f"- **Number:** {e['number']}")
        links = [str(x.get("link") or x.get("id")) for x in e.get("evidence") or []]
        if links:
            out.append(f"- **Evidence:** {'; '.join(links)}")
        out.append("")
    return "\n".join(out)
