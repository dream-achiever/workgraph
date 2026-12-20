# SPDX-License-Identifier: Apache-2.0
"""``~/.agents/career/leads.json``: the developer's own hours and filters.

Example::

    {"window": "20:00-02:00", "tz": "Asia/Kolkata", "min_overlap_hours": 3,
     "types": ["contract", "part-time"], "keep_unknown_type": true,
     "country": "India", "regions": ["Asia", "APAC"],
     "skills": ["python", "kafka", "rag"], "at": "19:30", "max_per_day": 25}

Every value is the developer's: an empty ``tz`` means this Mac's zone, an
empty ``country`` means only worldwide roles pass the location rule. No
company, host or person is named in the code.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from workgraph.agents.career.leads.goal import GoalConfig
from workgraph.agents.career.leads.resumes import Resume
from workgraph.agents.career.store import career_dir, read_obj, write_obj
from workgraph.agents.context import HubPaths

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")
TYPES = ("contract", "part-time", "full-time")
SORTS = ("goal", "pay")
SEARCH_PROVIDERS = ("google", "brave")
QUEUE_MAX = 50  # the apply queue's largest size


_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# a study window: "HH:MM-HH:MM" every day, or with days first:
# "Mon-Fri 09:00-17:30", "Sat,Sun 10:00-12:00", "Wed 20:00-22:00"
_STUDY_RE = re.compile(
    r"^(?:(?P<days>[A-Za-z]{3}(?:-[A-Za-z]{3}|(?:,[A-Za-z]{3})*))\s+)?"
    r"(?P<hm>([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d)$"
)


def study_window(text: str) -> tuple[frozenset[int] | None, int, int, int, int]:
    """(weekdays, start h, start m, end h, end m) of a study window; weekdays
    are 0=Mon..6=Sun, None = every day. A range may wrap (Fri-Mon). The days
    are the day the window starts (a window past midnight ends the next day).
    Raises ValueError on anything else."""
    m = _STUDY_RE.match(text.strip())
    if not m:
        raise ValueError(
            f"fresh_study_windows {text!r}: use HH:MM-HH:MM (24 h), optionally "
            "after days: Mon-Fri 09:00-17:30, Sat,Sun 10:00-12:00"
        )
    a_h, a_m, b_h, b_m = (int(x) for x in m["hm"].replace("-", ":").split(":"))
    spec = (m["days"] or "").lower()
    if not spec:
        return None, a_h, a_m, b_h, b_m
    parts = spec.split("-") if "-" in spec else spec.split(",")
    bad = [p for p in parts if p not in _DAYS]
    if bad:
        raise ValueError(f"fresh_study_windows {text!r}: unknown day {bad[0]!r}")
    if "-" in spec:
        first, last = _DAYS.index(parts[0]), _DAYS.index(parts[1])
        days = {(first + i) % 7 for i in range((last - first) % 7 + 1)}
    else:
        days = {_DAYS.index(p) for p in parts}
    return frozenset(days), a_h, a_m, b_h, b_m


def config_path(paths: HubPaths) -> Path:
    return career_dir(paths) / "leads.json"


def leads_dir(paths: HubPaths) -> Path:
    return career_dir(paths) / "leads"


def fresh_dir(paths: HubPaths) -> Path:
    """Leads of the frequent "just posted" run (fresh.py), a file per day."""
    return leads_dir(paths) / "fresh"


def lead_files(paths: HubPaths, days: int) -> list[Path]:
    """Day files of the last ``days`` runs, then the "just posted" files of
    those days (a lead is in one of them), newest first in each."""
    out: list[Path] = []
    for folder in (leads_dir(paths), fresh_dir(paths)):
        if folder.is_dir():
            out += sorted(folder.glob("????-??-??.json"), reverse=True)[:days]
    return out


def tailored_dir(paths: HubPaths, cfg: LeadsConfig | None = None) -> Path:
    """The folder of tailored résumés (a folder per company in it): the
    ``tailor_dir`` setting, else ``leads/tailored`` in the hub."""
    if cfg is not None and cfg.tailor_dir:
        return Path(cfg.tailor_dir).expanduser()
    return leads_dir(paths) / "tailored"


def local_tz_name() -> str:
    """This Mac's IANA zone (``/etc/localtime`` link), else ``UTC``."""
    with contextlib.suppress(OSError):
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            name = target.split("zoneinfo/", 1)[1]
            with contextlib.suppress(ZoneInfoNotFoundError, ValueError):
                ZoneInfo(name)
                return name
    return "UTC"


