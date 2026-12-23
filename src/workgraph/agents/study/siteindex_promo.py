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
  and ``/system-design/case-study/...`` (a lesson) are not landing pages;
- a title that sells: a price per month or year, "% off", "free trial",
  "book a demo", "enroll now", "customer story", "webinar", "we raised" ...;
- a short text behind a paywall ("for paid subscribers", "unlock this
  lesson", "upgrade to premium" ...): the lesson is not on the page.
"""

from __future__ import annotations

import re
import urllib.parse

# first path segment of a marketing site's landing areas
LANDING = frozenset(
    {
        "product", "products", "platform", "features",
        "use-cases", "usecases", "industries", "industry", "compare",
        "comparison", "vs", "customers", "customer", "customer-stories",
        "success-stories", "testimonials", "events", "partners", "partner",
        "lp", "landing", "landing-pages", "offers", "deals", "store",
        "shop", "merch", "pricing", "plans",
    }
)  # fmt: skip
# any path segment that is a step of a sale or a sign-up
SALES = frozenset(
    {
        "pricing", "plans", "buy", "checkout", "cart", "enroll", "enrol",
        "enrollment", "enrolment", "webinar", "webinars", "request-demo",
        "request-a-demo", "book-a-demo", "get-a-demo", "schedule-demo",
        "free-trial", "start-free-trial", "coupon", "coupons", "discount",
        "discounts", "promo", "promos", "premium", "subscribe",
        "contact-sales", "talk-to-sales", "affiliate", "affiliates",
        "affiliate-program", "partner-program", "sponsor", "sponsors",
        "sponsorship", "advertise", "press-releases", "newsroom",
        "black-friday", "cyber-monday",
    }
)  # fmt: skip
_TITLE = re.compile(
    r"\bstarting\s+at\s+[$€£₹]|\b\d{1,2}\s?%\s+off\b|\bfree\s+trial\b|"
    r"\b(?:book|request|get|schedule)\s+a\s+demo\b|"
    r"\b(?:enroll|enrol|register|sign\s?up|buy|subscribe)\s+(?:now|today)\b|"
    r"\b(?:customer|success)\s+stor(?:y|ies)\b|\bwebinar\b|"
    r"\bcoupon\b|\bdiscount\s+code\b|\bpromo\s+code\b|\blimited[-\s]time\b|"
    r"\bblack\s+friday\b|\bcyber\s+monday\b|\bsponsored\b|\bpress\s+release\b|"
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
    r"\bunlock\s+(?:this|the\s+full|full)\b|\bupgrade\s+to\s+(?:premium|pro|paid)\b|"
    r"\bpremium\s+(?:lesson|content|members?|article)\b|\bmembers[-\s]only\b|"
    r"\bbecome\s+a\s+(?:paid\s+)?member\s+to\b|\b(?:buy|purchase)\s+(?:the|this)\s+course\b|"
    r"\bsubscribe\s+to\s+(?:read|unlock|continue|get\s+full\s+access)\b|"
    r"\bkeep\s+reading\s+with\s+a\s+\d+-day\s+free\s+trial\b",
    re.I,
)
TEASER_CHARS = 3000  # a paywalled page shows a short teaser, not the lesson


def url_why(url: str) -> str:
    segs = [s.lower() for s in urllib.parse.urlsplit(url).path.split("/") if s]
    if segs and segs[0] in LANDING:
        return f"promotional page (/{segs[0]}/)"
    hit = next((s for s in segs if s in SALES), "")
    return f"promotional page (/{hit}/)" if hit else ""


def title_why(title: str) -> str:
    t = title or ""
    m = _TITLE.search(t)
    if not m:
        return ""
    if _DESIGN.search(t):
        return ""
    return f"promotional title ({m.group(0).strip().lower()})"


def paid_why(text: str) -> str:
    body = text or ""
    if len(body) < TEASER_CHARS and _PAYWALL.search(body):
        return "paid content: only a teaser is public"
    return ""


def why(url: str, title: str = "", text: str | None = None) -> str:
    """Why the page is promotional or paid; "" when it is neither.
    ``text`` None: a link not read yet (address and anchor only)."""
    return url_why(url) or title_why(title) or (paid_why(text) if text else "")
