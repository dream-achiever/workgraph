# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/study/config.json``: roles, quiet hours, models and card rotation.

Example::

    {"roles": ["backend-senior", "ai-engineer", "forward-deployed"],
     "quiet": {"from": "11:00", "to": "18:00",
               "days": ["mon", "tue", "wed", "thu", "fri"]},
     "questions": 5, "budget_minutes": 25, "rotate_minutes": 10,
     "models": {"writer": "", "reviewer": "", "embedder": ""},
     "notify": true}

Empty model names are picked from the installed local models (``models.py``).
Quiet hours are when no card is shown: the developer's own desktop picture
is restored. They apply only on ``quiet.days`` (default Monday to Friday, i.e.
work hours); on the other days cards show all day. A "study day" starts at
``quiet.from``, so the pack written before the evening is the one shown that
evening and the next morning.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_json_atomic

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_ROLES = [
    "backend-senior",
    "ai-engineer",
    "agentic-engineering",
    "forward-deployed",
]
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_QUIET_DAYS = WEEKDAYS[:5]
WRITE_AHEAD_DAYS = 7  # a day off (WFH, holiday) this soon is written ahead
MAX_PREPARE_DAYS = 31  # days one prepare run lists at most

LOCK_NOTIFY = ("auto", "on", "off")


def parse_days(text: str) -> list[str]:
    """``mon-fri``, ``mon,wed,fri``, ``all`` or ``none`` -> ordered day names."""
    text = text.strip().lower()
    if text in ("", "none"):
        return []
    if text in ("all", "every", "daily"):
        return list(WEEKDAYS)
    days: set[str] = set()
    for raw in text.replace(" ", "").split(","):
        if "-" in raw:
            a, b = (x[:3] for x in raw.split("-", 1))
            if a not in WEEKDAYS or b not in WEEKDAYS:
                raise ValueError(f"days {raw!r}: use mon..sun")
            i, j = WEEKDAYS.index(a), WEEKDAYS.index(b)
            span = range(i, j + 1) if i <= j else [*range(i, 7), *range(0, j + 1)]
            days.update(WEEKDAYS[k] for k in span)
        else:
            if raw[:3] not in WEEKDAYS:
                raise ValueError(f"day {raw!r}: use mon..sun")
            days.add(raw[:3])
    return [d for d in WEEKDAYS if d in days]


def study_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "study"


def config_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "config.json"


def parse_hhmm(text: str) -> dt.time:
    match = _TIME_RE.match(text.strip())
    if not match:
        raise ValueError(f"time {text!r}: use HH:MM (24 h)")
    return dt.time(int(match.group(1)), int(match.group(2)))


SIGNIN_WINDOWS = ("never", "off-hours")  # site_signin_window


