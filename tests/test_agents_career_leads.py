# SPDX-License-Identifier: Apache-2.0
"""Career job leads (ADR-0083) and the application pipeline (G8.1).

Fixtures are small hand-made responses in the shape of each public board
API; nothing here touches the network.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import (
    board,
    classify,
    digest,
    nightfit,
    rank,
    runner,
    sources,
)
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.normalize import Lead, canonical_url, date_of, dedupe
from workgraph.agents.career.store import append_row

NOV = dt.date(2026, 11, 24)  # US and EU on standard time
JUL = dt.date(2026, 7, 15)  # US and EU on summer time


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


@pytest.fixture
def cfg() -> lcfg.LeadsConfig:
    return lcfg.LeadsConfig(
        window="20:00-02:00", tz="Asia/Kolkata", country="India", regions=["APAC"]
    )


def lead(**kw: Any) -> Lead:
    base: dict[str, Any] = {
        "source": "t",
        "label": "Test",
        "url": "https://example.com/j/1",
        "title": "Engineer",
        "company": "Acme",
    }
    base.update(kw)
    return Lead(**base)


# ------------------------------------------------------------------ config


def test_config_defaults_validate_and_round_trip(paths: HubPaths) -> None:
    cfg = lcfg.load(paths)
    assert cfg.window == "20:00-02:00" and cfg.types == ["contract", "part-time"]
    assert cfg.window_hours() == 6
    cfg.tz, cfg.country, cfg.companies = "Europe/Berlin", "Germany", ["ashby:acme"]
    lcfg.save(paths, cfg)
    again = lcfg.load(paths)
    assert again.tz == "Europe/Berlin" and again.companies == ["ashby:acme"]
    assert oct(lcfg.config_path(paths).stat().st_mode & 0o777) == "0o600"
    for bad in (
        {"window": "8pm-2am"},
        {"tz": "Mars/Base"},
        {"types": ["gig"]},
        {"companies": ["workday:acme"]},
        {"min_overlap_hours": 0},
    ):
        broken = lcfg.LeadsConfig(**bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            broken.validate()


def test_empty_tz_uses_this_macs_zone() -> None:
    cfg = lcfg.LeadsConfig()
    assert cfg.zone_name() == lcfg.local_tz_name()


# --------------------------------------------------------------- normalize


def test_canonical_url_and_dedupe_across_boards() -> None:
    assert (
        canonical_url("http://Jobs.Example.com/a/?utm_source=x&id=3#top")
        == "https://jobs.example.com/a?id=3"
    )
    a = lead(
        url="https://a.example/1?utm_medium=rss",
        title="LLM Engineer",
        company="Acme Inc",
    )
    b = lead(url="https://b.example/9", title="LLM  engineer", company="acme inc")
    c = lead(url="https://a.example/1", title="Other", company="Zed")
    out = dedupe([a, b, c])
    assert [x.url for x in out] == ["https://a.example/1"]
    assert out[0].id


def test_date_of_formats() -> None:
    assert date_of("2026-11-19T14:58:42") == "2026-11-19"
    assert date_of("2026-11-23T00:20:04+00:00") == "2026-11-23"
    assert date_of(1795501804) == date_of("1795501804") != ""
    assert date_of(1762026327616)  # milliseconds
    assert date_of("") == "" and date_of("junk") == ""


# ----------------------------------------------------------------- sources

FIX: dict[str, Any] = {
    "https://remotive.example/api": {
        "0-legal-notice": "credit us",
        "jobs": [
            {
                "url": "https://remotive.com/j/1",
                "title": "LLM Engineer",
                "company_name": "R1",
                "job_type": "contract",
                "publication_date": "2026-11-23T10:00:00",
                "candidate_required_location": "Worldwide",
                "salary": "$60/hour",
                "description": "<p>Build <b>RAG</b> agents.</p>",
                "tags": ["ai"],
                "category": "Software",
            }
        ],
    },
    "https://remoteok.example/api": [
        {"legal": "API Terms"},
        {
            "position": "Data Labeler",
            "company": "OK1",
            "url": "https://remoteok.com/j/2",
            "date": "2026-11-23T00:00:00+00:00",
            "location": "Worldwide",
            "tags": ["part time", "ai"],
            "salary_min": 20000,
            "salary_max": 30000,
            "description": "x",
        },
    ],
    "https://himalayas.example/api?limit=2": {
        "jobs": [
            {
                "title": "ML Contractor",
                "companyName": "H1",
                "employmentType": "Contractor",
                "applicationLink": "https://himalayas.app/j/3",
                "pubDate": 1795501804,
                "locationRestrictions": [],
                "timezoneRestrictions": [-5, -8],
                "description": "ml",
                "minSalary": 50,
                "maxSalary": 50,
                "salaryPeriod": "hourly",
                "currency": "USD",
            }
        ],
        "nextCursor": "abc",
    },
    "https://himalayas.example/api?limit=2&cursor=abc": {
        "jobs": [
            {
                "title": "Second Page",
                "companyName": "H2",
                "employmentType": "Part Time",
                "applicationLink": "https://himalayas.app/j/4",
            }
        ],
        "nextCursor": None,
    },
    "https://jobicy.example/api": {
        "jobs": [
            {
                "url": "https://jobicy.com/j/5",
                "jobTitle": "AI Trainer",
                "companyName": "J1",
                "jobType": ["Contract"],
                "jobGeo": "Anywhere",
                "pubDate": "2026-11-24T04:50:12+00:00",
                "jobDescription": "train",
            }
        ]
    },
    "https://nomads.example/api": [
        {
            "url": "https://www.workingnomads.com/j/6",
            "title": "Writer",
            "company_name": "N1",
            "tags": "freelance,writing",
            "location": "Worldwide",
            "pub_date": "2026-11-23T04:14:27-05:00",
            "description": "w",
        }
    ],
    "https://hn.example/stories": {
        "hits": [
            {"objectID": "100", "title": "Ask HN: Who is hiring? (November 2026)"},
            {
                "objectID": "101",
                "title": "Ask HN: Who wants to be hired? (November 2026)",
            },
            {
                "objectID": "102",
                "title": "Ask HN: Freelancer? Seeking freelancer? (November 2026)",
            },
            {"objectID": "90", "title": "Ask HN: Who is hiring? (October 2026)"},
        ]
    },
    "https://hn.algolia.com/api/v1/search?tags=comment,story_100&hitsPerPage=1000": {
        "hits": [
            {
                "objectID": "1",
                "parent_id": 100,
                "created_at": "2026-11-02T17:00:00Z",
                "comment_text": "Acme AI | LLM Engineer | REMOTE (worldwide) | "
                "Contract<p>We build agents.",
            },
            {
                "objectID": "2",
                "parent_id": 100,
                "comment_text": "Onsite Co | Backend | ONSITE NYC<p>no",
            },
            {"objectID": "3", "parent_id": 1, "comment_text": "a reply | REMOTE"},
        ]
    },
    "https://hn.algolia.com/api/v1/search?tags=comment,story_102&hitsPerPage=1000": {
        "hits": [
            {
                "objectID": "4",
                "parent_id": 102,
                "comment_text": "SEEKING FREELANCER | Beta Labs | Python RAG work | "
                "Location: remote<p>Details",
            },
            {
                "objectID": "5",
                "parent_id": 102,
                "comment_text": "SEEKING WORK | me | python",
            },
        ]
    },
}
FIX_BYTES = {
    "https://wwr.example/rss": b"""<?xml version="1.0"?><rss><channel>
