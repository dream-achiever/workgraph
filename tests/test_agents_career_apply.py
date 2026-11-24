# SPDX-License-Identifier: Apache-2.0
"""ADR-0085: direct application forms, form fields and what to type in them."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import (
    applylink,
    board,
    formfill,
    resumes,
    runner,
    serve,
)
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads.applylink import ApplyLink
from workgraph.agents.career.leads.normalize import Lead, plain
from workgraph.agents.career.store import write_obj


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def lead(**kw: Any) -> Lead:
    base: dict[str, Any] = {
        "source": "himalayas",
        "label": "Himalayas",
        "url": "https://himalayas.app/companies/acme/jobs/ml-engineer",
        "title": "ML Engineer",
        "company": "Acme Labs",
        "id": "L1",
        "location": "Worldwide",
    }
    base.update(kw)
    return Lead(**base)


class FakeWeb:
    """URL -> JSON (or an exception); records every request."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.asked: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.asked.append(url)
        if url not in self.pages:
            raise OSError(f"404 {url}")
        return json.dumps(self.pages[url]).encode()


GH = "https://boards-api.greenhouse.io/v1/boards"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board"


# ------------------------------------------------------------------ links


def test_plain_keeps_link_targets() -> None:
    text = plain('<p>Apply <a href="https://jobs.lever.co/a/b">here</a></p>')
    assert text == "Apply here <https://jobs.lever.co/a/b>"
    escaped = plain("&lt;a href=&quot;https://x.io/j&quot;&gt;go&lt;/a&gt;")
    assert "<https://x.io/j>" in escaped
    assert plain('<a href="mailto:a@b.c">mail</a>') == "mail"


@pytest.mark.parametrize(
    ("url", "kind", "form"),
    [
        (
            "https://job-boards.eu.greenhouse.io/acme/jobs/123?gh_src=x",
            "greenhouse",
            "https://job-boards.eu.greenhouse.io/acme/jobs/123",
        ),
        (
            "https://jobs.lever.co/acme/11111111-2222-3333-4444-555555555555",
            "lever",
            "https://jobs.lever.co/acme/11111111-2222-3333-4444-555555555555/apply",
        ),
        (
            "https://jobs.ashbyhq.com/acme/11111111-2222-3333-4444-555555555555?utm_source=hn",
            "ashby",
            "https://jobs.ashbyhq.com/acme/11111111-2222-3333-4444-555555555555/application",
        ),
        (
            "https://apply.workable.com/acme/j/AB12CD/",
            "workable",
            "https://apply.workable.com/acme/j/AB12CD/apply/",
        ),
        ("https://forms.gle/abc123", "google-form", "https://forms.gle/abc123"),
    ],
)
def test_match_form(url: str, kind: str, form: str) -> None:
    hit = applylink.match_form(url)
    assert hit is not None and hit.kind == kind and hit.url == form


def test_text_link_wins_and_job_pages_without_form_do_not() -> None:
    x = lead(
        text="Read more at https://acme.com/about. Apply: <https://jobs.ashbyhq.com/acme>"
        " or https://jobs.ashbyhq.com/acme/11111111-2222-3333-4444-555555555555."
    )
    hit = applylink.from_text(x.text)
    assert hit is not None and hit.kind == "ashby" and hit.how == "linked in the post"
    assert applylink.from_text("see https://acme.com/careers") is None


def test_slugs_and_titles() -> None:
    first = applylink.slugs(
        "Invisible Technologies", "https://h.app/companies/inv/jobs/x"
    )
    assert first[0] == "inv"  # the job board's own name for the company first
    got = applylink.slugs("Invisible Technologies")
    assert "invisibletech" in got and "invisible" in got
    assert (
        len(applylink.slugs("A B C D E F", "https://h.app/companies/a-b/jobs/x")) <= 5
    )
    assert applylink.same_title(
        "AI/ML Engineer - Fully Remote | $85/hr", "AI/ML Engineer"
    )
    assert applylink.same_title("Full-Stack Engineer (Contract)", "Full-Stack Engineer")
    assert not applylink.same_title("Backend Engineer", "Frontend Engineer")


