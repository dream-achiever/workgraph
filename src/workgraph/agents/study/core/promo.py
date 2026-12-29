# SPDX-License-Identifier: Apache-2.0
"""Promotional, marketing and paid pages: never in the website index
(ADR-0077 §39, mandatory note 2026-12-23).

Only content that fits the latest goal is indexed. Topic words alone let a
product page count: ``digitalocean.com/products/kubernetes`` ("Starting at
$12/mo", content 0.94), a vendor's customer story, a ``/compare/x-vs-y``
page, a paid lesson's teaser. ``why(url, title, text)`` names the reason a
page is promotional or paid, "" when it is not; the scorer
(``siteindex_score``) then gives it no content and no hub value, so it is
neither read for the goal nor kept in the index. A page you mark useful
(``study site mark URL useful``) still wins.

Fixed rules only (no model), from the address, the title and, for a paid
teaser, the text:

- an address whose first segment is a landing area (``/products/``,
  ``/compare/``, ``/customers/`` ...) or with any segment
  that is a sales step (``/webinar``, ``/demo``, ``/free-trial``,
  ``/coupons``, ``/enroll`` ...). ``/docs/products/...`` (documentation)
  and ``/system-design/case-study/...`` (a lesson) are not landing pages,
  and documentation (``/docs/``, ``/commands/`` ...) has no sales step:
  ``redis.io/docs/latest/commands/subscribe/`` is a command, Stripe's
  ``/docs/payments/checkout`` a payments lesson;
- a title that sells: a price per month or year, "% off", "start your free
  trial", "book a demo", "enroll now", "customer story", "webinar",
  "Black Friday deals", "we raised" ...; ``video=True`` (a recorded talk):
  "webinar" is the talk's format, not a sign-up;
- a short text behind a paywall ("for paid subscribers", "unlock this
  lesson", "upgrade to premium" ...): the lesson is not on the page.

Not promotional (false positives measured on the real index, 2026-12-23):
"Account, free trial, and refund abuse" (a fraud article), "Adopting Gradle
... a success story", "Black Friday Zipcar outage" (an incident),
``/post/black-friday/`` (a blog series), ``/blog/2014/plans/``, "let's
unlock the full potential of LLMs".
"""

from __future__ import annotations

import re
import urllib.parse
from functools import lru_cache

# first path segment of a marketing site's landing areas
LANDING = frozenset(
    {
        "product", "products", "platform", "features",
        "use-cases", "usecases", "industries", "industry", "compare",
        "comparison", "vs", "customers", "customer", "customer-stories",
        "success-stories", "testimonials", "events", "partners", "partner",
        "lp", "landing", "landing-pages", "offers", "deals", "store",
        "shop", "merch", "pricing", "plans", "subscribe", "black-friday",
        "cyber-monday",
    }
)  # fmt: skip
# any path segment that is a step of a sale or a sign-up
SALES = frozenset(
    {
        "pricing", "buy", "checkout", "cart", "enroll", "enrol",
        "enrollment", "enrolment", "webinar", "webinars", "request-demo",
        "request-a-demo", "book-a-demo", "get-a-demo", "schedule-demo",
        "free-trial", "start-free-trial", "coupon", "coupons", "discount",
        "discounts", "promo", "promos", "premium",
        "contact-sales", "talk-to-sales", "affiliate", "affiliates",
        "affiliate-program", "partner-program", "sponsor", "sponsors",
        "sponsorship", "advertise", "press-releases", "newsroom",
        # a person's paid time (igotanoffer.com, 2026-12-26)
        "resume-service", "resume-services", "interview-coaching",
        "career-coaching", "salary-negotiation-service",
    }
)  # fmt: skip
# the site's own legal pages, as the last step of the address
POLICY = frozenset(
    {
        "privacy", "privacy-policy", "privacy-notice", "privacy-statement",
        "terms", "terms-of-service", "terms-of-use", "terms-and-conditions",
        "tos", "cookie-policy", "cookies-policy", "acceptable-use-policy",
        "imprint", "impressum",
    }
)  # fmt: skip
# first path segment of documentation: its pages name commands and APIs
# ("subscribe", "checkout"), never a step of a sale
DOCS = frozenset(
    {"docs", "doc", "documentation", "reference", "manual", "commands", "api"}
)
_TITLE = re.compile(
    r"\bstarting\s+at\s+[$€£₹]|\b\d{1,2}\s?%\s+off\b|"
    r"\b(?:start|try|begin|get|claim)\s+(?:a\s+|your\s+)?(?:\d+[-\s]day\s+)?"
    r"free\s+trial\b|\b\d+[-\s]day\s+free\s+trial\b|"
    r"\b(?:book|request|get|schedule)\s+a\s+demo\b|"
    r"\b(?:enroll|enrol|register|sign\s?up|buy|subscribe)\s+(?:now|today)\b|"
    r"\bcustomer\s+(?:success\s+)?stor(?:y|ies)\b|\bsuccess\s+stories\b|"
    r"\bwebinar\b|"
    r"\bcoupon\b|\bdiscount\s+code\b|\bpromo\s+code\b|\blimited[-\s]time\b|"
    r"\b(?:black\s+friday|cyber\s+monday)\s+(?:deals?|sales?|discounts?|offers?)\b|"
    r"\bsponsored\b|\bpress\s+release\b|"
    r"\bwe\s+raised\b|\bseries\s+[a-f]\s+(?:funding|round)\b|"
    r"^\s*pricing\s*(?:[|\u2013\u2014-]|$)|[|\u2013\u2014-]\s*pricing\s*$|"
    r"\bplans\s+(?:and|&)\s+pricing\b",
    re.I,
)
# "Design a Parking Lot Pricing System", "Design a coupon system": an LLD
# problem, not a sale
_DESIGN = re.compile(r"\bdesign(?:ing)?\s+(?:\(\w+\)|an?\b)", re.I)
_PAYWALL = re.compile(
    r"\bfor\s+paid\s+subscribers\b|\bpaid\s+subscribers\s+only\b|"
    r"\bunlock\s+(?:this|the\s+full|full)\s+(?:lesson|article|post|course|"
    r"content|story|chapter|guide|video|access)\b|\bupgrade\s+to\s+(?:premium|pro|paid)\b|"
    r"\bpremium\s+(?:lesson|content|members?|article)\b|\bmembers[-\s]only\b|"
    r"\bbecome\s+a\s+(?:paid\s+)?member\s+to\b|\b(?:buy|purchase)\s+(?:the|this)\s+course\b|"
    r"\bsubscribe\s+to\s+(?:read|unlock|continue|get\s+full\s+access)\b|"
    r"\bkeep\s+reading\s+with\s+a\s+\d+-day\s+free\s+trial\b",
    re.I,
)
TEASER_CHARS = 3000  # a paywalled page shows a short teaser, not the lesson