@dataclass
class StudyConfig:
    roles: list[str] = field(default_factory=lambda: list(DEFAULT_ROLES))
    quiet_from: str = "11:00"
    quiet_to: str = "18:00"
    # weekdays the quiet window applies on; other days show cards all day
    quiet_days: list[str] = field(default_factory=lambda: list(DEFAULT_QUIET_DAYS))
    # YYYY-MM-DD: quiet hours are off up to and including this day (testing, a
    # day off); afterwards they apply again on their own
    quiet_off_until: str = ""
    # write packs only inside this window (e.g. office hours, laptop charging),
    # and then every pack up to the next window day (Friday writes Saturday's
    # and Sunday's too); empty = write just before and while cards show
    prepare_from: str = ""
    prepare_to: str = ""
    prepare_days: list[str] = field(default_factory=lambda: list(DEFAULT_QUIET_DAYS))
    # "hours" when the window above came from the hub's model hours
    # (ADR-0087) because study sets none of its own; not saved
    prepare_source: str = ""
    # questions per pack: 5 is a dose a developer finishes (was 8)
    questions: int = 5
    # minutes a pack may take; behind it, the rest get one reviewer (0 = none)
    budget_minutes: int = 25
    # measure every installed model on planted errors (``study eval``) a few
    # calls per scheduled tick, on mains power outside quiet hours
    auto_eval: bool = True
    # fetch reference texts (specs, official docs, Wikipedia, arXiv) for each
    # concept so answers are checked against sources; only the concept name
    # leaves the Mac. Off: answers are model-checked only
    refs_online: bool = True
    # with refs on: for each concept, read the matching pages of the built-in
    # learning-site catalog (sites-catalog.toml) and of the sites they link to
    sites_catalog: bool = True
    # with refs on: find learning sites in your browser bookmarks every week,
    # repair or retire broken and unused ones on their own (sites_auto.py)
    sites_auto: bool = True
    # take stock of every bookmark daily, read the study ones (and their
    # sites' sections) into the library, and make problems, a company bank,
    # a reading path and recall cards from them (bookmarks*.py, ADR-0077 §38)
    bookmarks: bool = True
    # index every bookmarked website like a repository (pages, courses,
    # questions, cheatsheets, topics), signed in where you are signed in in
    # your browser (siteindex*.py, ADR-0077 §39)
    site_index: bool = True
    # the account you use on learning sites: only compared, on this Mac, with
    # what a signed-in page shows (never sent anywhere); empty: not checked
    site_account: str = ""
    # the browser `study site signin` opens for you to sign in
    site_browser: str = "Google Chrome"
    # the browser profile study uses for sign-in, re-sign-in and signed-in
    # indexing: its name ("My Automation"), folder ("Profile 12") or email;
    # empty: the profile signed in as site_account
    site_profile: str = ""
    # sites never signed in to (or again) automatically: a host ("linkedin.com",
    # its subdomains too) or a name part ("amazon" = aws.amazon.com, amazon.in)
    site_noauto: list[str] = field(default_factory=list)
    # host -> the sign-in page to use (e.g. a site's learner, not recruiter, login)
    site_login: dict[str, str] = field(default_factory=dict)
    # remove websites that do not help with software/AI engineering, interview
    # prep, CS or engineering blogs from the index list on every refresh
    # (siteindex_review; logged in review-not-helpful.txt, undo with --undo)
    site_review_remove: bool = False
    # the `study-sites` job signs in to queued sites itself and opens the
    # sign-in page of the rest for you, outside quiet hours (siteindex_signin_job)
    site_signin_job: bool = False
    # may that job START workgraph's study Chrome to open sign-in pages?
    # "never": only into a study window you opened; "off-hours": also start it
    # outside office hours (models hours) on working days, office or
    # work-from-home, and any time on days off (weekends, holidays)
    site_signin_window: str = "never"
    # read JavaScript-built pages (course platforms) in workgraph's study
    # Chrome, started hidden when needed (siteindex_render, ADR-0077 §39.2)
    site_render: bool = True
    # pages the `study-sites` job reads per day; 0 = no daily limit (it then
    # reads around the clock while the Mac is awake and online)
    site_pages_per_day: int = 2000
    # daily answers also cite your indexed websites' public pages that fit
    # the concept (siteindex_ground, ADR-0077 §39.9)
    site_ground: bool = True
    # indexed pages are the pack's source: the concept your index backs comes
    # first, search hits (Wikipedia, arXiv) are left out when the index backs
    # it, and questions asked on those pages seed the pack's questions
    index_first: bool = True
    # more hosts to always read in the study Chrome (besides RENDER_HOSTS)
    site_render_hosts: list[str] = field(default_factory=list)
    # crawl websites for your goals (siteindex_goal, siteindex_frontier):
    # "auto" when you set a goal or have an interview target, "on" always
    # (study roles when no goal), "off" the classic crawl
    site_goal_crawl: str = "auto"
    # a local model rates pages the goal rules find borderline (model hours)
    site_goal_model: bool = False
    # a local embedding model scores pages by meaning as well as by words
    # (siteindex_semantic; model hours only, word scores outside them)
    site_goal_semantic: bool = False
    # keep only what serves your goals: site search and explain show only
    # goal-relevant pages, and bookmarked pages and videos are kept only when
    # they match a goal by words or meaning (goal_fit; off = keep everything)
    goal_only: bool = False
    # follow free YouTube talk channels (talks_discover): new videos that fit
    # your goals are queued as transcripts for the notes index, and videos it
    # found that no longer fit are set aside (the `study-talks` job)
    talks_auto: bool = False
    # where talks_auto finds channels: "defaults" (a built-in list) or
    # "subscriptions" (your YouTube subscriptions, read with your browser's
    # sign-in; talks_review)
    talks_channels: str = "defaults"
    # unsubscribe from YouTube channels the review finds off your goals
    # (judged by meaning with a local model; study talks resubscribe ID)
    talks_unsubscribe: bool = False
    # talks_auto keeps a channel's video only when its meaning fits your
    # goals (local model, in the model hours; a goal word alone is not
    # enough) and skips YouTube Shorts
    talks_strict: bool = False
    # follow a built-in list of goal channels (talks_catalog): distributed
    # systems, inference, agentic AI, interviews; one you unfollow stays off
    talks_catalog: bool = False
    # approve or reject discovered websites by meaning (local model, model
    # hours); news, social and file hosts are rejected (siteindex_sources)
    site_sources_auto: bool = False
    # daily site doctor (siteindex_doctor): status report, failures that do
    # not heal queued again, junk and off-goal indexed pages out of search
    site_doctor: bool = True
    # daily sign-in advice (siteindex_signin_advice): is each sign-in queue
    # site and each site you are signed in to worth a login for your goal
    site_signin_advice: bool = True
    # no idle sleep while the site index runs online (siteindex_awake:
    # caffeinate, lapses by itself; no system setting changes)
    site_keep_awake: bool = False
    # goal pages per site read again each day after a release changes how
    # pages become text (siteindex_reader: ads left out, new readers); 0 = off
    site_reread_per_day: int = 20
    # True: the old page caps on goal pages (pages per day, per run, per
    # site, refresh 40 a week, re-reads per day, retries per run). False
    # (default): goal pages are read and read again with no count limit,
    # only the job's time and each site's politeness pause bound them;
    # off-goal pages keep their caps
    site_goal_limits: bool = False
    # revisions per answer while a pack is written (errors, missing points,
    # unconfirmed statements); background improvement allows one more and a
    # rewrite from scratch
    revise_rounds: int = 2
    rotate_minutes: int = 10
    models: dict[str, str] = field(
        default_factory=lambda: {"writer": "", "reviewer": "", "embedder": ""}
    )
    notify: bool = True
    # each shown card also as a notification, which macOS shows on the lock
    # screen: "auto" = only when an organization (MDM) locks the wallpaper,
    # because then the lock screen shows its picture instead of the card
    lock_notify: str = "auto"
    # the developer's own notes: searched for each concept, and the day's pack
    # is written back into the first folder (``notes_dir``) and committed there
    notes_paths: list[str] = field(default_factory=list)
    notes_dir: str = "daily-study"
    notes_commit: bool = True
    notes_push: bool = False
    # a short "Daily study" link block at the top of the notes repo's own
    # README (the page its host shows first), between marker comments
    notes_front_page: bool = True
    # each pack's large-print PDF is saved next to its note as
    # ``<notes_dir>/<day>-<slug>.pdf`` (committed and pushed like the notes);
    # a changed pack's PDF is updated at most once a day (the daily run)
    notes_pdf: bool = False
    # spaced repetition: earlier questions shown again as extra cards each day
    review_cards: int = 2
    # how reviews are spaced: "fsrs" (FSRS-5 memory model, ADR-0093 §1) or
    # "leitner" (the classic boxes 1, 3, 7, 14, 30, 60, 120 days)
    srs_scheduler: str = "fsrs"
    # pick the concepts your notes cover least first (needs the notes index)
    prefer_weak: bool = True
    # each day's concept is the best one left for your goal over every role
    # of the day's kind (priority or not), not just the rotation's next role
    best_concept: bool = True
    # re-check older answers in the background (one per tick, on mains power)
    auto_improve: bool = True
    # reviewers that check every answer: the installed chat models other than
    # the writer, other families first (0 = all of them)
    reviewers: int = 2
    # apply note fixes every model agreed on to the notes repo and commit them,
    # without ``study fixes apply`` (off: they wait for the developer)
    fixes_auto: bool = False
    # roles that get every other study day (e.g. the AI roles) until every
    # concept of theirs in the curriculum is studied; then the plain rotation
    priority_roles: list[str] = field(default_factory=list)
    # window in days of recent items on the priority roles' topics (0 = off);
    # used silently as evidence to correct and extend the answers you already
    # studied (news.py); never shown to you as news
    fresh_days: int = 0
    # also take NEW concepts from those items once a priority role's
    # curriculum is done (fresh.py); off: the writer model proposes them
    news_topics: bool = False
    # basics first: every pack opens with a primer (plain words, prerequisites,
    # glossary, mental model); a prerequisite you lack (``study basics``, or a
    # weak quiz answer) becomes the day's concept at most every N days (0 = off)
    primer: bool = True
    basics_every: int = 2
    # foundation -> intermediate -> expert per role (ladder.py): a role's new
    # pack is written no deeper than the tier your graded answers reached
    ladder: bool = True
    # write the day's pack on battery when charge is at least this percent (and
    # Low Power Mode is off), so a laptop that is rarely plugged in still gets
    # a new concept every day; 0 = only on mains power
    battery_floor: int = 50
    # every local-model step (packs, repair, improve, model eval, notes) runs
    # on battery too, in model hours: you take care of charging. Low Power
    # Mode still pauses them. Off = mains power (or ``battery_floor``) only
    model_on_battery: bool = False
    # extra folders that get the large-print ``Workgraph Study.pdf`` (a synced
    # Google Drive, Dropbox or OneDrive folder); iCloud Drive is used on its own
    reader_dirs: list[str] = field(default_factory=list)
    # notes search reranker (kb_rerank, ADR-0093 §2): "off", "server" (a
    # loopback llama.cpp server started with --reranking; URL here or in
    # WORKGRAPH_RERANK_URL) or "model" (the local chat model scores the top 10)
    kb_rerank: str = "off"
    kb_rerank_url: str = ""

    def validate(self) -> None:
        parse_hhmm(self.quiet_from)
        parse_hhmm(self.quiet_to)
        bad = [d for d in self.quiet_days if d not in WEEKDAYS]
        if bad:
            raise ValueError(f"quiet days {bad}: use mon..sun")
        if self.prepare_from or self.prepare_to:
            parse_hhmm(self.prepare_from)
            parse_hhmm(self.prepare_to)
            if not self.prepare_days:
                raise ValueError("prepare days: give at least one day")
        bad = [d for d in self.prepare_days if d not in WEEKDAYS]
        if bad:
            raise ValueError(f"prepare days {bad}: use mon..sun")
        if self.quiet_off_until:
            dt.date.fromisoformat(self.quiet_off_until)
        if not 3 <= self.questions <= 15:
            raise ValueError("questions: 3 to 15")
        if self.rotate_minutes < 1:
            raise ValueError("rotate_minutes: at least 1")
        if not self.roles:
            raise ValueError("roles: give at least one")
        if self.lock_notify not in LOCK_NOTIFY:
            raise ValueError(f"lock_notify: one of {', '.join(LOCK_NOTIFY)}")
        if not 0 <= self.reviewers <= 8:
            raise ValueError("reviewers: 0 (all installed models) to 8")
        if not 0 <= self.fresh_days <= 60:
            raise ValueError("fresh_days: 0 (off) to 60")
        if not 0 <= self.basics_every <= 30:
            raise ValueError("basics_every: 0 (off) to 30")
        if not 0 <= self.battery_floor <= 100:
            raise ValueError("battery_floor: 0 (mains only) to 100")
        if self.site_goal_crawl not in ("auto", "on", "off"):
            raise ValueError("site_goal_crawl: auto, on or off")
        bad_p = [r for r in self.priority_roles if r not in self.roles]
        if bad_p:
            raise ValueError(f"priority roles {bad_p} are not in roles")
        if not 0 <= self.budget_minutes <= 240:
            raise ValueError("budget_minutes: 0 to 240")
        if not 0 <= self.revise_rounds <= 5:
            raise ValueError("revise_rounds: 0 to 5")
        if self.srs_scheduler not in ("fsrs", "leitner"):
            raise ValueError("srs_scheduler: fsrs or leitner")
        if not 0 <= self.review_cards <= 6:
            raise ValueError("review_cards: 0 to 6")
        if self.kb_rerank not in ("off", "server", "model"):
            raise ValueError("kb_rerank: off, server or model")
        if "/" in self.notes_dir or self.notes_dir.startswith("."):
            raise ValueError("notes write_dir: a plain folder name, e.g. daily-study")

    def quiet_off(self, now: dt.datetime) -> bool:
        """True while a ``quiet_off_until`` override covers ``now``'s date.

        For a window across midnight the date is the evening the window began,
        so an override "until D" covers the whole night that starts on D."""
        if not self.quiet_off_until:
            return False
        day = now.date()
        start, end = parse_hhmm(self.quiet_from), parse_hhmm(self.quiet_to)
        if start > end and now.time() < end:
            day -= dt.timedelta(days=1)
        return day <= dt.date.fromisoformat(self.quiet_off_until)

    def in_quiet(self, now: dt.datetime) -> bool:
        if self.quiet_off(now):
            return False
        start, end, t = (
            parse_hhmm(self.quiet_from),
            parse_hhmm(self.quiet_to),
            now.time(),
        )
        if start == end:
            return False
        if start < end:
            inside, began = start <= t < end, now.date()
        else:  # quiet window across midnight: it began the day before
            inside = t >= start or t < end
            began = now.date() - dt.timedelta(days=1) if t < end else now.date()
        return inside and WEEKDAYS[began.weekday()] in self.quiet_days

    def job_times(self) -> list[str]:
        """When the study job runs (no 5/10-minute polling): cards off at
        ``quiet_from``; at ``quiet_to`` the pack is written and cards start; an
        hour later the new pack shows; two more card changes, evening and
        morning. Missed times run on wake (schedule slot catch-up)."""
        start = parse_hhmm(self.quiet_from)
        end = parse_hhmm(self.quiet_to)
        a, b = start.hour * 60 + start.minute, end.hour * 60 + end.minute
        mins = {a, b, b + 60, b + 180, a - 120}
        if self.preparing():  # write (and retry) every 2 hours in the window
            p = parse_hhmm(self.prepare_from)
            q = parse_hhmm(self.prepare_to)
            first, last = p.hour * 60 + p.minute, q.hour * 60 + q.minute
            if last <= first:
                last += 1440
            mins.update(range(first, last - 30, 120))
        return sorted({f"{(m % 1440) // 60:02d}:{m % 60:02d}" for m in mins})

    def preparing(self) -> bool:
        return bool(self.prepare_from and self.prepare_to)

    def in_prepare(self, now: dt.datetime) -> bool:
        """Inside the window where packs are written (``prepare``)?"""
        if not self.preparing():
            return False
        start, end, t = (
            parse_hhmm(self.prepare_from),
            parse_hhmm(self.prepare_to),
            now.time(),
        )
        if start < end:
            inside, began = start <= t < end, now.date()
        else:  # across midnight: it began the day before
            inside = t >= start or t < end
            began = now.date() - dt.timedelta(days=1) if t < end else now.date()
        return inside and WEEKDAYS[began.weekday()] in self.prepare_days

    def prepare_for(
        self, now: dt.datetime, off: Callable[[dt.date], bool] | None = None
    ) -> list[dt.date]:
        """The study days a run inside the window writes: today and each day
        until the next window day (Friday: Friday, Saturday, Sunday).

        ``off(day)``: a window weekday with no model work (a work-from-home
        day, a holiday). It is no window day, so the run before it writes
        its pack; and when such a day comes within ``WRITE_AHEAD_DAYS``, the
        window days before it start on that whole stretch (in date order,
        after their own days), since one window day cannot write a week of
        packs. Without ``off`` the days are the ones above."""
        if not self.in_prepare(now):
            return []
        one = dt.timedelta(days=1)

        def weekday(d: dt.date) -> bool:
            return WEEKDAYS[d.weekday()] in self.prepare_days

        def window(d: dt.date) -> bool:
            return weekday(d) and not (off is not None and off(d))

        day = now.date()
        out = [day]
        nxt = day + one
        while not window(nxt) and len(out) < MAX_PREPARE_DAYS:
            out.append(nxt)
            nxt += one
        if off is None:
            return out
        soon = (day + one * i for i in range(1, WRITE_AHEAD_DAYS + 1))
        first = next((d for d in soon if weekday(d) and off(d)), None)
        if first is None:
            return out
        end = first
        while not window(end + one) and (end - day).days < MAX_PREPARE_DAYS:
            end += one
        d = out[-1] + one
        while d <= end:
            out.append(d)
            d += one
        return out

    def study_day(self, now: dt.datetime) -> dt.date:
        """The day whose pack is current: a new day starts at ``quiet_from``."""
        if now.time() >= parse_hhmm(self.quiet_from):
            return now.date()
        return now.date() - dt.timedelta(days=1)

    def to_json(self) -> dict[str, Any]:
        return {
            "roles": self.roles,
            "quiet": {
                "from": self.quiet_from,
                "to": self.quiet_to,
                "days": self.quiet_days,
                **({"off_until": self.quiet_off_until} if self.quiet_off_until else {}),
            },
            **(
                {
                    "prepare": {
                        "from": self.prepare_from,
                        "to": self.prepare_to,
                        "days": self.prepare_days,
                    }
                }
                if self.preparing() and self.prepare_source != "hours"
                else {}
            ),
            "questions": self.questions,
            "budget_minutes": self.budget_minutes,
            "auto_eval": self.auto_eval,
            "refs_online": self.refs_online,
            "sites_catalog": self.sites_catalog,
            "sites_auto": self.sites_auto,
            "bookmarks": self.bookmarks,
            "site_index": self.site_index,
            "site_account": self.site_account,
            "site_browser": self.site_browser,
            "site_profile": self.site_profile,
            "site_noauto": self.site_noauto,
            "site_login": self.site_login,
            "site_review_remove": self.site_review_remove,
            "site_signin_job": self.site_signin_job,
            "site_signin_window": self.site_signin_window,
            "site_render": self.site_render,
            "site_pages_per_day": self.site_pages_per_day,
            "site_ground": self.site_ground,
            "index_first": self.index_first,
            "site_render_hosts": self.site_render_hosts,
            "site_goal_crawl": self.site_goal_crawl,
            "site_goal_model": self.site_goal_model,
            "site_goal_semantic": self.site_goal_semantic,
            "goal_only": self.goal_only,
            "talks_auto": self.talks_auto,
            "talks_channels": self.talks_channels,
            "talks_unsubscribe": self.talks_unsubscribe,
            "talks_strict": self.talks_strict,
            "talks_catalog": self.talks_catalog,
            "site_sources_auto": self.site_sources_auto,
            "site_doctor": self.site_doctor,
            "site_signin_advice": self.site_signin_advice,
            "site_keep_awake": self.site_keep_awake,
            "site_reread_per_day": self.site_reread_per_day,
            "site_goal_limits": self.site_goal_limits,
            "revise_rounds": self.revise_rounds,
            "rotate_minutes": self.rotate_minutes,
            "models": self.models,
            "notify": self.notify,
            "lock_notify": self.lock_notify,
            "review_cards": self.review_cards,
            "srs_scheduler": self.srs_scheduler,
            "prefer_weak": self.prefer_weak,
            "best_concept": self.best_concept,
            "auto_improve": self.auto_improve,
            "reviewers": self.reviewers,
            "fixes_auto": self.fixes_auto,
            "priority_roles": self.priority_roles,
            "fresh_days": self.fresh_days,
            "news_topics": self.news_topics,
            "primer": self.primer,
            "basics_every": self.basics_every,
            "ladder": self.ladder,
            "battery_floor": self.battery_floor,
            "model_on_battery": self.model_on_battery,
            "reader": {"dirs": self.reader_dirs},
            "kb_rerank": self.kb_rerank,
            "kb_rerank_url": self.kb_rerank_url,
            "notes": {
                "paths": self.notes_paths,
                "write_dir": self.notes_dir,
                "commit": self.notes_commit,
                "push": self.notes_push,
                "front_page": self.notes_front_page,
                "pdf": self.notes_pdf,
            },
        }