def test_company_board_needs_a_matching_name_on_greenhouse() -> None:
    web = FakeWeb(
        {
            f"{GH}/acme/jobs": {
                "jobs": [
                    {
                        "title": "ML Engineer",
                        "id": 7,
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/7",
                    }
                ]
            },
            f"{GH}/acme": {"name": "Other Company"},
            f"{GH}/acmelabs/jobs": {"jobs": []},
            f"{GH}/acmelabs": {"name": "Acme Labs"},
        }
    )
    known: dict[str, Any] = {}
    assert applylink.company_board("Acme Labs", "", web, known) == (
        "greenhouse",
        "acmelabs",
    )
    assert known["acme labs"]["verified"] is True
    # cached for a week: no new requests
    n = len(web.asked)
    applylink.company_board("Acme Labs", "", web, known)
    assert len(web.asked) == n


def test_from_company_matches_title_and_verifies_ashby(paths: HubPaths) -> None:
    job = "11111111-2222-3333-4444-555555555555"
    web = FakeWeb(
        {
            f"{ASHBY}/acme": {
                "jobs": [
                    {
                        "title": "ML Engineer",
                        "id": job,
                        "jobUrl": f"https://jobs.ashbyhq.com/acme/{job}",
                    }
                ]
            },
        }
    )
    known: dict[str, Any] = {}
    x = lead(url="https://himalayas.app/companies/acme/jobs/ml-engineer")
    hit = applylink.from_company(x, web, known)
    assert hit is not None and hit.kind == "ashby"
    assert hit.url.endswith(f"{job}/application")
    assert known["acme labs"]["verified"] is True
    write_obj(applylink.boards_path(paths), known)
    assert applylink.discovered(paths) == ["ashby:acme"]
    other = lead(title="Sales Lead", id="L2")
    assert applylink.from_company(other, web, known) is None


def test_redirects_skip_job_boards() -> None:
    x = lead(url="https://www.workingnomads.com/job/go/123")
    to_form = applylink.from_redirect(
        x,
        lambda _u: (
            "https://jobs.lever.co/a/" + "1" * 8 + "-2222-3333-4444-555555555555"
        ),
    )
    assert to_form is not None and to_form.kind == "lever"
    site = applylink.from_redirect(
        x, lambda _u: "https://acme.com/careers/1?utm_source=wn"
    )
    assert (
        site is not None
        and site.kind == "employer"
        and site.url == "https://acme.com/careers/1"
    )
    assert applylink.from_redirect(x, lambda _u: "https://himalayas.app/x") is None
    assert applylink.from_redirect(lead(), lambda _u: "https://acme.com") is None


def test_resolve_many_saves_and_marks_board_only(paths: HubPaths) -> None:
    a = lead(id="A", text="apply https://forms.gle/xyz1")
    b = lead(id="B", company="Nobody")
    found = applylink.resolve_many(paths, [a, b], FakeWeb({}), resolve=lambda _u: "")
    assert found["A"].kind == "google-form" and found["A"].direct
    assert found["B"].kind == "board" and not found["B"].direct
    assert set(applylink.load(paths)) == {"A", "B"}


# ------------------------------------------------------------------ fields


def q(label: str, *types: str, options: tuple[str, ...] = (), req: bool = True) -> Any:
    values = [{"label": o} for o in options]
    return {
        "label": label,
        "required": req,
        "fields": [{"type": t, "values": values} for t in types],
    }


