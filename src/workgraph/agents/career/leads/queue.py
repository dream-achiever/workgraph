# SPDX-License-Identifier: Apache-2.0
"""The prepared apply queue (ADR-0106): the top leads, in the board's own
order, made ready to apply before the developer opens the board.

A lead is **ready** when every piece is done:

1. its employer form was looked up (``applylink``);
2. the résumé file is known: the tailored PDF (setting ``tailor``,
   ``tailor.py``) or, with tailoring off or skipped, the suggested résumé;
3. the form's fields are known (``formfill.form_for``) and the rule answers
   are filled from the profile (``formfill.suggest_answers``);
4. every free-text answer is drafted (``formfill.draft``), with its check
   that every number in a draft is in the résumé or the post.

Pieces 1-3 are cheap (rules, cached fetches) and run at any time. Piece 4
asks the local model, so it runs only when the caller says the model hours
are open. Model work goes only to a lead that entered the queue on the day
it was first found (``model_ok``); a lead first found on an earlier day gets
none, except that a lead already in the queue since its first day is
finished on a later day. A draft is saved once (``formfill.save_draft``)
and never asked for again.

State: ``~/.agents/career/leads/queue.json`` (``{"updated", "leads": {id:
entry}}``), written atomically under its lock. The queue reads the board
(``board.build``) and never changes it: nothing is dropped or filtered.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.career.leads import applylink, formfill, resumes, tailor
from workgraph.agents.career.leads import board as boardmod
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads.fetch import Fetch
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import now_iso, read_obj, write_obj
from workgraph.agents.context import HubPaths
from workgraph.state import locked

PREPARE_JOB = "career-leads-prepare"  # the drafting job (models=True, ADR-0106)
PREPARE_EVERY_MINUTES = 60
MAX_TRIES = 3  # model calls per free-text question before it is left to you
KEEP_DAYS = 14  # an entry no longer on the board is forgotten after this
DRAFT_RESERVE_S = 120.0  # no new draft when the step has less time left

READY = "ready"
WAITING = "waiting"  # drafts wait for the model hours
BY_HAND = "by-hand"  # first found on an earlier day: free text is yours
STATUSES = (READY, WAITING, BY_HAND)

Chat = Callable[..., Any]
GetModel = Callable[[], "tuple[Chat, str] | None"]


def path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "queue.json"


def load(paths: HubPaths) -> dict[str, dict[str, Any]]:
    raw = read_obj(path(paths)).get("leads")
    return (
        {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        if isinstance(raw, dict)
        else {}
    )


def updated(paths: HubPaths) -> str:
    return str(read_obj(path(paths)).get("updated", ""))


def _put(paths: HubPaths, lead_id: str, entry: dict[str, Any]) -> None:
    """One entry, read-modify-write under the file's lock (the fresh lane
    and the main lane may both prepare)."""
    target = path(paths)
    with locked(target, timeout=60):
        data = read_obj(target)
        raw = data.get("leads")
        leads: dict[str, Any] = raw if isinstance(raw, dict) else {}
        leads[lead_id] = entry
        write_obj(target, {"updated": now_iso(), "leads": leads})


def _prune(paths: HubPaths, keep: set[str], today: dt.date) -> None:
    """Forget entries of leads no longer on the board after ``KEEP_DAYS``
    (their drafts stay in ``fill/``); stamps ``updated``."""
    target = path(paths)
    with locked(target, timeout=60):
        data = read_obj(target)
        raw = data.get("leads")
        leads: dict[str, Any] = raw if isinstance(raw, dict) else {}
        cut = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
        leads = {
            k: v
            for k, v in leads.items()
            if k in keep or str(v.get("queued", "")) >= cut
        }
        write_obj(target, {"updated": now_iso(), "leads": leads})


# -------------------------------------------------------------------- order


def candidates(b: boardmod.Board) -> list[boardmod.Card]:
    """Open leads in the board's own order (just posted, new today, still
    open, board page only); leads with only a job-board link after every
    other one, each group keeping the board's order."""
    cards = [*b.just_posted, *b.new, *b.earlier, *b.board_only]
    return [c for c in cards if not board_link_only(c)] + [
        c for c in cards if board_link_only(c)
    ]