@lru_cache(maxsize=1024)  # asked once per goal for the same link
def url_why(url: str, lesson: bool = False) -> str:
    """``lesson``: the title names a design problem ("Design a pricing
    system" at ``/lld/pricing``): a sales step in the address is its topic."""
    segs = [s.lower() for s in urllib.parse.urlsplit(url).path.split("/") if s]
    if segs and segs[0] in LANDING:
        return f"promotional page (/{segs[0]}/)"
    if lesson or (segs and segs[0] in DOCS):
        return ""
    hit = next((s for s in segs if s in SALES), "")
    if hit:
        return f"promotional page (/{hit}/)"
    last = re.sub(r"\.(?:html?|php|aspx)$", "", segs[-1]) if segs else ""
    return f"site policy page (/{last})" if last in POLICY else ""


@lru_cache(maxsize=1024)  # asked once per goal for the same link
def title_why(title: str, video: bool = False) -> str:
    """``video``: a recorded talk, where "webinar" names the format."""
    t = title or ""
    m = next(
        (m for m in _TITLE.finditer(t)
         if not (video and m.group(0).lower() == "webinar")),
        None,
    )  # fmt: skip
    if not m:
        return ""
    if _DESIGN.search(t):
        return ""
    return f"promotional title ({m.group(0).strip().lower()})"


# A paid preview: the page says it is for members (Medium's "Member-only
# story" header) and holds far fewer words than its own reading time says
# (aiadvances.org: "33 min read", 230 words; 63 of 91 pages, 2026-12-25). A
# full member post read with your session keeps its words and stays.
_MEMBER = re.compile(r"^\s*member-only\s+story\b", re.I | re.M)
_READ_TIME = re.compile(r"\b(\d{1,3})\s+min\s+read\b", re.I)
# Medium's own rate. At 200 a cut "2 min read" of 232 words passed as whole and
# was a goal page the audit called a wall (invariant I4, 2026-12-29)
WORDS_PER_MIN = 265
PREVIEW_SHARE = 0.5  # under half the words the reading time promises
MEMBER_HEAD = 400  # the header sits at the top of the page text


def preview_why(text: str) -> str:
    """A members-only page of which only a preview was read; "" otherwise."""
    body = text or ""
    if not _MEMBER.search(body[:MEMBER_HEAD]):
        return ""
    m = _READ_TIME.search(body[:1500])
    short = (
        len(body.split()) < PREVIEW_SHARE * int(m.group(1)) * WORDS_PER_MIN
        if m
        else len(body) < TEASER_CHARS
    )
    return "paid content: a members-only preview" if short else ""


# a page that sells sessions with a coach: 207 of the 382 "goal pages" of
# igotanoffer.com were its coach lists, one per company and role (2026-12-26).
# An article on mock interviews or a coach's advice has no such list.
_BOOKING = re.compile(
    r"\bpick\s+an?\s+(?:[\w-]+\s+){0,3}(?:coach|mentor|tutor)\s+to\s+get\s+started\b|"
    r"\b\d[\d,]*\s+(?:coaches|mentors|tutors)\s+available\b",
    re.I,
)
BOOKING_HEAD = 1500  # the list opens the page


def paid_why(text: str) -> str:
    body = text or ""
    if _BOOKING.search(body[:BOOKING_HEAD]):
        return "paid service: a list of coaches to book"
    if len(body) < TEASER_CHARS and _PAYWALL.search(body):
        return "paid content: only a teaser is public"
    return preview_why(body)


def why(url: str, title: str = "", text: str | None = None, video: bool = False) -> str:
    """Why the page is promotional or paid; "" when it is neither.
    ``text`` None: a link not read yet (address and anchor only);
    ``video``: a recorded talk (``title_why``)."""
    lesson = bool(_DESIGN.search(title or ""))
    return (
        url_why(url, lesson)
        or title_why(title, video)
        or (paid_why(text) if text else "")
    )
