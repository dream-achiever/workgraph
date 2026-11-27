# SPDX-License-Identifier: Apache-2.0
"""Job offers side by side and a negotiation script (ADR-0081).

``career offer add COMPANY --base B --bonus-pct P --equity-total E`` keeps
offers in ``~/.agents/career/offers.json`` (private, 0600); one offer per
company, a second ``add`` replaces it. ``compare`` shows year-1 cash and the
annualised total, and writes a script by fixed rules: anchor on the best
competing number, close a year-1 gap with a joining bonus, and never say your
current pay first. Offers in different currencies are never compared.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.career import store
from workgraph.agents.context import HubPaths


@dataclass(frozen=True)
class Offer:
    company: str
    base: float
    bonus_pct: float = 0.0
    equity_total: float = 0.0
    vest_years: int = 4
    joining: float = 0.0
    currency: str = "INR"
    added: str = ""

    @property
    def bonus(self) -> float:
        return self.base * self.bonus_pct / 100

    @property
    def equity_per_year(self) -> float:
        return self.equity_total / self.vest_years

    @property
    def year1_cash(self) -> float:
        """Base, target bonus and joining bonus (equity not counted as cash)."""
        return self.base + self.bonus + self.joining

    @property
    def year1_total(self) -> float:
        return self.year1_cash + self.equity_per_year

    @property
    def annualised(self) -> float:
        """Per-year value over the vesting period; the joining bonus spread."""
        return (
            self.base
            + self.bonus
            + self.equity_per_year
            + self.joining / self.vest_years
        )


def offers_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "offers.json"


def make(
    company: str,
    base: float,
    bonus_pct: float = 0.0,
    equity_total: float = 0.0,
    vest_years: int = 4,
    joining: float = 0.0,
    currency: str = "INR",
    now: dt.datetime | None = None,
) -> Offer:
    if not company.strip():
        raise ValueError("company is empty")
    if base <= 0:
        raise ValueError("--base must be above 0")
    if min(bonus_pct, equity_total, joining) < 0:
        raise ValueError("bonus, equity and joining bonus cannot be negative")
    if vest_years < 1:
        raise ValueError("--vest-years must be at least 1")
    return Offer(
        company.strip(),
        float(base),
        float(bonus_pct),
        float(equity_total),
        int(vest_years),
        float(joining),
        currency.strip().upper() or "INR",
        store.now_iso(now),
    )


def load(paths: HubPaths) -> list[Offer]:
    raw = store.read_obj(offers_path(paths)).get("offers") or []
    out = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        try:
            out.append(Offer(**{k: row[k] for k in row if k in Offer.__annotations__}))
        except TypeError:
            continue
    return out


def save(paths: HubPaths, offers: list[Offer]) -> None:
    store.write_obj(offers_path(paths), {"offers": [asdict(o) for o in offers]})


def upsert(offers: list[Offer], new: Offer) -> list[Offer]:
    """``offers`` with ``new`` added, replacing the same company (any case)."""
    key = new.company.lower()
    return [o for o in offers if o.company.lower() != key] + [new]


def money(value: float, currency: str) -> str:
    return f"{currency} {value:,.0f}"


def ranked(offers: list[Offer]) -> list[Offer]:
    return sorted(offers, key=lambda o: (o.currency, -o.annualised, o.company))


def table(offers: list[Offer]) -> list[str]:
    head = f"{'company':18} {'year-1 cash':>18} {'year-1 total':>18} {'annualised':>18}"
    rows = [head]
    for o in ranked(offers):
        rows.append(
            f"{o.company[:18]:18} {money(o.year1_cash, o.currency):>18} "
            f"{money(o.year1_total, o.currency):>18} "
            f"{money(o.annualised, o.currency):>18}"
        )
    return rows


def script(target: Offer, offers: list[Offer]) -> list[str]:
    """What to say to ``target``'s recruiter, from the other offers."""
    rivals = [
        o
        for o in offers
        if o.currency == target.currency and o.company.lower() != target.company.lower()
    ]
    cur = target.currency
    lines = [f"To {target.company}:"]
    if not rivals:
        lines.append(
            "  No competing offer in the same currency: ask what flexibility there is "
            "on base and a joining bonus, and give no number first."
        )
    else:
        best = max(rivals, key=lambda o: o.annualised)
        gap = best.annualised - target.annualised
        cash = max(rivals, key=lambda o: o.year1_cash)
        y1gap = cash.year1_cash - target.year1_cash
        if gap > 0:
            lines.append(
                f'  Anchor: "I have an offer worth about {money(best.annualised, cur)} '
                f"a year. I prefer {target.company}; can you close the "
                f'{money(gap, cur)} gap?"'
            )
        else:
            lines.append(
                f"  You hold the best number ({money(target.annualised, cur)} a year). "
                "Ask for a small improvement and a quick decision; do not overplay it."
            )
        if y1gap > 0:
            lines.append(
                f"  Year 1 pays {money(y1gap, cur)} less cash than {cash.company}: "
                f"ask for a joining bonus of {money(y1gap, cur)} to close it."
            )
    lines.append(
        '  If asked your current pay: "I would rather focus on what the role is '
        'worth; my competing offers are where my expectation comes from."'
    )
    lines.append("  Get the final numbers in writing before you say yes.")
    return lines


def compare(offers: list[Offer]) -> list[str]:
    """The table, then a script for each offer."""
    if not offers:
        return ["no offers yet (`career offer add COMPANY --base ...`)"]
    out = table(offers)
    if len({o.currency for o in offers}) > 1:
        out.append("(different currencies: each is compared only with its own)")
    for o in ranked(offers):
        out.append("")
        out.extend(script(o, offers))
    return out


def as_rows(offers: list[Offer]) -> list[dict[str, Any]]:
    return [
        {
            **asdict(o),
            "year1_cash": o.year1_cash,
            "year1_total": o.year1_total,
            "annualised": o.annualised,
        }
        for o in ranked(offers)
    ]