def board_link_only(card: boardmod.Card) -> bool:
    return card.link is not None and not card.link.direct


# ------------------------------------------------------------------- pieces


def drafts_state(
    paths: HubPaths, lead_id: str, needed: list[str]
) -> tuple[list[str], list[str]]:
    """(labels drafted, labels whose draft names a number that is in neither
    the résumé nor the post)."""
    saved = formfill.saved_drafts(paths, lead_id)
    done = [x for x in needed if str(saved.get(x, {}).get("answer", "")).strip()]
    flagged = [x for x in done if str(saved[x].get("note", "")).startswith("check:")]
    return done, flagged


def status(paths: HubPaths, entry: dict[str, Any]) -> str:
    """``ready``, ``waiting``, ``by-hand``, or "" when a cheap piece is
    missing (not prepared yet)."""
    if not entry.get("link") or not entry.get("fields"):
        return ""
    if not entry.get("resume", {}).get("file"):
        return ""
    if not Path(str(entry["resume"]["file"])).expanduser().is_file():
        return ""
    needed = [str(x) for x in entry.get("needed") or []]
    done, _ = drafts_state(paths, str(entry.get("id", "")), needed)
    if len(done) == len(needed):
        return READY
    return WAITING if entry.get("model_ok") else BY_HAND


def resume_file(
    paths: HubPaths,
    cfg: cfgmod.LeadsConfig,
    lead: Lead,
    sug: resumes.Suggestion,
    words: list[str],
    log: Callable[[str], None],
) -> tuple[str, bool]:
    """(file to upload, tailored?). A tailored PDF the daily run already
    wrote for this lead is used as it is; one is written only when missing.
    Tailoring off, an off-goal post or a résumé that cannot be tailored
    gives the suggested résumé itself."""
    base = str(Path(sug.path).expanduser())
    if not cfg.tailor or (cfg.goal.on and lead.goal_why.startswith("off-goal")):
        return base, False
    out = cfgmod.tailored_dir(paths, cfg)
    for name, row in read_obj(out / tailor.INDEX).items():
        leads = row.get("leads") or [] if isinstance(row, dict) else []
        if lead.id in leads and (out / name).is_file():
            return str(out / name), True
    made = tailor.make_many([lead], lambda _x: sug, words, out, log)
    hit = made.get(lead.id)
    return (str(hit), True) if hit else (base, False)


@dataclass
class Result:
    prepared: list[str] = field(default_factory=list)  # ids, board order
    drafted: int = 0  # model answers written this run
    model_calls: int = 0
    no_model: str = ""  # why no model work ran ("" = it could, or none due)
    problems: list[str] = field(default_factory=list)

    def line(self) -> str:
        bits = [f"{len(self.prepared)} prepared", f"{self.drafted} drafted"]
        if self.no_model:
            bits.append(f"no drafting: {self.no_model}")
        return "apply queue: " + ", ".join(bits)


