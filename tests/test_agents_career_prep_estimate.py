# SPDX-License-Identifier: Apache-2.0
"""Back-of-envelope estimates for design rounds (ADR-0081)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_prep, estimate
from workgraph.agents.career import config as cfgmod

BASE = estimate.Inputs(dau=100e6, reads_per_user=50, writes_per_user=2, payload_kb=1)


def _by_key(figs: list[estimate.Figure]) -> dict[str, float]:
    return {f.key: f.value for f in figs}


def test_compute_known_numbers() -> None:
    got = _by_key(estimate.compute(BASE))
    assert got["read_qps"] == pytest.approx(100e6 * 50 / 86_400)
    assert got["read_qps_peak"] == pytest.approx(got["read_qps"] * 3)
    assert got["write_qps"] == pytest.approx(2314.8, rel=1e-3)
    assert got["egress"] == pytest.approx(got["read_qps"] * 1000)
    assert got["storage_day"] == pytest.approx(200e9)
    assert got["storage_total"] == pytest.approx(200e9 * 365 * 3)
    # peak (57.9k + 2.3k) x 3 = 180.6k QPS over 5k per node
    assert got["servers"] == 37


def test_every_line_shows_its_formula() -> None:
    lines = estimate.report(estimate.compute(BASE))
    assert len(lines) == 10 and all(" = " in ln for ln in lines)
    assert any("219 TB" in ln for ln in lines)


@pytest.mark.parametrize(
    "bad",
    [
        estimate.Inputs(0, 1, 1, 1),
        estimate.Inputs(1, -1, 1, 1),
        estimate.Inputs(1, 1, 1, 1, replication=0),
        estimate.Inputs(1, 1, 1, 1, peak=0.5),
        estimate.Inputs(1, 1, 1, 1, node_qps=0),
    ],
)
def test_bad_inputs(bad: estimate.Inputs) -> None:
    with pytest.raises(ValueError):
        estimate.compute(bad)


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("100M", 100e6),
        ("2.5k", 2500),
        ("1,000,000", 1e6),
        ("3e6", 3e6),
        ("30L", 3e6),
        ("1cr", 1e7),
        ("42", 42),
    ],
)
def test_parse_count(raw: str, want: float) -> None:
    assert estimate.parse_count(raw) == pytest.approx(want)


def test_parse_count_rejects_junk() -> None:
    with pytest.raises(ValueError):
        estimate.parse_count("lots")


def test_human_units() -> None:
    assert estimate.human(57_870) == "57.9k"
    assert estimate.human_bytes(219e12) == "219 TB"
    assert estimate.human_bytes(512) == "512 B"


def test_claims_reads_units_and_kinds() -> None:
    text = (
        "About 60k QPS of reads, 2 TB a day, egress 50 MB/s or 1 Gbps, "
        "and 1,000,000 req/s at most on 10 servers. 3 million QPS later."
    )
    got = [(c["text"], c["value"], c["kind"]) for c in estimate.claims(text)]
    assert got == [
        ("60k QPS", 60e3, "qps"),
        ("2 TB", 2e12, "storage"),
        ("50 MB/s", 50e6, "bandwidth"),
        ("1 Gbps", 125e6, "bandwidth"),
        ("1,000,000 req/s", 1e6, "qps"),
        ("10 servers", 10, "servers"),
        ("3 million QPS", 3e6, "qps"),
    ]


def test_check_flags_figures_off_by_more_than_3x() -> None:
    figs = estimate.compute(BASE)
    got = {
        c["text"]: c for c in estimate.check("60k QPS, 2 TB, 50 MB/s, 10 nodes", figs)
    }
    assert got["60k QPS"]["ok"] is True and got["60k QPS"]["nearest"] == "read_qps"
    assert got["2 TB"]["ok"] is False and got["2 TB"]["nearest"] == "storage_day"
    assert got["2 TB"]["ratio"] == 10.0
    assert got["50 MB/s"]["ok"] is True
    assert got["10 nodes"]["ok"] is False and got["10 nodes"]["expected"] == "37"
    # within 3x of the total storage is fine
    assert estimate.check("200 TB", figs)[0]["ok"] is True
    assert estimate.check("nothing numeric here", figs) == []


def _run(
    argv: list[str], capsys: pytest.CaptureFixture[str], tmp: Path
) -> tuple[int, str]:
    p = argparse.ArgumentParser()
    cli_prep.add_parsers(p.add_subparsers(dest="career_command"))
    args = p.parse_args(argv)
    code = cli_prep.HANDLERS["estimate"](args, HubPaths(tmp), cfgmod.CareerConfig())
    return code, capsys.readouterr().out


FLAGS = [
    "--dau",
    "100M",
    "--reads-per-user",
    "50",
    "--writes-per-user",
    "2",
    "--payload-kb",
    "1",
]


def test_cli_report_and_check(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, out = _run(["estimate", *FLAGS], capsys, tmp_path)
    assert code == 0 and "Read QPS (avg)" in out and "Servers" in out
    code, out = _run(
        ["estimate", "check", "about 5 TB per day", *FLAGS], capsys, tmp_path
    )
    assert code == 1 and "OFF" in out and "200 GB" in out
    code, out = _run(["estimate", "--json", *FLAGS], capsys, tmp_path)
    assert json.loads(out)[0]["key"] == "read_qps"


def test_cli_needs_the_inputs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="--dau"):
        _run(["estimate", "--reads-per-user", "1"], capsys, tmp_path)
