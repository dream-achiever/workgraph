# SPDX-License-Identifier: Apache-2.0
"""Which of the developer's résumés to send for a lead (ADR-0084).

Each résumé in ``leads.json`` has a name, a file and optional ``fits`` words
(the roles it was written for, e.g. "evaluation", "interviewer"). The pick is
a rule, not a model, so it can be explained on the page:

* every skill word (``keywords.toml`` + the developer's ``skills``) found in
  both the post and the résumé counts 1, or 3 when it is in the post's title;
* a ``fits`` word in the post's title counts 6 (only the title: "model
  evaluation" in an ML engineer's job text must not pick an evaluator CV);
* ties go to the résumé listed first (the developer's default).

Only the skill words found in a résumé are kept (``resume-terms.json``,
refreshed when the file changes), never its text.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import read_obj, write_obj

TITLE_SKILL, BODY_SKILL, TITLE_FIT = 3, 1, 6


@dataclass
class Resume:
    name: str
    path: str
    fits: list[str] = field(default_factory=list)

    def file(self) -> Path:
        return Path(self.path).expanduser()

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "path": self.path, "fits": self.fits}

    @classmethod
    def from_json(cls, raw: Any) -> Resume | None:
        if not isinstance(raw, dict) or not raw.get("name") or not raw.get("path"):
            return None
        given = raw.get("fits")
        fits = given if isinstance(given, list) else []
        return cls(
            str(raw["name"]).strip(),
            str(raw["path"]).strip(),
            [str(f).strip().lower() for f in fits if str(f).strip()],
        )


@dataclass
class Suggestion:
    name: str
    path: str
    matched: list[str]
    fits: list[str]
    missing: list[str]
    score: int
    others: list[tuple[str, int]]  # (name, score) of the rest, best first

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "matched": self.matched,
            "fits": self.fits,
            "missing": self.missing,
            "score": self.score,
            "others": [list(o) for o in self.others],
        }


# ------------------------------------------------------------------ reading


def read_text(path: Path) -> str:
    """Plain text of a .pdf (pdftotext), .docx/.rtf (macOS textutil) or text file."""
    if not path.is_file():
        raise ValueError(f"no file {path}")
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        tool = shutil.which("pdftotext")
        if not tool:
            raise ValueError(
                "reading a PDF needs pdftotext (brew install poppler); "
                "or point at a .txt/.md/.docx copy"
            )
        cmd = [tool, "-q", str(path), "-"]
    elif suffix in (".docx", ".doc", ".rtf", ".odt"):
        tool = shutil.which("textutil")
        if not tool:
            raise ValueError(f"reading {suffix} needs macOS textutil; use a .pdf/.txt")
        cmd = [tool, "-convert", "txt", "-stdout", str(path)]
    else:
        return path.read_text(encoding="utf-8", errors="replace")
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=60, check=False
    ).stdout


def _rx(term: str) -> re.Pattern[str]:
    return re.compile(
        term if any(c in term for c in "\\|()[]?+*") else rf"\b{re.escape(term)}\b",
        re.I,
    )


def label(term: str) -> str:
    """A readable name for a skill pattern: ``postgres(ql)?`` -> ``postgres``."""
    t = term.split("|", 1)[0]
    t = re.sub(r"\([^)]*\)\?", "", t)  # optional group
    t = t.replace(" ?", " ")
    t = re.sub(r"\[(.)[^]]*\]", r"\1", t)  # [- ] -> -
    t = re.sub(r"\\?.\?", "", t)  # optional character (s?, \.?)
    t = re.sub(r"\\b|[\\()]", "", t)
    return " ".join(t.split())


def find_terms(text: str, vocab: list[str]) -> list[str]:
    return [t for t in vocab if _rx(t).search(text)]


def terms_for(
    resume: Resume, vocab: list[str], cache_file: Path | None = None
) -> list[str]:
    """Vocabulary terms in the résumé, cached by path + mtime + vocabulary."""
    f = resume.file()
    try:
        digest = hashlib.sha1("\n".join(vocab).encode()).hexdigest()[:12]
        stamp = f"{f.stat().st_mtime_ns}:{digest}"
    except OSError:
        return []
    cache = read_obj(cache_file) if cache_file else {}
    hit = cache.get(str(f))
    if isinstance(hit, dict) and hit.get("stamp") == stamp:
        return [str(t) for t in hit.get("terms") or []]
    try:
        found = find_terms(read_text(f), vocab)
    except (ValueError, OSError, subprocess.SubprocessError):
        return []
    if cache_file:
        cache[str(f)] = {"stamp": stamp, "terms": found}
        write_obj(cache_file, cache)
    return found


# ------------------------------------------------------------------- choice


def suggest(
    lead: Lead, resumes: list[Resume], terms: dict[str, list[str]], vocab: list[str]
) -> Suggestion | None:
    """The résumé to send for ``lead``; ``terms`` maps résumé name -> its terms,
    ``vocab`` is every skill pattern (for the "post asks, résumé lacks" list)."""
    if not resumes:
        return None
    title = lead.title
    body = f"{' '.join(lead.tags)} {lead.text[:8000]}"
    in_title = {t for t in vocab if _rx(t).search(title)}
    in_post = in_title | {t for t in vocab if _rx(t).search(body)}
    ranked: list[tuple[int, int, Suggestion]] = []
    for order, r in enumerate(resumes):
        have = set(terms.get(r.name, []))
        matched = [t for t in vocab if t in have and t in in_post]
        score = sum(TITLE_SKILL if t in in_title else BODY_SKILL for t in matched)
        fit_hits = []
        for word in r.fits:
            if _rx(word).search(title):
                score += TITLE_FIT
                fit_hits.append(word)
        ranked.append(
            (
                -score,
                order,
                Suggestion(
                    r.name,
                    r.path,
                    [label(t) for t in matched],
                    fit_hits,
                    [],
                    score,
                    [],
                ),
            )
        )
    ranked.sort(key=lambda x: (x[0], x[1]))
    best = ranked[0][2]
    best.others = [(s.name, s.score) for _, _, s in ranked[1:]]
    have = set(terms.get(best.name, []))
    best.missing = [label(t) for t in vocab if t not in have and t in in_post][:6]
    return best