def prepare(
    paths: HubPaths,
    cfg: cfgmod.LeadsConfig,
    *,
    fetch: Fetch,
    resolve: Callable[[str], str] | None = None,  # None = applylink.final_url
    models_open: bool = False,
    closed_why: str = "model hours closed",
    get_model: GetModel | None = None,
    now: dt.datetime | None = None,
    seconds_left: Callable[[], float | None] = lambda: None,
    log: Callable[[str], None] = lambda _m: None,
) -> Result:
    """Prepare the top ``cfg.queue_size`` leads in board order.

    Cheap pieces always; a model draft only with ``models_open`` (the
    caller checked the model hours), for a lead with ``model_ok``, for a
    question not drafted yet and tried fewer than ``MAX_TRIES`` times.
    ``get_model`` is asked at most once, and only when a draft is due."""
    res = Result()
    if cfg.queue_size <= 0:
        return res
    b = boardmod.build(paths, cfg, now)
    today = b.today
    state = load(paths)
    words = boardmod.vocab(cfg)
    terms = boardmod.resume_terms(paths, cfg, words)
    model: tuple[Chat, str] | None = None
    asked = False
    if not models_open:
        res.no_model = closed_why
    tried = 0
    resolver = resolve or applylink.final_url
    for card in _with_links(paths, b, fetch, resolver, cfg.queue_size):
        if len(res.prepared) >= cfg.queue_size or tried >= 3 * cfg.queue_size:
            break
        tried += 1
        lead = card.lead
        entry = dict(state.get(lead.id) or {})
        try:
            entry = _cheap(paths, cfg, card, entry, today, words, terms, fetch, log)
        except (OSError, ValueError) as exc:
            res.problems.append(f"{lead.id}: {exc}")
            log(f"apply queue: {lead.title} — {lead.company} not prepared: {exc}")
            continue
        _put(paths, lead.id, entry)
        res.prepared.append(lead.id)
        missing = [
            x
            for x in entry["needed"]
            if x not in drafts_state(paths, lead.id, entry["needed"])[0]
            and int(entry.get("tries", {}).get(x, 0)) < MAX_TRIES
        ]
        if not missing or not entry.get("model_ok") or not models_open:
            continue
        if not asked:
            asked = True
            model = get_model() if get_model else None
            if model is None:
                res.no_model = "no local model answers"
        if model is None:
            continue
        text = resumes.read_text(Path(str(entry["resume"]["base"])).expanduser())
        for label in missing:
            left = seconds_left()
            if left is not None and left < DRAFT_RESERVE_S:
                res.no_model = "the step's time is nearly up; the next run goes on"
                break
            entry.setdefault("tries", {})[label] = (
                int(entry.get("tries", {}).get(label, 0)) + 1
            )
            res.model_calls += 1
            try:
                answer, note = formfill.draft(model[0], model[1], label, lead, text)
            except (RuntimeError, OSError, ValueError) as exc:
                log(f"apply queue: draft failed for {lead.id} {label[:40]!r}: {exc}")
                _put(paths, lead.id, entry)
                continue
            if answer:
                formfill.save_draft(paths, lead.id, label, answer, note)
                res.drafted += 1
            _put(paths, lead.id, entry)
    keep = {c.lead.id for c in candidates(b)}
    _prune(paths, keep, dt.date.fromisoformat(today))
    return res


def _with_links(
    paths: HubPaths,
    b: boardmod.Board,
    fetch: Fetch,
    resolve: Callable[[str], str],
    size: int,
) -> list[boardmod.Card]:
    """Board-order candidates after looking up the employer form of the
    first ones not looked up yet (cheap; no web search, which has a daily
    quota). A lookup can move a lead behind the direct-form leads."""
    cards = candidates(b)
    todo = [c.lead for c in cards if c.link is None][: 3 * size]
    if todo:
        found = applylink.resolve_many(paths, todo, fetch, resolve)
        for c in cards:
            if c.link is None and c.lead.id in found:
                c.link = found[c.lead.id]
        cards = [c for c in cards if not board_link_only(c)] + [
            c for c in cards if board_link_only(c)
        ]
    return [c for c in cards if c.link is not None]