@dataclass
class SearchConfig:
    provider: str = ""  # "" = off
    key: str = ""  # keychain:service/account or env:NAME
    cx: str = ""  # Google Programmable Search engine id
    per_day: int = 40

    @classmethod
    def from_json(cls, raw: Any) -> SearchConfig:
        if not isinstance(raw, dict):
            return cls()
        try:
            per_day = int(raw.get("per_day", 40))
        except (TypeError, ValueError):
            per_day = 40
        return cls(
            str(raw.get("provider", "")).strip().lower(),
            str(raw.get("key", "")).strip(),
            str(raw.get("cx", "")).strip(),
            per_day,
        )

    def to_json(self) -> dict[str, Any]:
        return {"provider": self.provider, "key": self.key, "cx": self.cx,
                "per_day": self.per_day}  # fmt: skip

    def validate(self) -> None:
        if self.provider and self.provider not in SEARCH_PROVIDERS:
            raise ValueError(
                f"search provider: one of {', '.join(SEARCH_PROVIDERS)} or ''"
            )
        ref = r"^(keychain:[^/\s]+/[^\s]+|env:[A-Z_][A-Z0-9_]*)$"
        if self.key and not re.match(ref, self.key):
            raise ValueError("search key: keychain:SERVICE/ACCOUNT or env:NAME")
        if not 1 <= self.per_day <= 1000:
            raise ValueError("search per_day: 1 to 1000")