SELECT = "multi_value_single_select"
YES_NO = ("Yes", "No")
AUTH_Q = "Are you legally authorized to work in the country where this role is based?"
OFFICE_Q = "How many days per week would you be available to work from the office?"
RATE_Q = "How would you rate your hands-on experience with Kafka?"
LEVELS = ("Not applicable", "Some exposure", "Solid working experience", "Expert")
GH_JOB = {
    "questions": [
        q("First Name", "input_text"),
        q("Last Name", "input_text"),
        q("Email", "input_text"),
        q("Resume/CV", "input_file", "textarea"),
        q("Cover Letter", "input_file", "textarea", req=False),
        q("LinkedIn Profile", "input_text"),
        q(RATE_Q, SELECT, options=LEVELS),
        q(OFFICE_Q, "multi_value_multi_select", options=("0", "3+")),
        q(
            "Please select the country where you will reside and work.",
            SELECT,
            options=("Brazil", "Poland"),
        ),
        q(AUTH_Q, SELECT, options=YES_NO),
        q(
            "Will you now or in the future require us to sponsor a visa?",
            SELECT,
            options=YES_NO,
        ),
        q("How did you learn about this opportunity?", "input_text"),
        q("Why do you want to work on our evals team?", "textarea", req=False),
        q("I confirm all information is accurate", SELECT, options=YES_NO),
        q("hidden", "input_hidden", req=False),
    ],
    "demographic_questions": {
        "questions": [
            {
                "label": "Gender",
                "answer_options": [
                    {"label": "Man"},
                    {"label": "Decline to self-identify"},
                ],
            }
        ]
    },
}


@pytest.fixture
def form_ctx() -> tuple[formfill.Form, formfill.Context]:
    web = FakeWeb({f"{GH}/acme/jobs/7?questions=true": GH_JOB})
    link = ApplyLink(
        "https://boards.greenhouse.io/acme/jobs/7", "greenhouse", "t", "acme", "7"
    )
    form = formfill.form_for(link, web)
    prof = {
        "name": "Asha Rao Kumar",
        "email": "a@example.com",
        "linkedin": "https://linkedin.com/in/asha",
        "country": "India",
    }
    sug = resumes.Suggestion("General", "/cv.pdf", ["kafka"], [], [], 3, [])
    cfg = lcfg.LeadsConfig(country="India", tz="Asia/Kolkata")
    ctx = formfill.Context(prof, lead(), cfg, sug, ["kafka", "python"])
    return form, ctx


def test_greenhouse_form_is_exact(
    form_ctx: tuple[formfill.Form, formfill.Context],
) -> None:
    form, _ = form_ctx
    assert form.exact and form.source.startswith("Greenhouse")
    labels = [f.label for f in form.fields]
    assert "hidden" not in labels and labels[-1] == "Gender"
    assert form.fields[3].type == "file" and form.fields[6].options[2].startswith(
        "Solid"
    )


def test_answers(form_ctx: tuple[formfill.Form, formfill.Context]) -> None:
    form, ctx = form_ctx
    formfill.suggest_answers(form, ctx)
    got = {f.label: (f.answer, f.kind) for f in form.fields}
    assert got["First Name"] == ("Asha", "profile")
    assert got["Last Name"] == ("Rao Kumar", "profile")
    assert got["LinkedIn Profile"][0] == "https://linkedin.com/in/asha"
    assert got["Resume/CV"] == ("Upload General", "resume")
    assert got["Cover Letter"][1] == "draft"
    assert got[RATE_Q] == ("Solid working experience", "choice")
    assert got[OFFICE_Q][0] == "0"
    country = next(
        f for f in form.fields if f.label.startswith("Please select the country")
    )
    assert country.answer == "" and "not offered" in country.note
    assert got[AUTH_Q][0] == "Yes"
    assert got["Will you now or in the future require us to sponsor a visa?"][0] == "No"
    assert got["How did you learn about this opportunity?"][0] == "Himalayas"
    assert got["Why do you want to work on our evals team?"][1] == "draft"
    assert got["I confirm all information is accurate"][0] == "Yes"
    assert got["Gender"][0] == "Decline to self-identify"


def test_missing_profile_values_say_how_to_set_them() -> None:
    form = formfill.Form(
        False, "usual", [formfill.Field("Phone"), formfill.Field("Hourly rate (USD)")]
    )
    ctx = formfill.Context({}, lead(pay="USD 60-120/hourly"), lcfg.LeadsConfig(), None)
    formfill.suggest_answers(form, ctx)
    assert "career profile set phone" in form.fields[0].note
    assert (
        "set: career profile set rate" in form.fields[1].note
        and "60-120" in form.fields[1].note
    )


