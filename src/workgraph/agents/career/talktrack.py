# SPDX-License-Identifier: Apache-2.0
"""A portfolio talk track from a local repo, for AI engineering and forward
deployed rounds (ADR-0081).

``career talktrack REPO`` gathers what the repo says about itself: the README
head, decision records (title and first paragraph), the package description
and the top-level module names. With a local model it writes a 60-second
pitch, a 3-minute architecture walk-through, the hardest trade-offs, how
quality is checked, failure modes and next steps, and likely follow-up
questions. A grounding gate (``GROUNDED``, as in ``study/history_recall``)
drops every sentence whose content words are mostly not in the gathered
text, and lists what it dropped, so the track never claims what the repo does
not show. Without a model it writes a skeleton with the facts and prompts.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

Chat = Callable[[str, str, str, int], str]
Model = tuple[Chat, str]

GROUNDED = 0.5
README_LINES = 60
README_CAP = 3000
ADR_DIRS = (
    "docs/architecture/adr",
    "docs/architecture/decisions",
    "docs/adr",
    "docs/decisions",
    "adr",
)
MAX_ADRS = 40
MAX_MODULES = 40
CORPUS_CAP = 9000  # characters given to the model
SKIP = {"tests", "test", "docs", "build", "dist", "node_modules", "__pycache__"}
SECTIONS = (
    ("60-second pitch", "What it is, who it is for, the problem, one number."),
    ("3-minute architecture walk-through", "The parts and how a request flows."),
    ("Hardest trade-offs", "Three decisions, what you rejected and why."),
    ("How quality is evaluated", "Tests, evals, gates; what each catches."),
    ("Failure modes and what's next", "What breaks, how you know, what you'd do."),
    ("Likely follow-up questions", "Eight questions with short answers."),
)
# "Status: accepted", "- **Date:** ..." lines of a record's header
_META = re.compile(r"^(?:[-*]\s+)?\**[A-Za-z][\w -]{0,24}:\**\s")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'`(])")
_LEAD = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s+|\s*(?:\*\*)?[QA]:(?:\*\*)?\s*)")


@dataclass
class Facts:
    name: str
    description: str = ""
    readme: str = ""
    adrs: list[dict[str, str]] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)


def _description(repo: Path) -> str:
    for fname, keys in (
        ("pyproject.toml", ("project", "description")),
        ("Cargo.toml", ("package", "description")),
    ):
        p = repo / fname
        if p.is_file():
            try:
                data = tomllib.loads(p.read_text(encoding="utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                continue
            got = data.get(keys[0], {}).get(keys[1])
            if isinstance(got, str) and got.strip():
                return got.strip()
    pkg = repo / "package.json"
    if pkg.is_file():
        try:
            got = json.loads(pkg.read_text(encoding="utf-8")).get("description")
        except (ValueError, AttributeError):
            got = None
        if isinstance(got, str):
            return got.strip()
    return ""


def _readme(repo: Path) -> str:
    for name in ("README.md", "README.rst", "README.txt", "README"):
        p = repo / name
        if p.is_file():
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[:README_LINES])[:README_CAP].strip()
    return ""


def adr_summary(text: str) -> dict[str, str]:
    """Title (first ``#`` heading) and the first plain paragraph of a record."""
    title = ""
    block: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            if not title:
                title = s.lstrip("#").strip()
            if block:
                break
            continue
        if not s or s.startswith(("---", "|", "```")) or _META.match(s):
            if block:
                break
            continue
        block.append(s)
    return {"title": title, "summary": " ".join(block)[:400]}


def _adrs(repo: Path) -> list[dict[str, str]]:
    for rel in ADR_DIRS:
        d = repo / rel
        if d.is_dir():
            out = []
            for p in sorted(d.glob("*.md"))[:MAX_ADRS]:
                if p.name.lower() in ("readme.md", "index.md", "template.md"):
                    continue
                got = adr_summary(p.read_text(encoding="utf-8", errors="replace"))
                if got["title"]:
                    out.append(got)
            return out
    return []


def _modules(repo: Path) -> list[str]:
    base = repo / "src" if (repo / "src").is_dir() else repo
    kids = [p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")]
    if base.name == "src" and len(kids) == 1:
        base = kids[0]
    names = []
    for p in sorted(base.iterdir()):
        if p.name.startswith((".", "_")) or p.name in SKIP:
            continue
        if p.is_dir() or p.suffix in (".py", ".go", ".rs", ".ts", ".js"):
            names.append(p.stem if p.is_file() else p.name)
    return names[:MAX_MODULES]


def gather(repo: Path) -> Facts:
    if not repo.is_dir():
        raise ValueError(f"{repo} is not a folder")
    return Facts(
        repo.resolve().name,
        _description(repo),
        _readme(repo),
        _adrs(repo),
        _modules(repo),
    )


def corpus(f: Facts) -> str:
    """Everything gathered, as one text (what the gate checks against)."""
    adrs = "\n".join(f"- {a['title']}: {a['summary']}" for a in f.adrs)
    return (
        f"Project: {f.name}\nDescription: {f.description}\n\nREADME:\n{f.readme}\n\n"
        f"Decision records:\n{adrs}\n\nModules: {', '.join(f.modules)}"
    )


# ------------------------------------------------------------- skeleton


def skeleton(f: Facts) -> str:
    """The talk track without a model: facts plus a prompt per section."""
    out = [f"# Talk track: {f.name}", ""]
    if f.description:
        out += [f"> {f.description}", ""]
    out += ["## Facts from the repo", ""]
    if f.modules:
        out.append(f"- Modules: {', '.join(f.modules)}")
    for a in f.adrs[:12]:
        out.append(
            f"- Decision: {a['title']}"
            + (f" — {a['summary'][:160]}" if a["summary"] else "")
        )
    if not f.modules and not f.adrs:
        out.append("- (no modules or decision records found)")
    out.append("")
    for title, prompt in SECTIONS:
        out += [f"## {title}", "", f"_Fill in: {prompt}_", ""]
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------- model

PROMPT = """Write a portfolio talk track for a candidate who built this project, for
an AI engineering or forward deployed engineer interview. Use ONLY facts from
the material below; do not invent numbers, users or tools it does not name.

Material:
<<<
{material}
>>>

Write Markdown with exactly these second-level headings, in this order:
{headings}

Under "Hardest trade-offs" give three, each with what was rejected and why.
Under "Likely follow-up questions" give eight lines "Q: ... A: ..." with short
answers. Plain English, first person, short sentences."""


def gate(
    markdown: str, text: str, threshold: float = GROUNDED
) -> tuple[str, list[str]]:
    """``markdown`` without sentences mostly absent from ``text``, and those."""
    grounded = feature_hooks.load("study.history_recall").grounded

    kept, dropped = [], []
    for line in markdown.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            kept.append(line)
            continue
        lead = _LEAD.match(line)
        prefix = lead.group(0) if lead else ""
        good = []
        for sent in _SENT.split(line[len(prefix) :].strip()):
            core = re.sub(r"^(?:\*\*)?[QA]:(?:\*\*)?\s*", "", sent)
            if grounded(core, text) >= threshold:
                good.append(sent)
            elif sent.strip():
                dropped.append(sent.strip())
        if good:
            kept.append(prefix + " ".join(good))
    return "\n".join(kept).strip() + "\n", dropped


def write_track(f: Facts, model: Model) -> tuple[str, list[str]]:
    """(markdown, dropped sentences); raises the model's errors."""
    from workgraph.agents.hub.llm import strip_think

    chat, name = model
    text = corpus(f)
    raw = chat(
        name,
        "You write truthful, specific interview talk tracks.",
        PROMPT.format(
            material=text[:CORPUS_CAP],
            headings="\n".join(f"## {t}" for t, _ in SECTIONS),
        ),
        2500,
    )
    body, dropped = gate(strip_think(raw).strip(), text)
    if not re.search(r"^##\s", body, re.M):
        raise ValueError("the model reply had no sections")
    return f"# Talk track: {f.name}\n\n{body}", dropped


def with_dropped(markdown: str, dropped: list[str]) -> str:
    if not dropped:
        return markdown
    lines = "\n".join(f"- {d}" for d in dropped)
    return (
        f"{markdown.rstrip()}\n\n## Dropped by the grounding gate\n\n"
        f"Not supported by the repo text; check before you say them:\n\n{lines}\n"
    )


def default_out(paths: HubPaths, f: Facts) -> Path:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", f.name).strip("-") or "repo"
    return store.career_dir(paths) / "talktracks" / f"{slug}.md"


def save(path: Path, markdown: str, now: dt.datetime) -> None:
    """Write ``markdown`` with a dated footer; the file is owner-only (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, f"{markdown.rstrip()}\n\n_Written {now:%Y-%m-%d}._\n")
    path.chmod(0o600)
