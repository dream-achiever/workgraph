# SPDX-License-Identifier: Apache-2.0
"""One-click fill of an employer's application form, stopping before Submit
(ADR-0107).

The board serves a bookmark (``fill.js`` as a ``javascript:`` link). Run on
an application page, it reads the real form (labels, input types, options,
required marks) and asks a small helper window served by the board
(``/fill/bridge``) for answers. The helper window holds the board token and
talks to the board; the page and the helper talk with ``postMessage`` only,
because Greenhouse and Ashby send a Content-Security-Policy that blocks any
request from their pages to 127.0.0.1, and because the token must never
reach the page's own scripts.

This module is the server side, read only:

- ``match``: which lead a page belongs to (``apply-links.json``: the ATS job
  id, else the same page address);
- ``allowed_origins``: the sites the helper fills without asking (the
  Greenhouse, Lever and Ashby hosts, and employer sites known in
  ``apply-links.json``);
- ``answers``: an answer for each field, from the profile, the form rules
  and saved drafts, through ``formfill.suggest_answers`` (the same rules as
  the board's "What to fill in");
- ``resume_path``: the résumé file to attach, only ever a file in the
  tailored folder or a résumé named in the config.

workgraph never submits a form: the developer checks and submits.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import applylink, formfill, resumes, runner
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import queue as queuemod
from workgraph.agents.career.leads import tailor as tailormod
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import read_obj
from workgraph.agents.context import HubPaths

# The application hosts of the three ATS that hold most direct forms
# (2026-12-20: 233 of 246), EU hosts included.
ATS_HOSTS = (
    "job-boards.greenhouse.io",
    "boards.greenhouse.io",
    "job-boards.eu.greenhouse.io",
    "boards.eu.greenhouse.io",
    "jobs.lever.co",
    "jobs.eu.lever.co",
    "jobs.ashbyhq.com",
)
MAX_FIELDS = 200
MAX_OPTIONS = 300
MAX_TEXT = 500  # label or option characters kept
RESUME_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".rtf": "application/rtf",
    ".md": "text/markdown",
}
FILL_KINDS = ("profile", "rule", "resume", "choice", formfill.FREE)


def enabled(cfg: cfgmod.LeadsConfig) -> bool:
    return bool(cfg.autofill)


# ------------------------------------------------------------------ origins


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname.lower()}{port}"


def _job_board(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in applylink._BOARD_HOSTS)


def ats_origins() -> set[str]:
    """The fixed ATS sites the helper window fills without asking. Employer
    sites come from scraped apply links, so the helper asks for them."""
    return {f"https://{h}" for h in ATS_HOSTS}


def allowed_origins(paths: HubPaths) -> set[str]:
    """Origins the server answers by CORS: the ATS hosts over https and every
    employer site an apply link points to (never a job board). The helper
    window still asks the developer before filling an employer site."""
    out = ats_origins()
    for link in applylink.load(paths).values():
        if not link.direct:
            continue
        origin = _origin(link.url)
        host = urllib.parse.urlsplit(origin).hostname or ""
        if not origin or _job_board(host):
            continue
        out.add(origin)
        if origin.startswith("http://"):  # most employer sites move to https
            out.add("https://" + origin.removeprefix("http://"))
    return out


# -------------------------------------------------------------------- match


def _job_key(url: str) -> str:
    """The ATS job id in a page address ("" when none): Greenhouse numbers,
    Lever and Ashby ids, an employer page's ``gh_jid``, or the Greenhouse
    embed form's ``token``."""
    hit = applylink.match_form(url)
    if hit and hit.job:
        return hit.job.lower()
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    for key in ("gh_jid", "token"):
        got = (query.get(key) or [""])[0]
        if re.fullmatch(r"\d{5,}", got):
            return got
    return ""


_TAIL = re.compile(r"/(apply|application|thanks|confirmation)/?$", re.I)


