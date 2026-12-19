# SPDX-License-Identifier: Apache-2.0
"""A one-page A4 résumé PDF per job lead, from the developer's best résumé.

A rule, not a model, so it runs at any hour and never invents a claim:

* the base is the résumé ``resumes.suggest`` picks for the lead;
* in every role, bullets naming the post's skills (title words count more)
  come first; skills matching the post lead each skills line;
* roles keep their order (dates), every line kept is the résumé's own text;
* one PDF per company and role family: similar posts of a company share
  one résumé tailored to all of them, rewritten in place (``make_many``);
* to fit one page the font shrinks (10 -> 9 pt) and the bullets matching
  nothing go first, then the weakest, older roles first; every role keeps
  one bullet. Projects, then achievements, go last.

The PDF is one column of real text in standard fonts with standard headings
(``pdfdoc``), which applicant tracking systems read.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads import pdfdoc, resumes
from workgraph.agents.career.leads.normalize import Lead
from workgraph.state import write_bytes_atomic

HEADINGS = {
    "summary": "text",
    "profile": "text",
    "professional summary": "text",
    "objective": "text",
    "skills": "skills",
    "technical skills": "skills",
    "core skills": "skills",
    "experience": "entries",
    "work experience": "entries",
    "professional experience": "entries",
    "employment": "entries",
    "employment history": "entries",
    "projects": "entries",
    "personal projects": "entries",
    "achievements": "entries",
    "awards": "entries",
    "education": "entries",
    "certifications": "entries",
    "publications": "entries",
}
DROP_LAST = ("projects", "personal projects", "achievements", "awards", "publications")
SIZES = (10.0, 9.5, 9.0)
MARGIN = 36.0
TITLE_W, BODY_W, TITLE_WORD_W = 3, 1, 2

_BULLET = re.compile(r"^\s*[\u25cf\u2022\u25aa\u25e6\u2023\u2219\u00b7*\-\u2013]\s*")
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATES = re.compile(
    rf"^(\(?{_MONTH}\s+)?\d{{4}}\s*([\u2013\u2014\-\u2013to]+\s*((({_MONTH})\s+)?\d{{4}}|present|now|current))?\)?$",
    re.I,
)
_LABEL = re.compile(r"^[A-Z][\w &/+.,-]{0,40}:\s")  # "Languages: Java, Python"
_STOP = {"senior", "junior", "staff", "lead", "principal", "remote", "engineer",
         "engineering", "developer", "with", "and", "for", "the", "team", "full",
         "time", "part", "contract", "role"}  # fmt: skip


@dataclass
class Entry:
    head: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)


@dataclass
class Section:
    title: str
    kind: str  # text | skills | entries
    lines: list[str] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)


@dataclass
class Cv:
    name: str
    contact: list[str]
    sections: list[Section]


# ------------------------------------------------------------------ parsing


def _clean(line: str) -> str:
    for ch in ("\u200b", "\u200c", "\u200d", "\ufeff"):
        line = line.replace(ch, "")
    return " ".join(line.replace("\u00a0", " ").split())


def _heading(line: str) -> str:
    key = re.sub(r"[^a-z ]", "", line.lower()).strip()
    return key if key in HEADINGS and len(line) < 40 else ""


def is_dates(line: str) -> bool:
    return bool(_DATES.match(line.strip()))


def parse(text: str) -> Cv:
    """Sections of a résumé's plain text (``pdftotext`` output works)."""
    rows = [_clean(x) for x in text.splitlines()]
    rows = [x for x in rows if x]
    if not rows:
        raise ValueError("the résumé has no text")
    name, rest = rows[0], rows[1:]
    contact: list[str] = []
    sections: list[Section] = []
    prev = ""  # the previous line kept, to join a wrapped line to it
    prev_bullet = False
    for row in rest:
        key = _heading(row)
        if key:
            sections.append(Section(row.upper(), HEADINGS[key]))
            prev, prev_bullet = "", False
            continue
        if not sections:
            contact.append(row)
            continue
        sec = sections[-1]
        bullet = bool(_BULLET.match(row))
        body = _BULLET.sub("", row) if bullet else row
        wrapped = bool(
            not bullet
            and prev
            and not is_dates(row)
            and not _LABEL.match(row)
            and (row[0].islower() or (len(prev) >= 90 and prev[-1] not in ".!?:"))
        )
        if sec.kind in ("text", "skills"):
            if wrapped and sec.lines:
                sec.lines[-1] += " " + body
            else:
                sec.lines.append(body)
        elif wrapped and sec.entries and (prev_bullet or sec.entries[-1].head):
            e = sec.entries[-1]
            if prev_bullet and e.bullets:
                e.bullets[-1] += " " + body
            elif e.head:
                e.head[-1] += " " + body
        elif bullet:
            if not sec.entries:
                sec.entries.append(Entry())
            sec.entries[-1].bullets.append(body)
        else:
            if not sec.entries or sec.entries[-1].bullets:
                sec.entries.append(Entry())
            sec.entries[-1].head.append(body)
        prev = row if not bullet else body
        prev_bullet = bullet or (wrapped and prev_bullet)
    if not any(s.kind == "entries" for s in sections):
        raise ValueError("no experience or education section found in the résumé")
    return Cv(name, contact, sections)


