# SPDX-License-Identifier: Apache-2.0
"""Write the day's pack back into the developer's notes folder as Markdown.

``<folder>/<notes_dir>/<day>-<slug>.md`` holds the concept, Mermaid diagrams,
every question with its answer, links to the related sections of the
developer's own notes and the gaps the model found in them. ``README.md``
there is the index, newest first. When the folder is a git repo and
``commit`` is on, only these files are committed, so the developer's other
work in the repo is untouched. With ``push`` on, the branch is pushed to its
upstream (rebasing once onto a remote that moved on).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.study.core import mermaid
from workgraph.agents.study.pack import gate, recall, star, understand
from workgraph.agents.study.pack import generate as gen
from workgraph.agents.study.pack.check import (
    DRAFT_LABEL,
    FAILED_NOTE,
    failed,
    open_points,
)
from workgraph.agents.study.siteindex import index_questions
from workgraph.state import write_text_atomic

Run = Callable[..., "subprocess.CompletedProcess[str]"]
THINK_FIRST = (
    "Answer it out loud first (what happens, why, what would break), then open "
    "the answer."
)
INDEX_HEAD = (
    "# Daily study notes\n\n"
    "Written by `workgraph agents study` with local models. Newest first.\n\n"
    "Before interviews: [rebuild it from memory](REVISE.md) · "
    "[concept map](MAP.md) · [notes coverage](COVERAGE.md)\n\n"
)


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    # Scheduled runs have no terminal: fail fast instead of waiting on a
    # credential prompt nobody can answer.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "timed out")


def _link(note_file: str, out_dir: Path, heading: str) -> str:
    try:
        rel = os.path.relpath(note_file, out_dir)
    except ValueError:
        rel = note_file
    href = rel.replace(" ", "%20")
    name = Path(note_file).name
    return f"[{name}]({href})" + (f" / {heading}" if heading else "")


def note_markdown(pack: dict[str, Any], day: str, out_dir: Path) -> str:
    lines = [
        f"# {pack['title']}",
        "",
        f"*{day} · {pack.get('role_title', '')} · written by local models "
        f"({pack.get('models', {}).get('writer', '?')}, reviewed by "
        f"{pack.get('models', {}).get('reviewer', '?')}); check facts that matter.*",
        "",
        f"> {gate.status_line(pack)}",
        "",
    ]
    ask = recall.markdown(pack.get("recall"))
    if ask:  # a revisit: pull it out of memory before reading it again
        lines += [f"## {recall.TITLE}", "", ask, ""]
    core = understand.markdown(pack.get("understand") or {})
    if core:  # the two-minute core first: read it, then go deeper
        lines += [f"## {understand.TITLE}", "", core.rstrip(), ""]
    elif pack.get("one_liner"):
        lines += [f"> {pack['one_liner']}", ""]
    if pack.get("why_it_matters"):
        lines += ["## Why it matters", "", str(pack["why_it_matters"]), ""]
    if pack.get("key_points"):
        lines += ["## Key points", "", *[f"- {p}" for p in pack["key_points"]], ""]
    primer = pack.get("primer") or {}
    if primer.get("answer_md"):
        lines += ["## Basics first", "", understand.primer_text(pack).strip(), ""]
        block = mermaid.markdown(primer.get("diagram"))
        if block:
            lines += [block, ""]
    visuals = [
        (str(v.get("title") or "Another view"), v)
        for v in pack.get("visuals") or []
        if isinstance(v, dict)
    ]
    for title, spec in (
        ("How it works", pack.get("diagram")),
        *visuals,
        ("Compared with alternatives", pack.get("comparison")),
    ):
        block = mermaid.markdown(spec)
        if block:
            lines += [f"## {title}", "", block, ""]
    if pack.get("pitfalls"):
        lines += ["## Common pitfalls", "", *[f"- {p}" for p in pack["pitfalls"]], ""]
    told = star.story_markdown(pack.get("star_story") or {})
    if told:  # an incident topic: your own story as STAR
        lines += [f"## {star.STAR_TITLE}", "", told, ""]
    drill = star.drill_line(pack)
    if drill:
        lines += [drill, ""]
    if pack.get("reading"):
        lines += ["## Learn it from your bookmarks", ""]
        lines += [
            f"- [{x.get('title', '')}]({x.get('url', '')})" for x in pack["reading"]
        ]
        lines.append("")
    if pack.get("sources"):
        lines += ["## Sources (recent papers)", ""]
        lines += [
            f"- [S{i}] [{x.get('title', '')}]({x.get('url', '')}) ({x.get('date', '')})"
            for i, x in enumerate(pack["sources"], 1)
        ]
        lines.append("")
    gaps = pack.get("notes_review") or []
    if gaps:
        lines += ["## Gaps and fixes in your notes", ""]
        for g in gaps:
            lines += [
                f"- **{_link(g['file'], out_dir, g['heading'])}** — {g['problem']}",
                f"  - Fix: {g['fix']}",
            ]
        lines.append("")
    if pack.get("notes"):
        lines += ["## Related in your notes", ""]
        lines += [f"- {_link(n['file'], out_dir, n['heading'])}" for n in pack["notes"]]
        lines.append("")
    if pack.get("see_also"):
        lines += ["## See also (earlier concepts on the same notes)", ""]
        lines += [
            f"- {s['day']} · [{s['title']}]({s['name'].replace(' ', '%20')}.md)"
            f" — {s['shared']} shared note(s)"
            for s in pack["see_also"]
        ]
        lines.append("")
    lines += ["## Interview questions", ""]
    for i, q in enumerate(pack.get("questions") or [], 1):
        lines += [
            f"### Q{i}. {q['q']}",
            "",
            f"*Level: {q['level']}*"
            + (f" · {gen.check_label(q)}" if gen.check_label(q) else ""),
            "",
        ]
        if index_questions.where_md(q):  # the indexed page that asked it
            lines += [index_questions.where_md(q), ""]
        bad = failed(q)
        if bad:  # the draft is wrong: what the check found comes first
            lines += [
                "> **What the check found wrong:**",
                *[f"> - {p}" for p in open_points(q)],
                ">",
                f"> {FAILED_NOTE}",
                "",
            ]
        elif q.get("review_issues"):
            lines += [
                "> **Open points (verify yourself):** " + "; ".join(q["review_issues"]),
                "",
            ]
        if not bad:
            lines += [f"*{THINK_FIRST}*", ""]
        lines += [
            f"<details><summary>{DRAFT_LABEL if bad else 'Answer'}</summary>",
            "",
        ]
        if q.get("tldr") and not bad:  # inside the fold: it is the answer
            lines += [f"> **TL;DR:** {q['tldr']}", ""]
        lines += [str(q.get("answer_md", "")).strip(), ""]
        block = mermaid.markdown(q.get("diagram"))
        if block:
            lines += [block, ""]
        missing = gen.missing_points(q)
        if missing:
            lines += ["**Also cover (missing from this answer):**", ""]
            lines += [f"- {m}" for m in missing] + [""]
        doubts = gen.unconfirmed(q)
        if doubts:
            lines += ["**Unconfirmed (verify):** " + "; ".join(doubts), ""]
        srcs = gen.sources(q)
        if srcs:
            lines += [
                "**Checked against:** "
                + "; ".join(f"[{s.get('title', '')}]({s['url']})" for s in srcs),
                "",
            ]
        lines += ["</details>", ""]
    return "\n".join(lines).rstrip() + "\n"


FRONT_START = (
    "<!-- workgraph-study:start (kept up to date by workgraph agents study; "
    "edit outside these lines) -->"
)
FRONT_END = "<!-- workgraph-study:end -->"


def front_block(notes_dir: str, note: str, title: str) -> str:
    """The links block: today's note, REVISE.md and the notes index."""
    base = notes_dir.replace(" ", "%20")
    today = note.replace(" ", "%20")
    return (
        f"{FRONT_START}\n"
        f"> **Daily study** · [Today: {title}]({base}/{today}) · "
        f"[Rebuild it from memory]({base}/REVISE.md) · "
        f"[All notes]({base}/README.md)\n"
        f"{FRONT_END}\n"
    )