def read_obj(path: Path) -> dict[str, Any]:
    """A hub JSON file as an object; ``{}`` when missing, unreadable, half
    written or not an object (a hand edit), so callers never crash on it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_rows(path: Path) -> list[dict[str, Any]]:
    """The object rows of a ``.jsonl`` log; bad or non-object lines skipped."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def write_json(path: Path, data: Any) -> None:
    """Write JSON atomically: a kill mid-write leaves the old file, never half."""
    write_json_atomic(path, data)


def _dict(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"{key}: expected an object, got {type(value).__name__}")
    return value


def _list(value: Any, key: str) -> list[Any]:
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ValueError(f"{key}: expected a list, got {type(value).__name__}")
    return value


def _int(raw: dict[str, Any], key: str, default: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool):
        raise ValueError(f"{key}: expected a whole number, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key}: expected a whole number, got {value!r}") from None
        if not number.is_integer():
            raise ValueError(f"{key}: expected a whole number, got {value!r}") from None
        return int(number)


def _bool(raw: dict[str, Any], key: str, default: bool) -> bool:
    """``"false"``/``"no"``/``"0"`` are false (``bool("false")`` is True)."""
    value = raw.get(key, default)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in ("true", "yes", "on", "1"):
            return True
        if word in ("false", "no", "off", "0", ""):
            return False
        raise ValueError(f"{key}: expected true or false, got {value!r}")
    return bool(value)


