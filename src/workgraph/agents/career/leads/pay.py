# SPDX-License-Identifier: Apache-2.0
"""Best posted pay as an estimated USD hourly rate, to sort leads by money.

Reads the pay field and the post text: hourly, monthly and yearly amounts,
ranges (the top end counts), ``k`` and Indian ``LPA`` (lakh per annum), in
USD, EUR, GBP, CAD or INR. A year is 2000 hours, a month 1/12 of a year.
Other currencies use the rough rates in ``keywords.toml`` ``[fx]`` (edit
them there), so the number is an estimate for ranking, shown with ``~``.
Company money ("$42 billion", "valued at $7.3B") is skipped.

``rank.hourly_usd`` (USD only) still drives the ``min_hourly_usd`` filter.
"""

from __future__ import annotations

import re

from workgraph.agents.career.leads.normalize import Lead

HOURS_PER_YEAR = 2000.0
_CUR = r"(?P<cur>US\$|USD|\$|EUR|€|GBP|£|CAD|C\$|INR|₹|Rs\.?)"
_NUM = r"\d[\d,]*(?:\.\d+)?\s*(?:k|K|LPA|lpa|lakhs?)?"
_MONEY = re.compile(
    _CUR + r"\s?(?P<a>" + _NUM + r")"
    r"(?:\s*(?:-|\u2013|\u2014|to)\s*(?:US\$|USD|\$|EUR|€|GBP|£|CAD|C\$|INR|₹)?\s?(?P<b>"
    + _NUM
    + r"))?"
    r"(?P<tail>[^.\n]{0,40})"
)
_BIG = re.compile(r"(?i)^\s*(million|billion|bn|[mb]\b)")
_HOUR = re.compile(
    r"(?i)^\s*(\(?gross[^)]*\)?\s*)?(/\s*h(ou)?r\b|per hour|an hour|hourly|/h\b)"
)
_MONTH = re.compile(
    r"(?i)^\s*(\(?gross[^)]*\)?\s*)?(/\s*mo(nth)?\b|per month|a month|monthly)"
)
_YEAR = re.compile(
    r"(?i)^\s*(usd\s*)?(/\s*(yr|year|annual|annum)\b|per (year|annum)|a year|"
    r"annual|annually|yearly)"
)
_CODE = {"US$": "usd", "USD": "usd", "$": "usd", "EUR": "eur", "€": "eur",
         "GBP": "gbp", "£": "gbp", "CAD": "cad", "C$": "cad", "INR": "inr",
         "₹": "inr", "Rs": "inr", "Rs.": "inr"}  # fmt: skip


def _fx() -> dict[str, float]:
    from workgraph.agents.career.leads.rank import words

    table = words().get("fx") or {}
    return {"usd": 1.0, **{str(k): float(v) for k, v in table.items()}}


def _amount(raw: str) -> float:
    s = raw.strip().replace(",", "")
    mult = 1.0
    low = s.lower()
    if low.endswith(("lpa", "lakh", "lakhs")):
        mult, s = 100_000.0, re.sub(r"(?i)\s*(lpa|lakhs?)$", "", s)
    elif low.endswith("k"):
        mult, s = 1000.0, s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return 0.0


def _hourly(m: re.Match[str], fx: dict[str, float]) -> float | None:
    tail = m.group("tail") or ""
    if _BIG.match(tail):
        return None
    top = _amount(m.group("b") or m.group("a"))
    rate = fx.get(_CODE.get(m.group("cur"), "usd"), 0.0)
    if not top or not rate:
        return None
    usd = top * rate
    lpa = re.search(r"(?i)lpa|lakh", m.group(0))
    if _HOUR.match(tail):
        hourly = usd
    elif _MONTH.match(tail):
        hourly = usd * 12 / HOURS_PER_YEAR
    elif _YEAR.match(tail) or lpa or top >= 20_000:
        hourly = usd / HOURS_PER_YEAR
    else:
        return None  # a bare small number: no unit, no guess
    return hourly if 1 <= hourly <= 2000 else None


def best_hourly(pay: str, text: str = "") -> float | None:
    """Highest pay found, as estimated USD per hour; None when none is posted."""
    fx = _fx()
    found = [
        h
        for src in (pay, text[:6000])
        for m in _MONEY.finditer(src or "")
        if (h := _hourly(m, fx)) is not None
    ]
    return round(max(found), 1) if found else None


def apply(lead: Lead) -> float | None:
    lead.pay_hourly = best_hourly(lead.pay, lead.text) or 0.0
    return lead.pay_hourly or None