def front_page(folder: Path, block: str) -> Path | None:
    """Put ``block`` at the top of ``folder/README.md`` or replace the old one.

    Only the text between the markers is ever changed. A README whose markers
    are broken (a start without an end) is left alone; None = not written.
    """
    readme = folder / "README.md"
    text = readme.read_text(encoding="utf-8") if readme.is_file() else ""
    start, end = text.find(FRONT_START[:24]), text.find(FRONT_END)
    if start >= 0 and end > start:
        before, rest = text[:start], text[end + len(FRONT_END) :].lstrip("\n")
    elif start >= 0 or end >= 0:
        return None
    else:
        before, rest = "", text
    new = before + block + ("\n" + rest if rest else "")
    if new != text:
        write_text_atomic(readme, new)
    return readme


def write_extra(folder: Path, notes_dir: str, files: dict[str, str]) -> list[Path]:
    """Side files next to the daily notes (``MAP.md``, ``COVERAGE.md``)."""
    out_dir = folder / notes_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in files.items():
        target = out_dir / name
        if not target.is_file() or target.read_text(encoding="utf-8") != text:
            write_text_atomic(target, text)
        written.append(target)
    return written


PDF_STAMP = ".notes-pdf.sha"  # in a pack folder: what its notes PDF was made from


def _fingerprint(pack_dir: Path) -> str:
    """What the PDF shows: the reader page it was printed from (the PDF bytes
    carry a print date, so they differ on every render)."""
    src = pack_dir / "reader.html"
    if not src.is_file():
        src = pack_dir / "study.pdf"
    return hashlib.sha256(src.read_bytes()).hexdigest()[:16]