def quiet_now(paths: HubPaths, now: dt.datetime | None = None) -> bool:
    """The developer's quiet hours (work hours), shared by study, career and
    the scheduler. A broken config uses the default hours, so a typo never
    turns notifications or jobs back on during work."""
    try:
        cfg = load(paths)
    except (ValueError, OSError):
        cfg = StudyConfig()
    return cfg.in_quiet(now or clock.local())


def load(paths: HubPaths) -> StudyConfig:
    path = config_path(paths)
    if not path.is_file():
        return _with_model_hours(paths, StudyConfig())
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("expected a JSON object")
        cfg = _from_raw(raw)
    except (ValueError, OSError) as exc:
        raise ValueError(f"{path}: {exc} (fix or delete the file)") from None
    return _with_model_hours(paths, cfg)


def _with_model_hours(paths: HubPaths, cfg: StudyConfig) -> StudyConfig:
    """No study ``prepare`` window: packs are written in the hub's model hours
    (``workgraph agents models hours``), like every other model job."""
    if cfg.preparing():
        return cfg
    from workgraph.agents.hub import model_hours

    h = model_hours.load_safe(paths)
    if h.any_time:
        return cfg
    cfg.prepare_from, cfg.prepare_to = h.start, h.end
    cfg.prepare_days = list(h.days)
    cfg.prepare_source = "hours"
    return cfg