def _cheap(
    paths: HubPaths,
    cfg: cfgmod.LeadsConfig,
    card: boardmod.Card,
    entry: dict[str, Any],
    today: str,
    words: list[str],
    terms: dict[str, list[str]],
    fetch: Fetch,
    log: Callable[[str], None],
) -> dict[str, Any]:
    """Pieces 1-3. Rebuilt on each run (rules and cached fetches), so a
    profile change shows up; ``model_ok``, ``queued`` and ``tries`` stay."""
    lead, link = card.lead, card.link
    assert link is not None
    sug = card.suggestion or resumes.suggest(lead, cfg.resumes, terms, words)
    if sug is None:
        raise ValueError("no résumé: career leads resume add NAME FILE")
    file, tailored = resume_file(paths, cfg, lead, sug, words, log)
    skills = [resumes.label(t) for t in terms.get(sug.name, [])]
    form = formfill.build(paths, cfg, lead, link, sug, fetch, skills)
    needed = [f["label"] for f in form["fields"] if f["kind"] == formfill.FREE]
    for f in form["fields"]:  # the file this card names, tailored or not
        if f["kind"] == "resume":
            f["answer"], f["note"] = f"Upload {Path(file).name}", file
    first = card.day
    return {
        "id": lead.id,
        "day": first,
        "queued": entry.get("queued") or today,
        # model work only for a lead that entered the queue the day it was
        # first found; it keeps that right until it is finished
        "model_ok": bool(entry.get("model_ok", first == today)),
        "board_only": board_link_only(card),
        "link": form["apply"],
        "resume": {
            "name": sug.name,
            "file": file,
            "tailored": tailored,
            "base": str(Path(sug.path).expanduser()),
        },
        "source": form["source"],
        "exact": form["exact"],
        "fields": form["fields"],
        "profile_missing": form["profile_missing"],
        "needed": needed,
        "tries": dict(entry.get("tries") or {}),
        "prepared": now_iso(),
    }


# ------------------------------------------------------------------- views


@dataclass
class Item:
    card: boardmod.Card
    entry: dict[str, Any]
    status: str


def items(paths: HubPaths, cfg: cfgmod.LeadsConfig, b: boardmod.Board) -> list[Item]:
    """The queue the board shows: the first ``queue_size`` prepared leads in
    board order (direct forms before job-board links)."""
    if cfg.queue_size <= 0:
        return []
    state = load(paths)
    out: list[Item] = []
    for card in candidates(b):
        entry = state.get(card.lead.id)
        st = status(paths, entry) if entry else ""
        if st and entry:
            out.append(Item(card, _with_drafts(paths, entry), st))
        if len(out) >= cfg.queue_size:
            break
    return out


def _with_drafts(paths: HubPaths, entry: dict[str, Any]) -> dict[str, Any]:
    """The entry with its saved drafts in the free-text answers (a draft
    made later with the board's button shows too)."""
    saved = formfill.saved_drafts(paths, str(entry.get("id", "")))
    fields = []
    for f in entry.get("fields") or []:
        got = saved.get(str(f.get("label", "")))
        if f.get("kind") == formfill.FREE and got and got.get("answer"):
            f = {**f, "answer": got["answer"], "note": got.get("note", "")}
        fields.append(f)
    return {**entry, "fields": fields}


def counts(paths: HubPaths, queue: list[Item]) -> dict[str, int]:
    out: dict[str, int] = dict.fromkeys(STATUSES, 0)
    for it in queue:
        out[it.status] += 1
    return out


def next_drafting(paths: HubPaths, now: dt.datetime | None = None) -> str:
    """When the next drafting run can be: the prepare job's next start in
    the model hours, or why there is none."""
    from workgraph.agents.hub import model_hours as hours
    from workgraph.agents.schedule.model import load_jobs

    try:
        job = load_jobs(paths).get(PREPARE_JOB)
    except (OSError, ValueError):
        job = None
    if job is None or not job.enabled:
        return "not scheduled (career leads schedule install)"
    local = (now or dt.datetime.now(dt.UTC)).astimezone()
    nxt = hours.next_open(paths, local)
    if nxt is None:
        return "no model hours in the next 60 days"
    if nxt <= local:
        every = job.every_minutes or PREPARE_EVERY_MINUTES
        return f"within {every} min (model hours open)"
    return f"{nxt:%a %d %b %H:%M}"


def line(paths: HubPaths, queue: list[Item], now: dt.datetime | None = None) -> str:
    """One line for the board header and ``career status``."""
    n = counts(paths, queue)
    text = f"apply queue: {n[READY]} ready, {n[WAITING]} waiting for model hours"
    if n[BY_HAND]:
        text += f", {n[BY_HAND]} found on an earlier day (free text by hand)"
    return text + f" · next drafting run: {next_drafting(paths, now)}"