# ----------------------------------------------------------------- matching


def post_terms(lead: Lead, vocab: list[str]) -> list[tuple[re.Pattern[str], float]]:
    """Patterns the post asks for with their weight: a skill in the title 3,
    in the text 1; a plain title word 2."""
    body = f"{' '.join(lead.tags)} {lead.text[:8000]}"
    out: list[tuple[re.Pattern[str], float]] = []
    for t in vocab:
        rx = resumes._rx(t)
        if rx.search(lead.title):
            out.append((rx, TITLE_W))
        elif rx.search(body):
            out.append((rx, BODY_W))
    for w in dict.fromkeys(re.findall(r"[a-z][a-z0-9+#]{3,}", lead.title.lower())):
        if w not in _STOP:
            out.append((re.compile(rf"\b{re.escape(w)}", re.I), TITLE_WORD_W))
    return out


def score(text: str, terms: list[tuple[re.Pattern[str], float]]) -> float:
    return sum(w for rx, w in terms if rx.search(text))


def _skills_line(line: str, terms: list[tuple[re.Pattern[str], float]]) -> str:
    label, sep, items = line.partition(":")
    if not sep:
        return line
    parts = [p.strip() for p in items.split(",") if p.strip()]
    ranked = sorted(parts, key=lambda p: -score(p, terms))  # stable: ties keep order
    return f"{label.strip()}: {', '.join(ranked)}"


def tailor(cv: Cv, terms: list[tuple[re.Pattern[str], float]]) -> Cv:
    """The same résumé, its bullets and skills ordered by fit to the post."""
    out: list[Section] = []
    for s in cv.sections:
        n = Section(s.title, s.kind, list(s.lines))
        if s.kind == "skills":
            n.lines = sorted(
                (_skills_line(x, terms) for x in s.lines),
                key=lambda x: -score(x, terms),
            )
        for e in s.entries:
            pairs = sorted(
                ((score(b, terms), b) for b in e.bullets), key=lambda p: -p[0]
            )
            n.entries.append(
                Entry(list(e.head), [b for _, b in pairs], [sc for sc, _ in pairs])
            )
        out.append(n)
    return Cv(cv.name, list(cv.contact), out)


# ------------------------------------------------------------------- layout


def _split_head(head: list[str]) -> tuple[str, str, str, str, list[str]]:
    """(organisation, role, location, dates, other lines) of an entry head."""
    dates = next((h for h in head if is_dates(h)), "")
    loc = next(
        (
            h
            for h in head
            if h != dates
            and "," in h
            and "(" not in h
            and ":" not in h
            and len(h.split()) <= 5
            and not re.search(r"\d", h)
        ),
        "",
    )
    rest = [h for h in head if h not in (dates, loc)]
    org = rest[0] if rest else ""
    role = rest[1] if len(rest) > 1 else ""
    return org, role, loc, dates, rest[2:]