def test_typical_fields_when_the_form_is_not_published() -> None:
    form = formfill.form_for(
        ApplyLink("https://jobs.lever.co/a/b/apply", "lever", ""), FakeWeb({})
    )
    assert not form.exact and "Lever" in form.source
    other = formfill.form_for(ApplyLink("https://acme.com", "board", ""), FakeWeb({}))
    assert "Why this role?" in [f.label for f in other.fields]


def test_draft_checks_numbers() -> None:
    def chat(model: str, system: str, user: str, n: int) -> str:
        assert "untrusted" in system and "<resume>" in user
        return "Answer: I built Kafka services handling 10K+ TPS and cut costs 45%."

    text, note = formfill.draft(
        chat, "m", "Why us?", lead(text="Kafka role"), "Kafka at 10K+ TPS"
    )
    assert text.startswith("I built") and "45" in note and "check" in note


# ----------------------------------------------------------------- profile


def test_profile_from_resume_and_set(paths: HubPaths) -> None:
    text = "ASHA RAO\nasha@example.com | P: +91 98765 43210 | GitHub | LinkedIn\nSKILLS"
    pdf = (
        b"<< /URI (https://www.linkedin.com/in/asha/) >> /URI (https://github.com/asha)"
    )
    seed = profmod.from_resume(text, pdf)
    assert seed == {
        "name": "Asha Rao",
        "email": "asha@example.com",
        "phone": "+91 98765 43210",
        "linkedin": "https://www.linkedin.com/in/asha/",
        "github": "https://github.com/asha",
    }
    assert profmod.merge_seed(paths, seed) == list(seed)
    profmod.set_value(paths, "email", "new@example.com")
    assert profmod.merge_seed(paths, seed) == []  # never overwrites
    assert profmod.load(paths)["email"] == "new@example.com"
    with pytest.raises(ValueError, match="no profile field"):
        profmod.set_value(paths, "password", "x")
    with pytest.raises(ValueError):
        profmod.set_value(paths, "rate", "lots")
    profmod.set_value(paths, "email", "")
    assert "email" not in profmod.load(paths)


# ------------------------------------------------------------- board + api


def seed_day(paths: HubPaths, tmp_path: Path) -> None:
    cv = tmp_path / "cv.md"
    cv.write_text("Kafka Python engineer, 10K TPS", encoding="utf-8")
    lcfg.save(paths, lcfg.LeadsConfig(resumes=[resumes.Resume("General", str(cv))]))
    leads = [lead(id="A", text="Kafka"), lead(id="B", title="Data Engineer")]
    write_obj(
        runner.day_path(paths, dt.date(2026, 11, 24)),
        {
            "day": "2026-11-24",
            "generated": "g",
            "new_ids": ["A", "B"],
            "leads": [x.to_json() for x in leads],
        },
    )
    links = {
        "A": ApplyLink(
            "https://forms.gle/xyz1", "google-form", "linked in the post"
        ).to_json(),
        "B": ApplyLink(leads[1].url, "board", "no direct form found").to_json(),
    }
    write_obj(applylink.links_path(paths), links)


def test_board_shows_direct_form_and_hides_board_only(
    paths: HubPaths, tmp_path: Path
) -> None:
    seed_day(paths, tmp_path)
    cfg = lcfg.load(paths)
    b = board.build(paths, cfg)
    assert [c.lead.id for c in b.new] == ["A"] and [
        c.lead.id for c in b.board_only
    ] == ["B"]
    page = board.render(b, cfg, "t")
    assert 'href="https://forms.gle/xyz1"' in page and "Apply on Google Form" in page
    assert "Board page only (1)" in page and "What to fill in" in page