def sync_pdfs(pack_dirs: list[Path], out_dir: Path) -> list[Path]:
    """Copy each pack's ``study.pdf`` to ``out_dir/<pack>.pdf`` when it is not
    there yet or the pack changed since the last copy; returns the copies.

    Called once a day, so a pack that keeps improving adds at most one PDF
    version a day to the notes repo's history.
    """
    copied: list[Path] = []
    for d in pack_dirs:
        pdf = d / "study.pdf"
        if not pdf.is_file():
            continue
        dest = out_dir / f"{d.name}.pdf"
        stamp = d / PDF_STAMP
        try:
            sha = _fingerprint(d)
            old = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
            if dest.is_file() and old == sha:
                continue
            out_dir.mkdir(parents=True, exist_ok=True)
            tmp = out_dir / f".{dest.name}.tmp"
            shutil.copyfile(pdf, tmp)
            tmp.replace(dest)  # a syncing client never sees half a file
            write_text_atomic(stamp, sha + "\n")
        except OSError:
            continue
        copied.append(dest)
    return copied


def write(
    pack: dict[str, Any], day: str, slug: str, folder: Path, notes_dir: str
) -> Path:
    out_dir = folder / notes_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    note = out_dir / f"{day}-{slug}.md"
    write_text_atomic(note, note_markdown(pack, day, out_dir))
    entries = sorted((p for p in out_dir.glob("????-??-??-*.md")), reverse=True)
    rows = []
    for p in entries:
        title = p.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip()
        pdf = p.with_suffix(".pdf")
        extra = f" · [PDF]({pdf.name.replace(' ', '%20')})" if pdf.is_file() else ""
        rows.append(f"- {p.name[:10]} · [{title}]({p.name.replace(' ', '%20')}){extra}")
    write_text_atomic(out_dir / "README.md", INDEX_HEAD + "\n".join(rows) + "\n")
    return note


def commit(
    folder: Path, files: list[Path], message: str, push: bool, run: Run = _run
) -> str:
    """Commit only ``files``; returns a short status line."""
    if run(["git", "rev-parse", "--is-inside-work-tree"], folder).returncode != 0:
        return "not a git repo; files written only"
    if run(["git", "symbolic-ref", "-q", "HEAD"], folder).returncode != 0:
        # a commit on a detached HEAD belongs to no branch and is easily lost
        return "commit skipped: detached HEAD (check out a branch); files written only"
    rels = [str(f.relative_to(folder)) for f in files]
    run(["git", "add", "--", *rels], folder)
    done = run(["git", "commit", "-m", message, "--only", "--", *rels], folder)
    if done.returncode != 0:
        text = (done.stdout + done.stderr).strip().splitlines()
        return "commit skipped: " + (text[-1] if text else f"exit {done.returncode}")
    status = "committed"
    if push:
        status += ", " + _push(folder, run)
    return status


def _last_line(proc: subprocess.CompletedProcess[str]) -> str:
    text = (proc.stdout + proc.stderr).strip().splitlines()
    return text[-1] if text else f"exit {proc.returncode}"


def _push(folder: Path, run: Run) -> str:
    """Push the current branch to its upstream.

    When the remote moved on (e.g. a file uploaded on the web), rebase the
    local commits onto it once and retry. A failed rebase is aborted so the
    repo is left exactly as it was; the commit stays local for the next run.
    """
    upstream = run(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], folder
    )
    if upstream.returncode != 0:
        return "push skipped: branch has no upstream"
    pushed = run(["git", "push"], folder)
    if pushed.returncode == 0:
        return "pushed"
    pulled = run(["git", "pull", "--rebase", "--autostash"], folder)
    if pulled.returncode != 0:
        run(["git", "rebase", "--abort"], folder)
        return "push failed: " + _last_line(pulled)
    pushed = run(["git", "push"], folder)
    if pushed.returncode == 0:
        return "pushed after rebase"
    return "push failed: " + _last_line(pushed)