<item><title>Vertican: Applied AI Engineer</title>
<region>Anywhere in the World</region><type>Contract</type>
<link>https://weworkremotely.com/j/7</link>
<pubDate>Mon, 23 Nov 2026 10:00:00 +0000</pubDate>
<description>&lt;p&gt;Async team&lt;/p&gt;</description>
<category>Back-End</category></item>
<item><title>No link</title></item></channel></rss>""",
}
COMPANY = {
    "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true": {
        "jobs": [
            {
                "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
                "title": "Research Engineer (Contract)",
                "company_name": "Acme",
                "location": {"name": "San Francisco, CA"},
                "first_published": "2026-11-20T10:00:00-04:00",
                "metadata": [
                    {"name": "Location Type", "value": "On-Site"},
                    {"name": "Domain", "value": "Research"},
                ],
                "content": "&lt;p&gt;x&lt;/p&gt;",
            }
        ]
    },
    "https://api.lever.co/v0/postings/acme?mode=json": [
        {
            "text": "AI Contractor",
            "hostedUrl": "https://jobs.lever.co/acme/1",
            "categories": {"commitment": "Contract", "location": "Remote"},
            "workplaceType": "remote",
            "createdAt": 1762026327616,
            "descriptionPlain": "Prompt engineering",
            "lists": [{"content": "<li>LLM</li>"}],
        }
    ],
    "https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=true": {
        "jobs": [
            {
                "title": "Applied AI (Part-time)",
                "jobUrl": "https://jobs.ashbyhq.com/acme/1",
                "employmentType": "PartTime",
                "location": "Remote",
                "isRemote": True,
                "publishedAt": "2026-11-05T02:20:02.702+00:00",
                "descriptionPlain": "LLM evals",
                "compensation": {"compensationTierSummary": "$80/hr"},
            },
            {
                "title": "Hidden",
                "jobUrl": "https://jobs.ashbyhq.com/acme/2",
                "isListed": False,
            },
        ]
    },
}


def fake_fetch(url: str) -> bytes:
    if url in FIX_BYTES:
        return FIX_BYTES[url]
    data = FIX.get(url, COMPANY.get(url))
    if data is None:
        raise OSError(f"404 {url}")
    return json.dumps(data).encode()


def src(kind: str, url: str, **kw: Any) -> sources.Source:
    name, label = kw.pop("name", kind), kw.pop("label", kind.title())
    return sources.Source(name=name, label=label, kind=kind, url=url, **kw)


def test_each_board_adapter_reads_its_shape() -> None:
    r = sources.remotive(src("remotive", "https://remotive.example/api"), fake_fetch)
    assert (r[0].title, r[0].types, r[0].pay, r[0].text) == (
        "LLM Engineer",
        ["contract"],
        "$60/hour",
        "Build RAG agents.",
    )
    ok = sources.remoteok(src("remoteok", "https://remoteok.example/api"), fake_fetch)
    assert (
        len(ok) == 1
        and ok[0].types == ["part-time"]
        and ok[0].pay == "$20,000-$30,000/year"
    )
    h = sources.himalayas(
        src("himalayas", "https://himalayas.example/api?limit=2", pages=3), fake_fetch
    )
    assert [x.title for x in h] == ["ML Contractor", "Second Page"]
    assert (
        h[0].tz_offsets == [-5.0, -8.0]
        and h[0].location == "Worldwide"
        and h[0].pay == "USD 50/hourly"
    )
    assert h[1].types == ["part-time"]
    j = sources.jobicy(src("jobicy", "https://jobicy.example/api"), fake_fetch)
    assert j[0].types == ["contract"] and j[0].location == "Anywhere"
    n = sources.workingnomads(
        src("workingnomads", "https://nomads.example/api"), fake_fetch
    )
    assert n[0].types == ["contract"]
    w = sources.rss(src("rss", "https://wwr.example/rss"), fake_fetch)
    assert len(w) == 1 and (w[0].company, w[0].title, w[0].types, w[0].posted) == (
        "Vertican",
        "Applied AI Engineer",
        ["contract"],
        "2026-11-23",
    )


def test_hn_keeps_remote_posts_and_freelancer_requests_only() -> None:
    got = sources.hn(src("hn", "https://hn.example/stories"), fake_fetch)
    titles = {(x.company, x.title, tuple(x.types)) for x in got}
    assert ("Acme AI", "LLM Engineer", ("contract",)) in titles
    assert ("Beta Labs", "Python RAG work", ("contract",)) in titles
    assert len(got) == 2  # onsite post, reply and SEEKING WORK are skipped
    assert all(x.url.startswith("https://news.ycombinator.com/item?id=") for x in got)


def test_company_board_adapters() -> None:
    g = sources.greenhouse(src("greenhouse", "acme"), fake_fetch)
    assert (
        g[0].location == "San Francisco, CA (On-Site)" and "Domain" not in g[0].location
    )
    assert g[0].types == ["contract"]
    lv = sources.lever(src("lever", "acme", label="Acme"), fake_fetch)
    assert (
        lv[0].types == ["contract"]
        and "LLM" in lv[0].text
        and lv[0].location == "Remote (remote)"
    )
    a = sources.ashby(src("ashby", "acme"), fake_fetch)
    assert len(a) == 1 and a[0].types == ["part-time"] and a[0].pay == "$80/hr"


def test_collect_keeps_going_when_a_source_fails() -> None:
    srcs = [
        src("remotive", "https://remotive.example/api"),
        src("jobicy", "https://down.example/api", name="down"),
        src(
            "jobicy",
            "",
            name="multi",
            urls=["https://jobicy.example/api", "https://down.example/2"],
        ),
        src("nope", "x", name="weird"),
    ]
    leads, status = sources.collect(srcs, fake_fetch)
    assert len(leads) == 2
    assert status["remotive"] == "1 leads"
    assert status["down"].startswith("error: OSError")
    assert status["multi"] == "1 leads (1 query error(s))"
    assert status["weird"].startswith("error: unknown kind")


def test_builtin_sources_and_user_companies(cfg: lcfg.LeadsConfig) -> None:
    names = {s.name for s in sources.builtin()}
    assert {
        "remotive",
        "remoteok",
        "himalayas",
        "himalayas-ai",
        "jobicy",
        "weworkremotely",
        "hn",
    } <= names
    assert all(s.kind in sources.KINDS for s in sources.builtin())
    cfg.companies = ["lever:mycorp"]
    cfg.sources = {"remoteok": False}
    on = {s.name for s in sources.enabled(cfg)}
    assert "lever:mycorp" in on and "remoteok" not in on


# ------------------------------------------------------------- eligibility


@pytest.mark.parametrize(
    ("location", "text", "ok"),
    [
        ("Worldwide", "", True),
        ("", "", True),
        ("Fully REMOTE", "", True),
        ("Remote-Friendly", "", True),
        ("India", "", True),
        ("APAC", "", True),
        ("USA", "", False),
        ("San Francisco (OnSite)", "", False),
        ("New York (Hybrid)", "", False),
        ("Worldwide", "This role is US only.", False),
        ("Worldwide", "You must be authorized to work in the US.", False),
        ("Worldwide", "Must be based in India, any city.", True),
        ("US timezones", "", True),
    ],
)
def test_eligibility(cfg: lcfg.LeadsConfig, location: str, text: str, ok: bool) -> None:
    got, why = nightfit.eligibility(lead(location=location, text=text), cfg)
    assert got is ok, why


def test_without_a_country_only_worldwide_passes() -> None:
    cfg = lcfg.LeadsConfig(tz="Asia/Kolkata")
    assert nightfit.eligibility(lead(location="India"), cfg)[0] is False
    assert nightfit.eligibility(lead(location="Anywhere in the World"), cfg)[0] is True


# --------------------------------------------------------------- night fit


def test_us_eastern_hours_fit_an_indian_evening(cfg: lcfg.LeadsConfig) -> None:
    v, why, h = nightfit.night_fit(
        lead(text="You will work EST hours with the team."), cfg, NOV
    )
    assert (v, h) == ("fit", 6.0)
    assert "19:30-03:30" in why


def test_dst_changes_the_overlap(cfg: lcfg.LeadsConfig) -> None:
    v, why, h = nightfit.night_fit(lead(text="Core hours are Eastern time."), cfg, JUL)
    assert v == "fit" and h == 6.0 and "18:30-02:30" in why
    v, _, h = nightfit.night_fit(
        lead(text="Our team works CET business hours."), cfg, JUL
    )
    assert v == "no" and h == 0.5  # 09-17 CEST = 12:30-20:30 IST: 30 min in the window


def test_european_and_indian_day_hours(cfg: lcfg.LeadsConfig) -> None:
    v, _, h = nightfit.night_fit(lead(text="Working hours CET."), cfg, NOV)
    assert (v, h) == ("partial", 1.5)
    v, _, h = nightfit.night_fit(lead(text="Office hours IST."), cfg, NOV)
    assert (v, h) == ("no", 0.0)


def test_explicit_hours_offsets_and_required_overlap(cfg: lcfg.LeadsConfig) -> None:
    v, _, h = nightfit.night_fit(lead(text="Shift is 10am-6pm EST."), cfg, NOV)
    assert v == "fit" and h == 5.5  # 20:30-04:30 IST
    v, _, h = nightfit.night_fit(lead(text="Shift is 6pm-2am EST."), cfg, NOV)
    assert v == "no" and h == 0.0  # 04:30-12:30 IST
    v, _, h = nightfit.night_fit(lead(text="Hours: 9am-1pm PST"), cfg, NOV)
    assert v == "fit" and h == 3.5  # 22:30-02:30 IST, 3.5 h >= the 3 h minimum
    v, why, h = nightfit.night_fit(
        lead(text="Need at least 5 hours overlap with PST."), cfg, NOV
    )
    assert v == "partial" and "needs 5 h" in why
    v, _, _h = nightfit.night_fit(lead(text="Team on UTC-5."), cfg, NOV)
    assert v == "fit"


def test_async_and_unknown(cfg: lcfg.LeadsConfig) -> None:
    v, why, _ = nightfit.night_fit(lead(text="We are an async-first team."), cfg, NOV)
    assert v == "async" and "async" in why
    v, _, _ = nightfit.night_fit(
        lead(text="Schedule: Flexible—you choose the hours and days."), cfg, NOV
    )
    assert v == "async"
    assert nightfit.night_fit(lead(text="Great culture."), cfg, NOV)[0] == "unknown"
    # a board offset list that already holds the developer's zone says nothing of hours
    assert nightfit.night_fit(lead(tz_offsets=[5.5, 8]), cfg, NOV)[0] == "unknown"
    assert nightfit.night_fit(lead(tz_offsets=[-5, -8]), cfg, NOV)[0] == "fit"


def test_short_zone_words_need_context(cfg: lcfg.LeadsConfig) -> None:
    assert (
        nightfit.night_fit(lead(text="PT sessions with clients."), cfg, NOV)[0]
        == "unknown"
    )
    assert nightfit.night_fit(
        lead(text="Overlap with PT time zone required."), cfg, NOV
    )[0] in ("fit", "partial")


# -------------------------------------------------------------------- rank


def test_ai_score_title_beats_body_listing() -> None:
    body_only = lead(
        title="UI Designer",
        text="We also hire LLM engineers, AI agents builders, MLOps, RAG, gen AI.",
    )
    title = lead(title="LLM Engineer (Contract)", text="Build things.")
    assert rank.ai_score(body_only)[0] < rank.AI_TIER <= rank.ai_score(title)[0]


def test_engagement_from_text_when_no_type_field() -> None:
    assert rank.engagement(
        lead(text="This is a part-time, 20 hours per week freelance role")
    ) == ["contract", "part-time"]
    assert rank.engagement(lead(types=["full-time"], text="contract")) == ["full-time"]
    assert rank.engagement(lead(text="Join us")) == []


def test_hourly_usd() -> None:
    assert rank.hourly_usd("$60/hour") == 60
    assert rank.hourly_usd("USD 40-80 per hour") == 80
    assert rank.hourly_usd("$120,000/year") == 60
    assert rank.hourly_usd("EUR 50/h") is None


def test_drop_reasons(cfg: lcfg.LeadsConfig) -> None:
    fb = rank.Feedback()
    ok = lead(engagement=["contract"], posted="2026-11-20")
    assert rank.drop_reason(ok, cfg, fb, NOV) == ""
    assert (
        rank.drop_reason(
            lead(eligible=False, eligible_why="limited to USA"), cfg, fb, NOV
        )
        == "limited to USA"
    )
    assert rank.drop_reason(lead(night="no", night_why="IST"), cfg, fb, NOV).startswith(
        "hours"
    )
    assert rank.drop_reason(lead(engagement=["full-time"]), cfg, fb, NOV).startswith(
        "type"
    )
    assert rank.drop_reason(lead(posted="2026-10-01"), cfg, fb, NOV).startswith("older")
    cfg.exclude = ["crypto"]
    assert (
        rank.drop_reason(lead(text="a crypto exchange"), cfg, fb, NOV)
        == "excluded word: crypto"
    )
    cfg.min_hourly_usd = 30
    assert rank.drop_reason(lead(pay="$20/hour"), cfg, fb, NOV).startswith("pay")
    assert rank.drop_reason(lead(pay="competitive"), cfg, fb, NOV) == ""
    cfg.keep_unknown_type = False
    assert rank.drop_reason(lead(), cfg, fb, NOV) == "type not posted"


def test_feedback_mutes_and_weights() -> None:
    votes = [
        {"company": "Spam Co", "title": "Linguist", "vote": -1, "scope": "company"},
        {"company": "Spam Co", "title": "Linguist", "vote": -1, "scope": "company"},
        {"company": "Good", "title": "LLM evals", "vote": 1},
    ]
    fb = rank.Feedback.from_votes(votes)
    assert fb.muted == {"spam co"}
    assert (
        fb.adjust(lead(title="Senior LLM Engineer"))
        > 0
        > fb.adjust(lead(title="Linguist"))
    )


def test_order_puts_ai_first(cfg: lcfg.LeadsConfig) -> None:
    fb = rank.Feedback()
    ai = rank.score(
        lead(title="AI Trainer", engagement=[], night="unknown"), cfg, fb, NOV
    )
    other = rank.score(
        lead(
            title="Designer", engagement=["contract"], night="async", night_why="async"
        ),
        cfg,
        fb,
        NOV,
    )
    assert other.score > ai.score
    assert sorted([other, ai], key=rank.order)[0] is ai


# ---------------------------------------------------------------- classify


class FakeChat:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        self.prompts.append(user)
        return self.reply


def test_model_quote_must_be_in_the_post(cfg: lcfg.LeadsConfig) -> None:
    x = lead(
        text="Our team meets daily. We work 9am-5pm Eastern Time with the US team.",
        night="unknown",
    )
    fake = FakeChat('{"quote": "You work 9am-5pm Eastern Time", "kind": "hours"}')
    assert not classify.read_hours(fake, "m", x, cfg, NOV) and x.night == "unknown"
    assert "<post>" in fake.prompts[0]
    good = FakeChat(
        '{"quote": "We work 9am-5pm Eastern Time with the US team.", "kind": "hours"}'
    )
    assert classify.read_hours(good, "m", x, cfg, NOV)
    assert x.night == "fit" and x.model == "m" and 'from "' in x.night_why


def test_model_async_label_needs_a_flexible_word(cfg: lcfg.LeadsConfig) -> None:
    x = lead(text="Hours are up to you as long as deadlines are met.", night="unknown")
    assert not classify.read_hours(
        FakeChat(
            '{"quote": "Hours are up to you as long as deadlines are met.", '
            '"kind": "async"}'
        ),
        "m",
        x,
        cfg,
        NOV,
    )
    y = lead(text="Work whenever suits you best, weekends included.", night="unknown")
    assert classify.read_hours(
        FakeChat(
            '{"quote": "Work whenever suits you best, weekends included.", '
            '"kind": "async"}'
        ),
        "m",
        y,
        cfg,
        NOV,
    )
    assert y.night == "async"
    z = lead(text="x", night="unknown")
    assert not classify.read_hours(FakeChat("not json"), "m", z, cfg, NOV)


# ------------------------------------------------------------------ runner


@pytest.fixture
def fixed_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    srcs = [
        src("remotive", "https://remotive.example/api", name="remotive"),
        src("remoteok", "https://remoteok.example/api", name="remoteok"),
        src(
            "himalayas",
            "https://himalayas.example/api?limit=2",
            name="himalayas",
            pages=2,
        ),
        src("rss", "https://wwr.example/rss", name="weworkremotely"),
        src("hn", "https://hn.example/stories", name="hn"),
        src("greenhouse", "acme", name="greenhouse:acme", ai=True),
        src("ashby", "acme", name="ashby:acme", ai=True),
    ]
    monkeypatch.setattr(sources, "enabled", lambda _cfg: srcs)


def _now(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(
        day, dt.time(19, 30), lcfg.LeadsConfig(tz="Asia/Kolkata").zone()
    )


def test_run_end_to_end(
    paths: HubPaths, cfg: lcfg.LeadsConfig, fixed_sources: None
) -> None:
    gone = {"https://remoteok.com/j/2"}
    res = runner.run(
        paths, cfg, fetch=fake_fetch, now=_now(NOV), alive=lambda u: u not in gone
    )
    titles = [x.title for x in res.new]
    assert "Research Engineer (Contract)" not in titles  # on-site
    assert "Data Labeler" not in titles and res.dead == 1
    assert titles[0] in {
        "LLM Engineer",
        "Applied AI (Part-time)",
        "Applied AI Engineer",
        "ML Contractor",
    }
    assert all(x.ai >= rank.AI_TIER for x in res.new[:3])
    data = runner.load_day(paths, NOV)
    assert data["new_ids"] and data["status"]["remotive"] == "1 leads"
    assert oct(runner.day_path(paths, NOV).stat().st_mode & 0o777) == "0o600"
    # the same day again: still new; the next day: already seen
    again = runner.run(
        paths, cfg, fetch=fake_fetch, now=_now(NOV), alive=lambda u: u not in gone
    )
    assert {x.id for x in again.new} == {x.id for x in res.new}
    later = runner.run(
        paths,
        cfg,
        fetch=fake_fetch,
        now=_now(NOV + dt.timedelta(days=1)),
        alive=lambda u: u not in gone,
    )
    assert later.new == [] and later.kept


def test_run_with_model_reads_unknown_hours(
    paths: HubPaths, cfg: lcfg.LeadsConfig, fixed_sources: None
) -> None:
    chat = FakeChat('{"quote": "", "kind": "none"}')
    res = runner.run(
        paths, cfg, fetch=fake_fetch, now=_now(NOV), model=(chat, "m"), alive=None
    )
    assert res.model == "m" and res.model_read == 0 and chat.prompts


def test_leads_found_on_an_earlier_day_get_no_model_work_again(
    paths: HubPaths, cfg: lcfg.LeadsConfig, fixed_sources: None
) -> None:
    chat = FakeChat('{"quote": "", "kind": "none"}')
    runner.run(
        paths, cfg, fetch=fake_fetch, now=_now(NOV), model=(chat, "m"), alive=None
    )
    assert chat.prompts  # day one: unknown hours are read
    again = FakeChat('{"quote": "", "kind": "none"}')
    runner.run(  # the same day again: still new, read again
        paths, cfg, fetch=fake_fetch, now=_now(NOV), model=(again, "m"), alive=None
    )
    assert again.prompts
    later = FakeChat('{"quote": "", "kind": "none"}')
    res = runner.run(
        paths, cfg, fetch=fake_fetch, now=_now(NOV + dt.timedelta(days=1)),
        model=(later, "m"), alive=None,
    )  # fmt: skip
    assert res.new == [] and res.kept and later.prompts == []


def test_votes_and_find(
    paths: HubPaths, cfg: lcfg.LeadsConfig, fixed_sources: None
) -> None:
    res = runner.run(paths, cfg, fetch=fake_fetch, now=_now(NOV), alive=None)
    first = res.new[0]
    assert runner.find_lead(paths, first.id[:5]).url == first.url
    runner.vote(paths, first.id, up=False)
    runner.vote(paths, first.id, up=False)
    other = res.new[1]  # two "Not for me" on other jobs at its company
    for n in (1, 2):
        append_row(
            runner.votes_path(paths),
            {"id": f"gone{n}", "vote": -1, "company": other.company, "title": "x"},
        )
    later = runner.run(
        paths, cfg, fetch=fake_fetch, now=_now(NOV + dt.timedelta(days=1)), alive=None
    )
    assert first.id not in {x.id for x in later.kept}  # that job, not its company
    assert other.id in {x.id for x in later.kept}  # its company is not muted
    with pytest.raises(ValueError):
        runner.find_lead(paths, "zzzz")


def test_not_for_me_hides_the_job_not_its_company() -> None:
    """ "Not for me" on jobs at a company never mutes the company: its other
    jobs still show; only the voted job is dropped."""
    votes = [
        {"id": "j1", "company": "Acme", "title": "Linguist", "vote": -1},
        {"id": "j2", "company": "Acme", "title": "Annotator", "vote": -1},
    ]
    fb = rank.Feedback.from_votes(votes)
    assert fb.muted == set() and fb.rejected == {"j1", "j2"}
    cfg = lcfg.LeadsConfig()
    voted = lead(company="Acme")
    voted.id = "j1"
    other = lead(company="Acme")
    other.id = "j3"
    assert rank.drop_reason(voted, cfg, fb, NOV) == "not for me"
    assert rank.drop_reason(other, cfg, fb, NOV) != "muted company"
    assert (
        "j1"
        not in rank.Feedback.from_votes(
            [*votes, {"id": "j1", "company": "Acme", "title": "x", "vote": 1}]
        ).rejected
    )


def test_fetch_cache_reuses_answers(tmp_path: Path) -> None:
    from workgraph.agents.career.leads import fetch

    calls: list[str] = []

    def get(url: str) -> bytes:
        calls.append(url)
        return b"x"

    f = fetch.cached(tmp_path / "c", 3600, get)
    assert f("https://a.example") == f("https://a.example") == b"x"
    assert calls == ["https://a.example"]
    stale = fetch.cached(tmp_path / "c", 0, get)
    stale("https://a.example")
    assert len(calls) == 2


def test_alive_refuses_private_hosts() -> None:
    from workgraph.agents.career.leads import fetch

    assert fetch.alive("http://127.0.0.1/admin") is False
    assert fetch.alive("file:///etc/passwd") is False


# ------------------------------------------------------------------ digest


def test_digest_escapes_and_credits(cfg: lcfg.LeadsConfig) -> None:
    x = lead(
        title="<script>x</script> LLM",
        label="Remotive",
        ai=0.9,
        night="fit",
        night_why="w",
        engagement=["contract"],
        score=80,
        id="abc",
    )
    page = board.render(
        board.Board(
            day="2026-11-24", today="2026-11-24", new=[board.Card(x, "2026-11-24")]
        ),
        cfg,
        "tok",
    )
    assert (
        "<script>x" not in page and "&lt;script&gt;" in page and "via Remotive" in page
    )
    md = digest.markdown(
        "2026-11-24",
        cfg,
        [x],
        {
            "fetched": 3,
            "status": {"b": "error: OSError: down"},
            "dropped": {"location limit": 4},
        },
    )
    assert (
        "**AI**" in md
        and "via Remotive" in md
        and "location limit 4" in md
        and "Sources with errors" in md
    )
    title, body = digest.notification([x]) or ("", "")
    assert "1 new (1 AI)" in title and "LLM" in body
    assert digest.notification([]) is None


# ---------------------------------------------------------------- pipeline


def test_pipeline_add_move_note_due_funnel(paths: HubPaths) -> None:
    job, created = pipeline.add(
        paths,
        title="LLM Eng",
        company="Acme",
        url="https://x/1",
        due="2026-11-24",
        next_action="apply",
    )
    assert created and job["stage"] == "lead"
    assert (
        pipeline.add(paths, title="LLM Eng", company="Acme", url="https://x/1")[1]
        is False
    )
    pipeline.move(
        paths, job["id"][:4], "applied", next_action="follow up", due="2026-11-30"
    )
    pipeline.note(paths, job["id"], "sent CV")
    data = pipeline.load(paths)
    j = pipeline.find(data, job["id"])
    assert j["stage"] == "applied" and j["notes"][0]["text"] == "sent CV"
    assert (
        pipeline.due(paths, NOV) == []
        and len(pipeline.due(paths, dt.date(2026, 12, 1))) == 1
    )
    assert (
        pipeline.funnel(paths)["lead"] == 1 and pipeline.funnel(paths)["applied"] == 1
    )
    with pytest.raises(ValueError):
        pipeline.move(paths, job["id"], "hired")
    with pytest.raises(ValueError):
        pipeline.add(paths, title="", company="x")


# --------------------------------------------------------------------- CLI


def _cli(paths: HubPaths, *argv: str) -> tuple[int, str]:
    from workgraph.__main__ import build_parser
    from workgraph.agents.career import cli

    args = build_parser().parse_args(["agents", "career", *argv])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = cli.cmd_career(args, paths)
    return rc, out.getvalue()


def test_cli_config_run_list_promote_vote_jobs(
    paths: HubPaths,
    fixed_sources: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.career.leads import fetch

    monkeypatch.setattr(career_cli, "try_models", lambda *_: None)
    monkeypatch.setattr(fetch, "cached", lambda *_a, **_k: fake_fetch)
    resume = tmp_path / "cv.txt"
    resume.write_text(
        "Python, Kafka, Kubernetes, LangChain and RAG at a payments company"
    )
    rc, out = _cli(
        paths,
        "leads",
        "config",
        "--window",
        "20:00-02:00",
        "--tz",
        "Asia/Kolkata",
        "--country",
        "India",
        "--skills-from-resume",
        str(resume),
    )
    assert rc == 0 and '"country": "India"' in out and "kafka" in out
    rc, out = _cli(paths, "leads", "run", "--no-links")
    assert rc == 0 and "# Job leads" in out and "new (" in out
    rc, out = _cli(paths, "leads", "list", "--json")
    rows = json.loads(out)
    assert rows and rows[0]["url"].startswith("https://")
    rc, out = _cli(paths, "leads", "show", rows[0]["id"])
    assert rows[0]["title"] in out
    rc, out = _cli(paths, "leads", "promote", rows[0]["id"])
    assert rc == 0 and "added" in out
    rc, out = _cli(paths, "leads", "promote", rows[0]["id"])
    assert "already in pipeline" in out
    assert _cli(paths, "leads", "vote", rows[0]["id"], "up")[0] == 0
    assert _cli(paths, "leads", "vote", rows[1]["id"], "down")[0] == 0
    assert runner.rejected_ids(paths) == {rows[1]["id"]}
    rc, out = _cli(paths, "leads", "vote", rows[1]["id"], "clear")
    assert rc == 0 and "cleared 1 down vote" in out
    assert runner.rejected_ids(paths) == set()
    rc, out = _cli(paths, "jobs", "list")
    assert rows[0]["title"] in out and "next: apply" in out
    jid = out.split()[0]
    assert _cli(paths, "jobs", "move", jid, "applied", "--due", "2026-11-25")[0] == 0
    rc, out = _cli(paths, "leads", "stats")
    assert "pipeline: lead 1 → applied 1" in out
    rc, out = _cli(paths, "leads", "sources", "--off", "remoteok")
    assert rc == 0 and "off  remoteok" in out
    assert _cli(paths, "leads", "sources", "--off", "nope")[0] == 1
    rc, out = _cli(paths, "status")
    assert "job leads: last run" in out and "pipeline:" in out


def test_cli_schedule_print_and_install(paths: HubPaths) -> None:
    _rc, out = _cli(paths, "leads", "schedule", "print")
    job = json.loads(out)
    assert job["name"] == "career-leads" and "network" in job["requires"]
    assert job["steps"][0]["argv"][-3:] == ["run", "--notify", "--quiet"]
    assert _cli(paths, "leads", "schedule", "install")[0] == 0
    from workgraph.agents.schedule.model import load_jobs

    assert "career-leads" in load_jobs(paths)
    assert _cli(paths, "leads", "schedule", "remove")[0] == 0
    assert "career-leads" not in load_jobs(paths)


def test_brief_and_reminders_show_leads_and_follow_ups(paths: HubPaths) -> None:
    from workgraph.agents.brief import facts
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.career.store import write_obj

    today = dt.date.today()
    write_obj(
        runner.day_path(paths, today),
        {"day": today.isoformat(), "new_ids": ["a", "b"], "leads": []},
    )
    pipeline.add(
        paths,
        title="T",
        company="C",
        url="u",
        due=today.isoformat(),
        next_action="email",
    )
    items = facts._career_items(paths)
    assert items[0].text == "2 new job lead(s) today"
    assert any("follow up T at C" in i.text for i in items)
    assert any(
        "follow up: email for T" in r for r in career_cli.reminders(paths, today)
    )
    rendered = facts.render_facts(facts.Facts(generated="now", hub=items))
    assert "Job leads and application follow-ups" in rendered
    assert "2 new job lead(s) today" in rendered


def test_leads_metrics(paths: HubPaths) -> None:
    from types import SimpleNamespace

    from workgraph.agents.career import metrics
    from workgraph.agents.career.store import append_row, write_obj

    ctx = SimpleNamespace(paths=paths)
    assert metrics.leads_metrics(ctx)["hours_reasoned_share"] is None
    write_obj(
        runner.day_path(paths, NOV),
        {
            "new_ids": ["a", "b"],
            "dead": 2,
            "status": {"x": "3 leads", "y": "error: z"},
            "leads": [{"id": "a", "night": "fit"}, {"id": "b", "night": "unknown"}],
        },
    )
    append_row(runner.votes_path(paths), {"id": "a", "vote": -1})
    m = metrics.leads_metrics(ctx)
    assert m == {
        "hours_reasoned_share": 0.5,
        "down_vote_share": 1.0,
        "dead_link_share": 0.5,
        "source_error_share": 0.5,
    }


def test_career_folder_stays_out_of_backup() -> None:
    from workgraph.agents import backup

    assert ".agents/career/" in backup.NEVER_DIRS
    assert os.sep  # leads, pipeline and votes live under ~/.agents/career


def test_leads_job_runs_on_its_days_and_respects_quiet_hours(tmp_path: Path) -> None:
    from workgraph.agents.career import cli_leads

    cfg = lcfg.LeadsConfig(at="11:30", days=["mon", "tue", "wed", "thu", "fri"])
    cfg.validate()
    job = cli_leads.leads_job(cfg)
    assert job.at == ["11:30"] and job.days == cfg.days and job.on == []
    assert job.quiet_hours
    with pytest.raises(ValueError, match="days"):
        lcfg.LeadsConfig(days=["funday"]).validate()


def test_leads_job_waits_for_model_hours_unless_any_hours() -> None:
    from workgraph.agents.career import cli_leads

    assert cli_leads.leads_job(lcfg.LeadsConfig()).models is True  # as before
    assert cli_leads.leads_job(lcfg.LeadsConfig(any_hours=True)).models is False


def test_leads_run_asks_no_model_when_model_hours_are_closed(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.career import cli_leads

    asked: list[str] = []
    monkeypatch.setattr(cli_leads, "models_open", lambda _p: False)
    monkeypatch.setattr(
        career_cli, "try_models", lambda *_a: asked.append("model") or None
    )
    monkeypatch.setattr(
        cli_leads.runner, "run", lambda *_a, **_k: (_ for _ in ()).throw(StopIteration)
    )
    args = argparse.Namespace(no_model=False, no_links=True, quiet=True)
    with pytest.raises(StopIteration):
        cli_leads._run(args, paths, lcfg.LeadsConfig(), None)
    assert asked == []
    monkeypatch.setattr(cli_leads, "models_open", lambda _p: True)
    with pytest.raises(StopIteration):
        cli_leads._run(args, paths, lcfg.LeadsConfig(), None)
    assert asked == ["model"]


def test_builtin_sources_search_inference_and_forward_deployed_roles() -> None:
    from workgraph.agents.career.leads import sources as _sources

    names = {s.name: s for s in _sources.builtin()}
    search = names["himalayas-inference-fde"]
    assert search.kind == "himalayas"
    urls = " ".join(search.urls)
    assert "q=inference" in urls and "q=forward%20deployed" in urls
    for b in ("ashby:baseten", "ashby:cerebras", "lever:palantir", "ashby:cognition"):
        assert names[b].ai


def test_company_board_post_kept_however_old_only_when_the_setting_is_on() -> None:
    import datetime as _dt

    from workgraph.agents.career.leads import config as _cfg
    from workgraph.agents.career.leads import rank as _rank
    from workgraph.agents.career.leads.normalize import Lead as _Lead

    today = _dt.date(2026, 12, 13)
    fb = _rank.Feedback.from_votes([])

    def lead(source: str) -> _Lead:
        return _Lead(
            source=source, label="X", url=f"https://x/{source}", title="Engineer",
            company="Acme", posted="2026-10-01",
        )  # fmt: skip

    off = _cfg.LeadsConfig()
    assert off.company_boards_any_age is False
    for src in ("greenhouse:acme", "himalayas"):  # default: age rule as before
        assert _rank.drop_reason(lead(src), off, fb, today) == "older than 14 days"
    on = _cfg.LeadsConfig(company_boards_any_age=True)
    for src in ("greenhouse:acme", "lever:acme", "ashby:acme"):
        assert _rank.drop_reason(lead(src), on, fb, today) == ""
    assert _rank.drop_reason(lead("himalayas"), on, fb, today) == "older than 14 days"
    assert on.to_json()["company_boards_any_age"] is True