def test_fill_and_draft_api(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_day(paths, tmp_path)
    profmod.set_value(paths, "name", "Asha Rao")
    data = serve.fill_data(paths, "A")
    assert data["apply"]["direct"] and data["resume"]["name"] == "General"
    names = {f["label"]: f for f in data["fields"]}
    assert names["Full name"]["answer"] == "Asha Rao"
    assert names["Why this role?"]["kind"] == "draft"
    assert "email" in data["profile_missing"]

    from workgraph.agents.career import cli as career_cli

    monkeypatch.setattr(
        career_cli,
        "try_models",
        lambda p, c: (lambda m, s, u, n: "I run Kafka at 10K TPS.", "local-m", []),
    )
    out = serve.act(paths, "draft", {"id": "A", "label": "Why this role?"})
    assert out["answer"] == "I run Kafka at 10K TPS." and "local-m" in out["note"]
    again = {f["label"]: f for f in serve.fill_data(paths, "A")["fields"]}
    assert again["Why this role?"]["answer"] == "I run Kafka at 10K TPS."  # saved
    with pytest.raises(ValueError, match="no question"):
        serve.act(paths, "draft", {"id": "A", "label": "  "})


# ------------------------------------------------------------- web search


def r(title: str, url: str) -> dict[str, str]:
    return {"title": title, "url": url, "snippet": ""}


def test_search_picks_a_form_or_the_company_site() -> None:
    from workgraph.agents.career.leads import websearch

    x = lead(title="AI Trainer", company="Micro1")
    job = "11111111-2222-3333-4444-555555555555"
    results = [
        r(
            "AI Trainer - Micro1 | Himalayas",
            "https://himalayas.app/companies/micro1/x",
        ),
        r("AI Trainer at Micro1 - Glassdoor", "https://www.glassdoor.com/job/1"),
        r("AI Trainer", f"https://jobs.ashbyhq.com/micro1/{job}"),
    ]
    hit = websearch.pick(x, results)
    assert hit is not None and hit.kind == "ashby" and hit.url.endswith("/application")
    site = [
        r("AI Trainer - Careers", "https://www.micro1.ai/jobs/ai-trainer?utm_source=g")
    ]
    hit = websearch.pick(x, site)
    assert hit is not None and hit.kind == "employer"
    assert hit.url == "https://www.micro1.ai/jobs/ai-trainer"
    assert (
        websearch.pick(x, [r("Sales Lead", "https://www.micro1.ai/jobs/sales")]) is None
    )
    assert websearch.pick(x, [r("AI Trainer", "https://other.com/ai-trainer")]) is None


def test_search_budget_and_retry_of_board_only(paths: HubPaths) -> None:
    from workgraph.agents.career.leads import websearch

    asked: list[str] = []

    def search(q: str) -> list[dict[str, str]]:
        asked.append(q)
        if "Alpha" in q:
            return [r("Data Engineer", "https://alpha.io/careers/data-engineer")]
        return []

    a = lead(id="A", company="Alpha", title="Data Engineer")
    b = lead(id="B", company="Beta", title="Data Engineer")
    # first pass without search: both board only
    first = applylink.resolve_many(paths, [a, b], FakeWeb({}), resolve=lambda _u: "")
    assert not first["A"].direct
    found = applylink.resolve_many(
        paths,
        [a, b],
        FakeWeb({}),
        resolve=lambda _u: "",
        searcher=lambda leads: websearch.find(paths, leads, search, 3),
    )
    assert found["A"].kind == "employer" and "web search" in found["A"].how
    assert found["B"].how == applylink.NOT_FOUND
    assert len(asked) == 3  # 1 for A (hit), then budget of 3 stops B's second

    # searched leads are not searched again
    def again(leads: list[Lead]) -> dict[str, ApplyLink]:
        raise AssertionError(f"searched again: {[x.id for x in leads]}")

    applylink.resolve_many(paths, [a, b], FakeWeb({}), searcher=again)


class _HttpErr(OSError):
    """Like urllib's HTTPError (an OSError with ``code``), without its file."""

    def __init__(self, code: int, msg: str = "") -> None:
        super().__init__(msg)
        self.code = code


def test_rejected_key_leaves_leads_open_and_says_so(paths: HubPaths) -> None:
    from workgraph.agents.career.leads import board as boardmod
    from workgraph.agents.career.leads import config as lcfg
    from workgraph.agents.career.leads import websearch
    from workgraph.agents.career.leads.config import SearchConfig

    calls: list[str] = []

    def rejected(q: str) -> list[dict[str, str]]:
        calls.append(q)
        raise _HttpErr(422)

    a = lead(id="A", company="Alpha", title="Data Engineer")
    b = lead(id="B", company="Beta", title="Data Engineer")
    ref = "keychain:workgraph-search/brave"
    found = applylink.resolve_many(
        paths, [a, b], FakeWeb({}), resolve=lambda _u: "",
        searcher=lambda leads: websearch.find(paths, leads, rejected, 40, key_ref=ref),
    )  # fmt: skip
    assert len(calls) == 1  # stops at the first rejection, no wasted calls
    assert not found["A"].direct and not found["B"].direct
    assert applylink.NOT_FOUND not in found["A"].how  # not "searched": retried
    msg = websearch.problem(paths)
    assert "rejected the key (HTTP 422)" in msg and f"secret set {ref}" in msg

    # the board says why; the next run with a good key searches both again
    cfg = lcfg.LeadsConfig(search=SearchConfig("brave", ref))
    assert boardmod.build(paths, cfg).search_problem == msg
    again: list[str] = []

    def works(q: str) -> list[dict[str, str]]:
        again.append(q)
        return []

    applylink.resolve_many(
        paths, [a, b], FakeWeb({}), resolve=lambda _u: "",
        searcher=lambda leads: websearch.find(paths, leads, works, 40, key_ref=ref),
    )  # fmt: skip
    assert len(again) == 4 and websearch.problem(paths) == ""
    assert applylink.load(paths)["B"].how == applylink.NOT_FOUND


def test_search_problem_messages() -> None:
    from workgraph.agents.career.leads import websearch

    def err(code: int) -> OSError:
        return _HttpErr(code, "https://x?key=SEKRET")

    assert "HTTP 401" in websearch.explain(err(401), "env:K")
    assert "quota" in websearch.explain(err(429))
    assert "SEKRET" not in websearch.explain(err(500))
    assert websearch.explain(TimeoutError()) == "web search failed: TimeoutError"


def test_make_search_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents.career.leads import websearch
    from workgraph.agents.career.leads.config import SearchConfig

    monkeypatch.setenv("WG_TEST_KEY", "sekret")
    seen: list[tuple[str, dict[str, str]]] = []

    def get(url: str, headers: dict[str, str]) -> Any:
        seen.append((url, headers))
        if "googleapis" in url:
            return {"items": [{"title": "T", "link": "https://a.io/j", "snippet": "s"}]}
        return {"web": {"results": [{"title": "T", "url": "https://b.io/j"}]}}

    g = websearch.make_search(SearchConfig("google", "env:WG_TEST_KEY", "cx1"), get)
    assert g("q") == [{"title": "T", "url": "https://a.io/j", "snippet": "s"}]
    assert "key=sekret" in seen[0][0] and "cx=cx1" in seen[0][0]
    b = websearch.make_search(SearchConfig("brave", "env:WG_TEST_KEY"), get)
    assert b("q")[0]["url"] == "https://b.io/j"
    assert seen[1][1]["X-Subscription-Token"] == "sekret"
    with pytest.raises(ValueError, match="engine id"):
        websearch.make_search(SearchConfig("google", "env:WG_TEST_KEY"), get)
    with pytest.raises(ValueError, match="no search key"):
        websearch.make_search(SearchConfig("brave", "env:WG_NOPE"), get)
    with pytest.raises(ValueError, match="off"):
        websearch.make_search(SearchConfig(), get)
    with pytest.raises(ValueError, match="keychain:SERVICE"):
        SearchConfig("brave", "plain-key-in-config").validate()