@dataclass
class LeadsConfig:
    window: str = "20:00-02:00"  # when the developer can work, in ``tz``
    tz: str = ""  # IANA zone; empty = this Mac's zone
    min_overlap_hours: float = 3.0
    any_hours: bool = False  # available at any hour: the window never drops a post
    types: list[str] = field(default_factory=lambda: ["contract", "part-time"])
    keep_unknown_type: bool = True  # a post that names no type is kept, ranked lower
    country: str = ""  # where the developer may be hired from
    regions: list[str] = field(default_factory=list)  # e.g. "Asia", "APAC", "EMEA"
    skills: list[str] = field(default_factory=list)
    include: list[str] = field(default_factory=list)  # extra words that boost
    exclude: list[str] = field(default_factory=list)  # words that drop a lead
    # languages the developer works in; a title asking for another is dropped
    languages: list[str] = field(default_factory=list)  # empty = no check
    min_hourly_usd: float = 0.0  # drop only when a posted rate is known and lower
    sources: dict[str, bool] = field(default_factory=dict)  # name -> on/off override
    companies: list[str] = field(default_factory=list)  # "greenhouse:board" etc.
    at: str = "19:30"
    days: list[str] = field(default_factory=list)  # run days; empty = every day
    max_per_day: int = 25
    max_age_days: int = 14
    # a post still on a company's own board (greenhouse/lever/ashby) is open:
    # no age limit
    company_boards_any_age: bool = False
    refetch_hours: float = 6.0  # never ask a source twice inside this gap
    notify: bool = True
    use_model: bool = True
    models: dict[str, str] = field(default_factory=lambda: {"writer": ""})
    port: int = 47615  # the board at http://127.0.0.1:<port>/ (ADR-0084)
    chrome_profile: str = ""  # Chrome profile (signed-in email or folder) for `open`
    resumes: list[Resume] = field(default_factory=list)  # first = default
    search: SearchConfig = field(default_factory=SearchConfig)  # ADR-0086
    goal: GoalConfig = field(default_factory=GoalConfig)  # off = ranking as before
    sort: str = "goal"  # goal = goal fit, AI, score (as before); pay = best pay first
    tailor: bool = False  # a one-page A4 résumé PDF per new lead (tailor.py)
    tailor_dir: str = ""  # where they go, a folder per company; "" = leads/tailored
    # "just posted": a job posted at most this many minutes ago is shown first and
    # announced; the frequent run asks the cheap boards every `fresh_every_minutes`
    fresh_minutes: int = 0  # 0 = off (the daily run only, as before)
    fresh_every_minutes: int = 10
    # a board with no new post for `fresh_backoff_runs` runs in a row is asked
    # half as often, down to once every `fresh_backoff_max` runs; it is back to
    # every run as soon as it posts. Never turned off. 0 = every board every run
    fresh_backoff_runs: int = 3
    fresh_backoff_max: int = 4
    # hold "just posted" banners during your study blocks and send ONE grouped
    # banner when the block ends (the board still shows the leads at once).
    # Blocks: `fresh_study_windows` ("HH:MM-HH:MM" in `tz`, every day, or with
    # days first: "Mon-Fri 09:00-17:30"). Off = as before
    fresh_hold_during_study: bool = False
    fresh_study_windows: list[str] = field(default_factory=list)
    # links on the board to job sites that need your sign-in (LinkedIn, Indeed,
    # Naukri, ...): opened in your browser, never fetched by workgraph
    site_links: bool = False
    site_queries: list[str] = field(default_factory=list)  # [] = from your goal
    # company job boards (Greenhouse, Lever, Ashby) in your browser bookmarks
    # (profile `chrome_profile`) become lead sources
    bookmark_boards: bool = False
    # the daily health check may turn off a source that failed on each of the
    # last 5 lists (ADR-0103). Off: health only raises an issue and a todo
    # with the command, because which boards to fetch is the developer's call
    auto_source_off: bool = False
    # the prepared apply queue (ADR-0106): the board opens with "Today's N",
    # the top N leads in board order prepared to apply (form, résumé, answers,
    # drafts). 0 = off: the board exactly as before
    queue_size: int = 0
    # one-click fill (ADR-0107): the board offers a bookmark that fills an
    # employer's form from your answers and stops before Submit; off = the
    # board and its server exactly as before
    autofill: bool = False

    # ------------------------------------------------------------------ checks

    def validate(self) -> None:
        if not _WINDOW_RE.match(self.window):
            raise ValueError(f"window {self.window!r}: use HH:MM-HH:MM (24 h)")
        if not _TIME_RE.match(self.at):
            raise ValueError(f"at {self.at!r}: use HH:MM (24 h)")
        bad = [d for d in self.days if d not in _DAYS]
        if bad:
            raise ValueError(f"days {bad}: use mon..sun")
        if self.tz:
            try:
                ZoneInfo(self.tz)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError(
                    f"tz {self.tz!r}: an IANA zone such as Europe/Berlin"
                ) from None
        bad = [t for t in self.types if t not in TYPES]
        if bad:
            raise ValueError(f"types {bad}: use {', '.join(TYPES)}")
        if not 0 < self.min_overlap_hours <= 12:
            raise ValueError("min_overlap_hours: more than 0, at most 12")
        if not 1 <= self.max_per_day <= 200:
            raise ValueError("max_per_day: 1 to 200")
        if not 1 <= self.max_age_days <= 90:
            raise ValueError("max_age_days: 1 to 90")
        for c in self.companies:
            kind, _, board = c.partition(":")
            if kind not in ("greenhouse", "lever", "ashby") or not re.fullmatch(
                r"[A-Za-z0-9._-]+", board
            ):
                raise ValueError(f"company {c!r}: use greenhouse|lever|ashby:<board>")
        if not 1024 <= self.port <= 65535:
            raise ValueError("port: 1024 to 65535")
        self.search.validate()
        self.goal.validate()
        if not 0 <= self.fresh_minutes <= 1440:
            raise ValueError("fresh_minutes: 0 (off) to 1440")
        if not 5 <= self.fresh_every_minutes <= 1440:
            raise ValueError("fresh_every_minutes: 5 to 1440")
        if not 0 <= self.fresh_backoff_runs <= 100:
            raise ValueError("fresh_backoff_runs: 0 (off) to 100")
        if not 1 <= self.fresh_backoff_max <= 64:
            raise ValueError("fresh_backoff_max: 1 to 64")
        for w in self.fresh_study_windows:
            study_window(w)  # raises on a bad window
        if self.sort not in SORTS:
            raise ValueError(f"sort {self.sort!r}: one of {', '.join(SORTS)}")
        if not 0 <= self.queue_size <= QUEUE_MAX:
            raise ValueError(f"queue_size: 0 (off) to {QUEUE_MAX}")
        names = [r.name.lower() for r in self.resumes]
        if len(names) != len(set(names)):
            raise ValueError("resumes: each needs its own name")

    # ------------------------------------------------------------------- views

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz or local_tz_name())

    def zone_name(self) -> str:
        return self.tz or local_tz_name()

    def window_minutes(self) -> tuple[int, int]:
        """(start, end) minutes after midnight; end may be below start (overnight)."""
        m = _WINDOW_RE.match(self.window)
        assert m
        a, b, c, d = (int(x) for x in m.groups())
        return a * 60 + b, c * 60 + d

    def window_hours(self) -> float:
        start, end = self.window_minutes()
        return ((end - start) % 1440 or 1440) / 60

    def eligible_words(self) -> list[str]:
        words = [self.country, *self.regions]
        return [w.strip().lower() for w in words if w and w.strip()]

    def to_json(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "tz": self.tz,
            "min_overlap_hours": self.min_overlap_hours,
            "any_hours": self.any_hours,
            "types": self.types,
            "keep_unknown_type": self.keep_unknown_type,
            "country": self.country,
            "regions": self.regions,
            "skills": self.skills,
            "include": self.include,
            "exclude": self.exclude,
            "languages": self.languages,
            "min_hourly_usd": self.min_hourly_usd,
            "sources": self.sources,
            "companies": self.companies,
            "at": self.at,
            "days": self.days,
            "max_per_day": self.max_per_day,
            "max_age_days": self.max_age_days,
            "company_boards_any_age": self.company_boards_any_age,
            "refetch_hours": self.refetch_hours,
            "notify": self.notify,
            "use_model": self.use_model,
            "models": self.models,
            "port": self.port,
            "chrome_profile": self.chrome_profile,
            "resumes": [r.to_json() for r in self.resumes],
            "search": self.search.to_json(),
            "goal": self.goal.to_json(),
            "sort": self.sort,
            "tailor": self.tailor,
            "tailor_dir": self.tailor_dir,
            "fresh_minutes": self.fresh_minutes,
            "fresh_every_minutes": self.fresh_every_minutes,
            "fresh_backoff_runs": self.fresh_backoff_runs,
            "fresh_backoff_max": self.fresh_backoff_max,
            "fresh_hold_during_study": self.fresh_hold_during_study,
            "fresh_study_windows": self.fresh_study_windows,
            "site_links": self.site_links,
            "site_queries": self.site_queries,
            "bookmark_boards": self.bookmark_boards,
            "auto_source_off": self.auto_source_off,
            "queue_size": self.queue_size,
            "autofill": self.autofill,
        }