def _same_page(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = _TAIL.sub("", parts.path).rstrip("/")
    return f"{host}{path}".lower()


@dataclass
class Match:
    lead_id: str
    how: str  # "job id" | "page address"


def match(paths: HubPaths, page_url: str) -> Match | None:
    """The lead whose apply link is this page, or None (the helper then
    lets the developer pick one)."""
    if not _origin(page_url):
        return None
    links = applylink.load(paths)
    key = _job_key(page_url)
    if key:
        for lead_id, link in links.items():
            if link.job and link.job.lower() == key:
                return Match(lead_id, "job id")
            if link.direct and _job_key(link.url) == key:
                return Match(lead_id, "job id")
    page = _same_page(page_url)
    for lead_id, link in links.items():
        if link.direct and _same_page(link.url) == page:
            return Match(lead_id, "page address")
    return None


def choices(paths: HubPaths, cfg: cfgmod.LeadsConfig) -> list[dict[str, str]]:
    """Open leads to pick from when the page matched none (board order)."""
    from workgraph.agents.career.leads import board as boardmod

    b = boardmod.build(paths, cfg)
    seen: set[str] = set()
    out = []
    for card in [*b.just_posted, *b.new, *b.earlier, *b.board_only]:
        if card.lead.id in seen:
            continue
        seen.add(card.lead.id)
        out.append(
            {"id": card.lead.id, "title": card.lead.title, "company": card.lead.company}
        )
    return out[:300]


# ------------------------------------------------------------------ answers


def clean_label(text: str) -> str:
    """A label as the form rules expect it: one line, no required mark."""
    text = " ".join(str(text).replace("\xa0", " ").split())[:MAX_TEXT]
    text = re.sub(r"\s*\((required|optional)\)\s*$", "", text, flags=re.I)
    return text.rstrip(" *✱").strip()


def _key(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", clean_label(label).lower()).strip()


_CONSENT = re.compile(r"\bi agree\b|\bconsent\b|\backnowledge\b|\bcertify\b", re.I)

_FORM_TYPE = {
    "text": "text",
    "textarea": "textarea",
    "select": "select",
    "radio": "select",
    "combobox": "select",
    "checkbox": "select",
    "yesno": "select",
    "checkboxes": "multiselect",
    "file": "file",
}


def _field(raw: dict[str, Any]) -> formfill.Field:
    kind = str(raw.get("type") or "text")
    options = [
        " ".join(str(o).split())[:MAX_TEXT]
        for o in (raw.get("options") or [])[:MAX_OPTIONS]
        if str(o).strip()
    ]
    ftype = _FORM_TYPE.get(kind, "text")
    dial = sum(1 for o in options if _DIAL.search(o))
    if options and dial * 2 > len(options):  # most entries: "India +91"
        options = [_DIAL.sub("", o) for o in options]  # a phone country picker
    if kind == "checkbox":  # one box: tick it or leave it
        options = ["Yes", "No"]
    if ftype == "select" and not options:
        ftype = "text"  # a combobox whose options load as you type
    return formfill.Field(
        clean_label(str(raw.get("label") or "")),
        bool(raw.get("required")),
        ftype,
        options,
    )


_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_DIAL = re.compile(r"\s*\+\d{1,4}$")  # "India +91"


def _as_on_page(value: str, raw: dict[str, Any]) -> str:
    """The page's own option text for an answer made from cleaned options."""
    for o in raw.get("options") or []:
        text = " ".join(str(o).split())
        if value and _DIAL.sub("", text) == value:
            return text
    return value


def fit_option(answer: str, options: list[str]) -> str:
    """The option that says ``answer``: the same text, one starting with the
    other, or a number range holding the answer's first number ("USD
    40/hour" -> "$40-$49"). "" when none does."""
    if not answer or not options:
        return ""
    low = answer.strip().lower()
    same = [o for o in options if o.strip().lower() == low]
    starts = [
        o
        for o in options
        if o.strip().lower().startswith(low) or low.startswith(o.strip().lower())
    ]
    if same or starts:
        return (same or starts)[0]
    nums = _NUM.findall(answer.replace(",", ""))
    if not nums:
        return ""
    value = float(nums[0])
    for o in options:
        bounds = [float(n) for n in _NUM.findall(o.replace(",", ""))]
        if len(bounds) >= 2 and bounds[0] <= value <= bounds[1]:
            return o
        if len(bounds) == 1 and "+" in o and value >= bounds[0]:
            return o
    return ""


def resume_path(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, lead: Lead
) -> tuple[Path | None, str]:
    """(file to attach, résumé name for "I applied"). The prepared queue's
    file first, then the tailored PDF the daily run wrote for this lead,
    then the suggested résumé. Read only: nothing is written here."""
    from workgraph.agents.career.leads import board as boardmod

    words = boardmod.vocab(cfg)
    terms = boardmod.resume_terms(paths, cfg, words)
    sug = resumes.suggest(lead, cfg.resumes, terms, words)
    name = sug.name if sug else ""
    entry = queuemod.load(paths).get(lead.id) or {}
    picked = entry.get("resume") if isinstance(entry.get("resume"), dict) else {}
    tried = [str((picked or {}).get("file") or "")]
    out = cfgmod.tailored_dir(paths, cfg)
    for rel, row in read_obj(out / tailormod.INDEX).items():
        if isinstance(row, dict) and lead.id in (row.get("leads") or []):
            tried.append(str(out / rel))
    if sug:
        tried.append(str(Path(sug.path).expanduser()))
    for f in tried:
        if f and servable(paths, cfg, Path(f)):
            return Path(f), str((picked or {}).get("name") or name)
    return None, name


def servable(paths: HubPaths, cfg: cfgmod.LeadsConfig, path: Path) -> bool:
    """True only for a résumé file in the tailored folder (no way out of it
    through ``..`` or a link) or a résumé the config names."""
    try:
        real = path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if not real.is_file() or real.suffix.lower() not in RESUME_TYPES:
        return False
    root = cfgmod.tailored_dir(paths, cfg).expanduser()
    try:
        if real.is_relative_to(root.resolve(strict=True)):
            return True
    except (OSError, RuntimeError):
        pass
    named = set()
    for r in cfg.resumes:
        try:
            named.add(r.file().resolve(strict=True))
        except (OSError, RuntimeError):
            continue
    return real in named


def answers(
    paths: HubPaths, lead_id: str, fields: list[dict[str, Any]]
) -> dict[str, Any]:
    """An answer for each field the page found, by its real label.

    Each answer: ``i`` (the page's index), ``value`` ("" = leave it empty),
    ``kind`` (profile, rule, resume, draft, choice) and ``note`` (why it is
    empty, or what to check)."""
    if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
        raise ValueError(f"fields: a list of at most {MAX_FIELDS}")
    cfg = cfgmod.load(paths)
    lead = runner.find_lead(paths, lead_id)
    if lead.id != lead_id:
        raise ValueError(f"no lead {lead_id!r}")
    from workgraph.agents.career.leads import board as boardmod

    words = boardmod.vocab(cfg)
    terms = boardmod.resume_terms(paths, cfg, words)
    sug = resumes.suggest(lead, cfg.resumes, terms, words)
    skills = [resumes.label(t) for t in terms.get(sug.name, [])] if sug else []
    raws = [f for f in fields if isinstance(f, dict)]
    form = formfill.Form(True, "page", [_field(f) for f in raws])
    prof = profmod.load(paths)
    ctx = formfill.Context(prof, lead, cfg, sug, skills)
    formfill.suggest_answers(form, ctx)
    for raw, f in zip(raws, form.fields, strict=True):
        # one consent box ("I agree to the privacy notice") is a consent, not
        # the notice-period question its words also match
        if raw.get("type") == "checkbox" and _CONSENT.search(f.label):
            f.answer, f.note, f.kind = formfill._confirm(f, ctx)
    drafts = {_key(k): v for k, v in formfill.saved_drafts(paths, lead.id).items()}
    file, resume_name = resume_path(paths, cfg, lead)
    out = []
    for raw, f in zip(raws, form.fields, strict=True):
        got = _one(raw, f, drafts, file.name if file else "")
        if not got["value"] and raw.get("type") == "checkboxes":
            got = _skills_pick(f, skills) or got
        if got["value"] and f.options:
            got["value"] = _as_on_page(got["value"], raw)
        out.append(got | {"i": raw.get("i"), "label": f.label})
    return {
        "lead": {"id": lead.id, "title": lead.title, "company": lead.company},
        "answers": out,
        "resume": {
            "name": resume_name,
            "file": file.name if file else "",
            "type": RESUME_TYPES.get(file.suffix.lower(), "") if file else "",
        },
        "profile_missing": profmod.missing(prof),
    }


def _one(
    raw: dict[str, Any],
    f: formfill.Field,
    drafts: dict[str, dict[str, str]],
    resume_file: str,
) -> dict[str, str]:
    kind_on_page = str(raw.get("type") or "text")
    if f.kind == formfill.FREE:
        got = drafts.get(_key(f.label)) or {}
        if got.get("answer") and kind_on_page != "file":
            return {
                "value": got["answer"],
                "kind": "draft",
                "note": got.get("note", ""),
            }
        if kind_on_page == "file":
            return _empty("attach a file yourself, or use the form's text box")
        return _empty("no draft yet: press Draft on the board's card, or write it")
    if f.kind == "resume":
        if kind_on_page != "file":
            return _empty("a résumé question that is not a file field")
        if not resume_file:
            return _empty(f.note or "no résumé file: career leads resume add NAME FILE")
        return {"value": resume_file, "kind": "resume", "note": ""}
    if kind_on_page == "file":
        return _empty(f.note or "a file field workgraph has no file for")
    if not f.answer or f.kind not in FILL_KINDS:
        if _yes_no(f.options) and kind_on_page != "checkbox":
            # a profile rule caught a word in it ("electricity" has "city")
            return _empty("your call: a yes/no question")
        return _empty(f.note or "no answer in your profile or the form rules")
    value = f.answer
    if f.options:
        value = fit_option(f.answer, f.options)
        if not value:
            return _empty(f"your answer {f.answer!r} is not one of the options")
    if kind_on_page == "checkbox" and value != "Yes":
        # the rule said no: an unticked box is the answer (the page unticks it)
        return {"value": "No", "kind": f.kind, "note": f.note or "left unticked: no"}
    return {"value": value, "kind": f.kind, "note": f.note}


_SKILLS_Q = re.compile(r"tools|technolog|skills?\b|proficien|experience with", re.I)


def _skills_pick(f: formfill.Field, skills: list[str]) -> dict[str, str] | None:
    """A "which tools do you use" box group: tick the ones on the résumé."""
    if not _SKILLS_Q.search(f.label) or not skills:
        return None
    have = {s.lower() for s in skills}
    picked = [
        o
        for o in f.options
        if o.strip().lower() in have
        or any(w in have for w in re.split(r"[^a-z0-9+#.]+", o.lower()) if w)
    ]
    if not picked:
        return None
    note = "the skills on your résumé: check them"
    return {"value": "\n".join(picked), "kind": "choice", "note": note}


def _yes_no(options: list[str]) -> bool:
    return bool(options) and {o.strip().lower() for o in options} <= {"yes", "no"}


def _empty(note: str) -> dict[str, str]:
    return {"value": "", "kind": "", "note": note}


# ------------------------------------------------------------------- bridge


BRIDGE_CSS = (
    "body{font:14px -apple-system,system-ui,sans-serif;margin:14px;color:#1f2328}"
    "h1{font-size:15px;margin:0 0 8px}#job{font-weight:600;margin:6px 0}"
    ".ok{color:#1a7f37}.warn{color:#b45309}button{font:inherit;padding:5px 10px;"
    "margin:6px 6px 0 0}select{max-width:100%}.small{font-size:12px;color:#57606a}"
)


def bridge_page(token: str, origins: set[str]) -> str:
    import html
    import json

    data = json.dumps(sorted(origins)).replace("<", "\\u003c")
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        f'<meta name="board-token" content="{html.escape(token, quote=True)}">'
        "<title>workgraph fill</title>"
        f"<style>{BRIDGE_CSS}</style></head><body>"
        "<h1>workgraph fill</h1><div id=job></div>"
        "<p id=msg>Waiting for the page…</p>"
        "<div id=ask hidden><p>Fill the form on <b id=askhost></b> anyway?</p>"
        "<button id=yes>Fill it</button><button id=no>No</button></div>"
        "<div id=picker hidden><select id=pick></select>"
        "<button id=use>Use</button></div>"
        "<div id=after hidden><button id=mark>Mark as applied</button>"
        "<p class=small>Only after you submitted the form. Undo is on the board.</p>"
        "</div>"
        "<p class=small>workgraph never submits a form. Keep this window open "
        "while you apply.</p>"
        f'<script type="application/json" id=origins>{data}</script>'
        f"<script>{_asset('bridge.js')}</script></body></html>\n"
    )


# ------------------------------------------------------------------- script


def _asset(name: str) -> str:
    """A script beside this module (``fill.js``, ``bridge.js``), read on each
    request so a change shows without a restart."""
    return (
        files("workgraph.agents.career.leads")
        .joinpath(name)
        .read_text(encoding="utf-8")
    )


def script_source() -> str:
    return _asset("fill.js")


def script_for(board_origin: str) -> str:
    return script_source().replace("__WG_BOARD__", board_origin)


def bookmarklet(board_origin: str) -> str:
    """The bookmark's address: the whole script, because the ATS pages'
    Content-Security-Policy blocks loading a script from 127.0.0.1."""
    lines = []
    for line in script_for(board_origin).splitlines():
        line = line.strip()
        if line and not line.startswith(("//", "/*", "*")):
            lines.append(line)
    # "%" and "#" must be escaped in a javascript: address; most others need not
    safe = "()*+,;=:@/?!$'~-._[]{}<>|^&"
    return "javascript:" + urllib.parse.quote("\n".join(lines), safe=safe)