def _from_raw(raw: dict[str, Any]) -> StudyConfig:
    quiet = _dict(raw, "quiet")
    prepare = _dict(raw, "prepare")
    pdays = prepare.get("days")
    notes = _dict(raw, "notes")
    models = _dict(raw, "models")
    reader = _dict(raw, "reader")
    days = quiet.get("days")
    cfg = StudyConfig(
        roles=[str(r) for r in _list(raw.get("roles"), "roles")] or list(DEFAULT_ROLES),
        quiet_from=str(quiet.get("from", "11:00")),
        quiet_to=str(quiet.get("to", "18:00")),
        quiet_days=(
            [str(d).lower()[:3] for d in days]
            if isinstance(days, list)
            else list(DEFAULT_QUIET_DAYS)
        ),
        quiet_off_until=str(quiet.get("off_until") or ""),
        prepare_from=str(prepare.get("from") or ""),
        prepare_to=str(prepare.get("to") or ""),
        prepare_days=(
            [str(d).lower()[:3] for d in pdays]
            if isinstance(pdays, list)
            else list(DEFAULT_QUIET_DAYS)
        ),
        questions=_int(raw, "questions", 5),
        budget_minutes=_int(raw, "budget_minutes", 25),
        auto_eval=_bool(raw, "auto_eval", True),
        refs_online=_bool(raw, "refs_online", True),
        sites_catalog=_bool(raw, "sites_catalog", True),
        sites_auto=_bool(raw, "sites_auto", True),
        bookmarks=_bool(raw, "bookmarks", True),
        site_index=_bool(raw, "site_index", True),
        site_review_remove=_bool(raw, "site_review_remove", False),
        site_signin_job=_bool(raw, "site_signin_job", False),
        site_signin_window=(
            str(raw.get("site_signin_window") or "never").strip()
            if str(raw.get("site_signin_window") or "never").strip() in SIGNIN_WINDOWS
            else "never"
        ),
        site_render=_bool(raw, "site_render", True),
        site_pages_per_day=max(0, _int(raw, "site_pages_per_day", 2000)),
        site_ground=_bool(raw, "site_ground", True),
        index_first=_bool(raw, "index_first", True),
        site_goal_crawl=str(raw.get("site_goal_crawl") or "auto").strip().lower(),
        site_goal_model=_bool(raw, "site_goal_model", False),
        site_goal_semantic=_bool(raw, "site_goal_semantic", False),
        goal_only=_bool(raw, "goal_only", False),
        talks_auto=_bool(raw, "talks_auto", False),
        talks_channels=(
            "subscriptions"
            if str(raw.get("talks_channels") or "").strip().lower() == "subscriptions"
            else "defaults"
        ),
        talks_unsubscribe=_bool(raw, "talks_unsubscribe", False),
        talks_strict=_bool(raw, "talks_strict", False),
        talks_catalog=_bool(raw, "talks_catalog", False),
        site_sources_auto=_bool(raw, "site_sources_auto", False),
        site_doctor=_bool(raw, "site_doctor", True),
        site_signin_advice=_bool(raw, "site_signin_advice", True),
        site_keep_awake=_bool(raw, "site_keep_awake", False),
        site_reread_per_day=max(0, _int(raw, "site_reread_per_day", 20)),
        site_goal_limits=_bool(raw, "site_goal_limits", False),
        site_render_hosts=[
            str(x).strip().lower().removeprefix("www.")
            for x in _list(raw.get("site_render_hosts"), "site_render_hosts")
            if str(x).strip()
        ],
        site_account=str(raw.get("site_account") or "").strip(),
        site_browser=str(raw.get("site_browser") or "Google Chrome").strip(),
        site_profile=str(raw.get("site_profile") or "").strip(),
        site_noauto=[
            str(x).strip().lower()
            for x in _list(raw.get("site_noauto"), "site_noauto")
            if str(x).strip()
        ],
        site_login=(
            {
                str(k).lower(): str(v)
                for k, v in (raw.get("site_login") or {}).items()
                if str(v).startswith("https://")
            }
            if isinstance(raw.get("site_login"), dict)
            else {}
        ),
        revise_rounds=_int(raw, "revise_rounds", 2),
        rotate_minutes=_int(raw, "rotate_minutes", 10),
        models={
            "writer": "",
            "reviewer": "",
            "embedder": "",
            **{k: str(v or "") for k, v in models.items()},
        },
        notify=_bool(raw, "notify", True),
        lock_notify=str(raw.get("lock_notify") or "auto"),
        review_cards=_int(raw, "review_cards", 2),
        srs_scheduler=str(raw.get("srs_scheduler") or "fsrs").strip().lower(),
        prefer_weak=_bool(raw, "prefer_weak", True),
        best_concept=_bool(raw, "best_concept", True),
        auto_improve=_bool(raw, "auto_improve", True),
        reviewers=_int(raw, "reviewers", 2),
        fixes_auto=_bool(raw, "fixes_auto", False),
        priority_roles=[
            str(r) for r in _list(raw.get("priority_roles"), "priority_roles")
        ],
        fresh_days=_int(raw, "fresh_days", 0),
        news_topics=_bool(raw, "news_topics", False),
        primer=_bool(raw, "primer", True),
        basics_every=_int(raw, "basics_every", 2),
        ladder=_bool(raw, "ladder", True),
        battery_floor=_int(raw, "battery_floor", 50),
        model_on_battery=_bool(raw, "model_on_battery", False),
        reader_dirs=[str(x) for x in _list(reader.get("dirs"), "reader.dirs")],
        kb_rerank=str(raw.get("kb_rerank") or "off").strip().lower(),
        kb_rerank_url=str(raw.get("kb_rerank_url") or "").strip(),
        notes_paths=[str(x) for x in _list(notes.get("paths"), "notes.paths")],
        notes_dir=str(notes.get("write_dir") or "daily-study"),
        notes_commit=_bool(notes, "commit", True),
        notes_push=_bool(notes, "push", False),
        notes_front_page=_bool(notes, "front_page", True),
        notes_pdf=_bool(notes, "pdf", False),
    )
    cfg.validate()
    return cfg


def save(paths: HubPaths, cfg: StudyConfig) -> Path:
    cfg.validate()
    path = config_path(paths)
    write_json(path, cfg.to_json())
    return path


def notes_roots(cfg: StudyConfig) -> list[Path]:
    return [
        Path(p).expanduser() for p in cfg.notes_paths if Path(p).expanduser().exists()
    ]