def _strs(raw: dict[str, Any], key: str) -> list[str]:
    value = raw.get(key)
    return (
        [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, list)
        else []
    )


def load(paths: HubPaths) -> LeadsConfig:
    raw = read_obj(config_path(paths))
    cfg = LeadsConfig()
    if not raw:
        return cfg
    for key in (
        "window",
        "tz",
        "country",
        "at",
        "chrome_profile",
        "sort",
        "tailor_dir",
    ):
        if isinstance(raw.get(key), str):
            setattr(cfg, key, raw[key].strip())
    for key in (
        "types",
        "regions",
        "skills",
        "include",
        "exclude",
        "languages",
        "companies",
        "days",
        "site_queries",
        "fresh_study_windows",
    ):
        if key in raw:
            setattr(cfg, key, _strs(raw, key))
    for key in ("min_overlap_hours", "min_hourly_usd", "refetch_hours"):
        with contextlib.suppress(TypeError, ValueError):
            setattr(cfg, key, float(raw.get(key, getattr(cfg, key))))
    for key in (
        "max_per_day",
        "max_age_days",
        "port",
        "fresh_minutes",
        "fresh_every_minutes",
        "fresh_backoff_runs",
        "fresh_backoff_max",
        "queue_size",
    ):
        with contextlib.suppress(TypeError, ValueError):
            setattr(cfg, key, int(raw.get(key, getattr(cfg, key))))
    for key in (
        "keep_unknown_type",
        "notify",
        "use_model",
        "tailor",
        "any_hours",
        "company_boards_any_age",
        "site_links",
        "bookmark_boards",
        "auto_source_off",
        "autofill",
        "fresh_hold_during_study",
    ):
        if key in raw:
            setattr(cfg, key, bool(raw[key]))
    if isinstance(raw.get("sources"), dict):
        cfg.sources = {str(k): bool(v) for k, v in raw["sources"].items()}
    if isinstance(raw.get("models"), dict):
        cfg.models.update({str(k): str(v) for k, v in raw["models"].items() if v})
    cfg.search = SearchConfig.from_json(raw.get("search"))
    cfg.goal = GoalConfig.from_json(raw.get("goal"))
    if isinstance(raw.get("resumes"), list):
        cfg.resumes = [
            r for r in (Resume.from_json(x) for x in raw["resumes"]) if r is not None
        ]
    try:
        cfg.validate()
    except ValueError as exc:
        raise ValueError(f"{config_path(paths)}: {exc}") from None
    return cfg


def save(paths: HubPaths, cfg: LeadsConfig) -> None:
    cfg.validate()
    write_obj(config_path(paths), cfg.to_json())


def dumps(cfg: LeadsConfig) -> str:
    data = cfg.to_json()
    data["tz_in_use"] = cfg.zone_name()
    return json.dumps(data, indent=2)


def today(cfg: LeadsConfig, now: dt.datetime | None = None) -> dt.date:
    """The developer's date (laptop clock, in their zone)."""
    return (now or dt.datetime.now(cfg.zone())).astimezone(cfg.zone()).date()
