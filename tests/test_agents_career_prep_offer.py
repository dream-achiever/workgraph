# SPDX-License-Identifier: Apache-2.0
"""Offers side by side and the negotiation script (ADR-0081)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_prep, offer
from workgraph.agents.career import config as cfgmod


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


A = offer.make("Acme", 4_000_000, 10, 4_000_000, 4, 500_000)
B = offer.make("Beta", 4_500_000, 0, 0, 4, 0)


def test_money_math() -> None:
    assert A.bonus == 400_000
    assert A.equity_per_year == 1_000_000
    assert A.year1_cash == 4_900_000
    assert A.year1_total == 5_900_000
    assert A.annualised == 4_000_000 + 400_000 + 1_000_000 + 125_000


@pytest.mark.parametrize(
    "kw",
    [
        {"company": " ", "base": 1},
        {"company": "x", "base": 0},
        {"company": "x", "base": 1, "bonus_pct": -1},
        {"company": "x", "base": 1, "vest_years": 0},
    ],
)
def test_make_rejects_bad_numbers(kw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        offer.make(**kw)  # type: ignore[arg-type]


def test_upsert_replaces_same_company_any_case() -> None:
    got = offer.upsert([A, B], offer.make("acme", 1, currency="usd"))
    assert [o.company for o in got] == ["Beta", "acme"]
    assert got[1].currency == "USD"


def test_save_load_round_trip_is_private(paths: HubPaths) -> None:
    offer.save(paths, [A, B])
    assert offer.load(paths) == [A, B]
    assert oct(os.stat(offer.offers_path(paths)).st_mode)[-3:] == "600"


def test_script_anchors_on_best_rival_and_closes_year1_gap() -> None:
    text = "\n".join(offer.script(B, [A, B]))
    assert "To Beta:" in text
    assert "Anchor" in text and "INR 5,525,000" in text  # Acme annualised
    assert "joining bonus of INR 400,000" in text  # 4.9M - 4.5M year-1 cash
    assert "current pay" in text


def test_script_for_the_best_offer_does_not_anchor() -> None:
    text = "\n".join(offer.script(A, [A, B]))
    assert "best number" in text and "Anchor" not in text
    assert "joining bonus of" not in text  # Acme already pays more in year 1


def test_other_currencies_are_not_rivals() -> None:
    usd = offer.make("Gamma", 300_000, currency="USD")
    text = "\n".join(offer.script(usd, [A, B, usd]))
    assert "No competing offer" in text
    out = offer.compare([A, B, usd])
    assert any("different currencies" in ln for ln in out)


def test_compare_ranks_by_annualised() -> None:
    out = offer.compare([B, A])
    assert out[1].startswith("Acme") and out[2].startswith("Beta")
    assert offer.compare([]) == [
        "no offers yet (`career offer add COMPANY --base ...`)"
    ]


def _run(argv: list[str], paths: HubPaths) -> int:
    p = argparse.ArgumentParser()
    cli_prep.add_parsers(p.add_subparsers(dest="career_command"))
    return cli_prep.HANDLERS["offer"](p.parse_args(argv), paths, cfgmod.CareerConfig())


def test_cli_add_list_compare(
    paths: HubPaths, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        _run(
            [
                "offer",
                "add",
                "Acme",
                "--base",
                "40L",
                "--bonus-pct",
                "10",
                "--equity-total",
                "40L",
                "--joining",
                "5L",
            ],
            paths,
        )
        == 0
    )
    assert _run(["offer", "add", "Beta", "--base", "45L"], paths) == 0
    capsys.readouterr()
    assert _run(["offer", "list", "--json"], paths) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["company"] for r in rows] == ["Acme", "Beta"]
    assert rows[0]["year1_cash"] == 4_900_000
    assert _run(["offer", "compare"], paths) == 0
    assert "joining bonus of INR 400,000" in capsys.readouterr().out