class _Pen:
    """Writes lines top-down; ``y`` drops below the margin when out of room."""

    def __init__(self, size: float) -> None:
        self.page = pdfdoc.Page()
        self.size = size
        self.left, self.right = MARGIN, pdfdoc.A4[0] - MARGIN
        self.y = pdfdoc.A4[1] - MARGIN

    @property
    def lead(self) -> float:
        return self.size * 1.22

    def line(self, s: str, font: str = "R", size: float = 0.0, x: float = 0.0) -> None:
        size = size or self.size
        self.y -= size * 1.22
        self.page.text(x or self.left, self.y, s, font, size)

    def para(
        self, s: str, font: str = "R", indent: float = 0.0, first: str = ""
    ) -> None:
        x = self.left + indent
        w = self.right - x
        for i, row in enumerate(pdfdoc.wrap(s, font, self.size, w)):
            self.y -= self.lead
            if i == 0 and first:
                self.page.text(x - indent + 4, self.y, first, "R", self.size)
            self.page.text(x, self.y, row, font, self.size)

    def pair(self, left: str, right: str, font: str) -> None:
        self.y -= self.lead
        rw = pdfdoc.width(right, "R", self.size) if right else 0.0
        room = self.right - self.left - rw - 12
        shown = pdfdoc.wrap(left, font, self.size, room)
        self.page.text(self.left, self.y, shown[0] if shown else "", font, self.size)
        if right:
            self.page.text(self.right - rw, self.y, right, "R", self.size)
        for extra in shown[1:]:
            self.y -= self.lead
            self.page.text(self.left, self.y, extra, font, self.size)

    def labelled(self, s: str) -> None:
        label, sep, items = s.partition(":")
        if not sep:
            self.para(s)
            return
        head = label.strip() + ": "
        hw = pdfdoc.width(head, "B", self.size)
        rows = pdfdoc.wrap(items.strip(), "R", self.size, self.right - self.left - hw)
        for i, row in enumerate(rows or [""]):
            self.y -= self.lead
            if i == 0:
                self.page.text(self.left, self.y, head, "B", self.size)
            self.page.text(self.left + hw, self.y, row, "R", self.size)


def render(cv: Cv, size: float) -> _Pen:
    pen = _Pen(size)
    pen.line(cv.name, "B", size + 6)
    pen.y -= 2
    for c in cv.contact:
        pen.para(c)
    for s in cv.sections:
        pen.y -= size * 0.6
        pen.line(s.title, "B", size + 1)
        pen.page.rule(pen.left, pen.y - 3, pen.right)
        pen.y -= 3
        for x in s.lines:
            if s.kind == "skills":
                pen.labelled(x)
            else:
                pen.para(x)
        for e in s.entries:
            org, role, loc, dates, more = _split_head(e.head)
            if org or loc or dates:
                pen.pair(org, loc or ("" if role else dates), "B")
            if role:
                pen.pair(role, dates if loc or not org else "", "I")
            for m in more:
                pen.para(m)
            for b in e.bullets:
                pen.para(b, indent=12, first="\u2022")
    return pen


def _keep_rank(title: str) -> int:
    """Which section's bullets go first when cutting: projects (0), then
    roles (1), then achievements and the rest (2)."""
    t = title.lower()
    if "project" in t:
        return 0
    return 1 if "experience" in t or "employment" in t else 2


def _drop_one(cv: Cv, any_score: bool) -> bool:
    """Remove the weakest bullet (projects, then older roles first); False when
    none may go."""
    best: tuple[float, int, int, int, int] | None = None
    for si, s in enumerate(cv.sections):
        for ei, e in enumerate(s.entries):
            if len(e.bullets) <= 1:
                continue
            bi = len(e.bullets) - 1  # bullets are sorted best first
            sc = e.scores[bi] if bi < len(e.scores) else 0.0
            if sc and not any_score:
                continue
            key = (sc, _keep_rank(s.title), -ei, si, ei)
            if best is None or key < best:
                best = key
    if best is None:
        return False
    e = cv.sections[best[3]].entries[best[4]]
    e.bullets.pop()
    if e.scores:
        e.scores.pop()
    return True


def fit(cv: Cv) -> tuple[Cv, _Pen]:
    """The résumé cut to one A4 page, and its drawing."""
    for i, size in enumerate(SIZES):
        last = i == len(SIZES) - 1
        trial = Cv(cv.name, cv.contact, [_copy(s) for s in cv.sections])
        while True:
            pen = render(trial, size)
            if pen.y >= MARGIN:
                return trial, pen
            if not _drop_one(trial, any_score=last):
                break
        if last:
            for title in DROP_LAST:
                trial.sections = [s for s in trial.sections if s.title.lower() != title]
                pen = render(trial, size)
                if pen.y >= MARGIN:
                    return trial, pen
    raise ValueError("the résumé does not fit one A4 page even when cut")


def _copy(s: Section) -> Section:
    return Section(
        s.title,
        s.kind,
        list(s.lines),
        [Entry(list(e.head), list(e.bullets), list(e.scores)) for e in s.entries],
    )


# ------------------------------------------------------------------- output


def slug(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].strip("-")


def pdf_for(text: str, lead: Lead, vocab: list[str]) -> bytes:
    """The tailored one-page PDF of the résumé ``text`` for ``lead``."""
    cv = tailor(parse(text), post_terms(lead, vocab))
    cv, pen = fit(cv)
    title = f"{cv.name} - résumé - {lead.title}"
    return pdfdoc.write(pen.page, title=title, author=cv.name)


def family(lead: Lead) -> str:
    """The role family of the post's title (goal.toml patterns), else "other":
    a company's posts of one family share one résumé."""
    from workgraph.agents.career.leads import goal

    if lead.goal_why.startswith("goal: AI contract"):  # goal._contract_fit
        return "ai-evaluation"
    fams = goal.roles_of(lead.title, [])
    return fams[0] if fams else "other"


def group(leads: list[Lead]) -> dict[tuple[str, str], list[Lead]]:
    """(company folder, role family) -> the leads it serves."""
    out: dict[tuple[str, str], list[Lead]] = {}
    for lead in leads:
        key = (slug(lead.company, 30) or "company", family(lead))
        out.setdefault(key, []).append(lead)
    return out


def file_name(cv_name: str, fam: str) -> str:
    """``Jane Doe - Software Engineer.pdf``: what a recruiter sees."""
    who = " ".join(w.capitalize() for w in re.sub(r"[^\w ]", " ", cv_name).split())
    role = "Resume" if fam == "other" else fam.replace("-", " ").title()
    role = role.replace("Ai ", "AI ")
    return f"{who or 'Resume'} - {role}.pdf"


def merged(leads: list[Lead]) -> Lead:
    """One post standing for similar posts: every title, every text."""
    first = leads[0]
    titles = list(dict.fromkeys(x.title for x in leads))
    text = " ".join(x.text[: 8000 // len(leads)] for x in leads)
    tags = list(dict.fromkeys(t for x in leads for t in x.tags))
    return Lead(source=first.source, label=first.label, url=first.url,
                title=" / ".join(titles), company=first.company, text=text,
                tags=tags, id=first.id)  # fmt: skip


def make(
    leads: list[Lead],
    base: resumes.Suggestion,
    vocab: list[str],
    folder: Path,
    fam: str = "other",
) -> Path:
    """Write one PDF tailored to the similar ``leads`` from the résumé
    ``base`` into the company's ``folder``."""
    text = resumes.read_text(Path(base.path).expanduser())
    data = pdf_for(text, merged(leads), vocab)
    path = folder / file_name(parse(text).name, fam)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(path, data)
    path.chmod(0o600)
    return path


INDEX = "index.json"  # "<company>/<file>" -> company, family, résumé, titles, leads


def make_many(
    leads: list[Lead],
    pick: Callable[[Lead], resumes.Suggestion | None],
    vocab: list[str],
    out_dir: Path,
    log: Callable[[str], None] = lambda _m: None,
) -> dict[str, Path]:
    """One folder per company in ``out_dir``, one PDF per role family in it
    (lead id -> file), rewritten in place when the company posts a similar
    job again: one résumé per company and kind of role, not one per post. A
    group that fails is logged and skipped."""
    from workgraph.agents.career.store import now_iso, read_obj, write_obj

    made: dict[str, Path] = {}
    index = read_obj(out_dir / INDEX)
    for (company, fam), posts in group(leads).items():
        base = pick(posts[0])
        if base is None:
            log("tailored résumés: add a résumé first (career leads resume add)")
            break
        try:
            path = make(posts, base, vocab, out_dir / company, fam)
        except (ValueError, OSError) as exc:
            log(f"tailored résumé skipped for {posts[0].company} ({fam}): {exc}")
            continue
        name = f"{company}/{path.name}"
        got = index.get(name)
        seen: dict[str, Any] = got if isinstance(got, dict) else {}
        index[name] = {
            "company": posts[0].company,
            "family": fam,
            "resume": base.name,
            "titles": list(dict.fromkeys([*seen.get("titles", []),
                                          *(x.title for x in posts)]))[-20:],
            "leads": list(dict.fromkeys([*seen.get("leads", []),
                                         *(x.id for x in posts)]))[-50:],
            "updated": now_iso(),
        }  # fmt: skip
        for x in posts:
            made[x.id] = path
    if made:
        write_obj(out_dir / INDEX, index)
    return made
