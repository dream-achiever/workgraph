# SPDX-License-Identifier: Apache-2.0
"""The daily pack passes its gate 7 days in a row (ADR-0104, skill
``study-daily-pack-first``): the real pipeline (``runner.generate``) builds a
pack on 7 fixed office days with a frozen clock, a fake index (your pages)
and a fake local model, and every pack passes all 8 gate checks; the study
``complete`` check agrees each evening."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import hours
from workgraph.agents.study import complete as study_complete
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import gate, models, refs, runner, screenshot
from workgraph.agents.study.packs import load_pack

# 7 office days (Mon 2026-12-07 .. Tue 2026-12-15, weekends skipped), 19:00
DAYS = [
    dt.date(2026, 12, 7),
    dt.date(2026, 12, 8),
    dt.date(2026, 12, 9),
    dt.date(2026, 12, 10),
    dt.date(2026, 12, 11),
    dt.date(2026, 12, 14),
    dt.date(2026, 12, 15),
]
CONCEPTS = [
    "Consistent hashing and virtual nodes",
    "Write-ahead logging in databases",
    "Raft leader election",
    "Bloom filters in storage engines",
    "Idempotency keys in payment APIs",
    "Backpressure in streaming pipelines",
    "Read replicas and replication lag",
]
PAGE = (
    "{c} is a design that trades simple code for predictable behaviour under load. "
    "A system that uses {c} keeps working when one node fails, so callers see "
    "fewer errors. Engineers pick {c} because the naive approach breaks at scale. "
    "The naive approach sends every request to one place, so that place "
    "becomes the bottleneck."
)
ANSWER = (
    "{c} keeps working when one node fails, so callers see fewer errors [R1].\n\n"
    "The naive approach sends every request to one place, so that place becomes "
    "the bottleneck [R1]."
)


class GateChat:
    """A local model that writes, reviews and judges like a careful one."""

    def __init__(self, concept: str) -> None:
        self.c = concept

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        c = self.c
        if "Write the study outline" in user:
            return json.dumps(
                {
                    "title": c,
                    "one_liner": f"{c} keeps a system working under load.",
                    "why_it_matters": "Senior interviews probe failure handling.",
                    "key_points": ["It removes the single bottleneck."],
                    "pitfalls": ["Treating it as free."],
                    "questions": [
                        {"q": f"What problem does {c} solve?", "level": "basic"},
                        {
                            "q": f"How does {c} behave when a node fails?",
                            "level": "senior",
                        },
                        {"q": f"When would you not use {c}?", "level": "staff"},
                    ],
                }
            )
        if "Check each numbered statement" in user:
            n = len(re.findall(r"^\d+\. ", user.split("Statements:")[-1], re.M))
            return json.dumps(
                {
                    "claims": [
                        {
                            "n": i,
                            "verdict": "supported",
                            "evidence": "R1",
                            "why": "R1 states it",
                        }
                        for i in range(1, n + 1)
                    ]
                }
            )
        if "check an interview answer" in user:
            return json.dumps({"ok": True, "issues": [], "tldr": "It stays up."})
        if "Another reviewer says" in user:
            return json.dumps({"verdicts": []})
        if "UNDERSTAND it in two minutes" in user:
            return json.dumps(
                {
                    "big_idea": f"{c} removes the single bottleneck.",
                    "problem": "Every user waits on one overloaded server.",
                    "naive": "Buy a bigger server for all the traffic.",
                    "breaks": "One machine still fails and stops everyone.",
                    "fix": f"{c} spreads the work so one failure is contained.",
                    "analogy": "Several checkout lanes in a shop.",
                    "analogy_limit": "Real lanes do not copy their queue.",
                    "keep": [
                        "Work is spread out, so one failure stays small.",
                        "A single server is a bottleneck because all waits.",
                        "Callers retry elsewhere, so errors drop quickly.",
                    ],
                    "explain_back": f"Why does {c} contain a failure?",
                }
            )
        return ANSWER.format(c=c)


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    monkeypatch.setenv("WORKGRAPH_HUB_HOME", str(tmp_path))
    (tmp_path / ".agents").mkdir()
    p = HubPaths(tmp_path)
    hours.save(p, hours.Hours(start="09:00", end="17:30"))
    return p


@pytest.fixture(autouse=True)
def _fake_index_and_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    def corpus(paths: HubPaths, concept: str, *a: Any, **k: Any) -> list[refs.Doc]:
        slug = runner.slug(concept)
        return [
            refs.Doc(
                concept, f"https://eng.example/{slug}", "site", PAGE.format(c=concept)
            ),
        ]

    monkeypatch.setattr(refs, "corpus", corpus)
    monkeypatch.setattr(screenshot, "find_browser", lambda: Path("/fake/chrome"))
    monkeypatch.setattr(screenshot, "screen", lambda: screenshot.Screen(1512, 982, 2))
    monkeypatch.setattr(
        screenshot, "shoot", lambda b, html, png, *a, **k: png.write_bytes(b"PNG")
    )
    monkeypatch.setattr(
        screenshot, "print_pdf", lambda b, html, pdf, *a, **k: pdf.write_bytes(b"%PDF")
    )


def test_the_pack_passes_its_gate_seven_days_in_a_row(
    paths: HubPaths, tmp_path: Path
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    cfg = cfgmod.StudyConfig(
        roles=["backend-senior"],
        questions=3,
        notes_paths=[str(notes)],
        notes_commit=False,
        refs_online=False,
    )
    roles = models.Roles(
        "writer", "reviewer", "", judge="judge", judge_proven=True, rounds=1
    )
    logs: list[str] = []
    for day, concept in zip(DAYS, CONCEPTS, strict=True):
        now = dt.datetime.combine(day, dt.time(19, 0))
        got = runner.generate(
            paths,
            cfg,
            roles,
            GateChat(concept),
            None,
            now,
            logs.append,
            force=True,
            concept=concept,
            day=day,
        )
        pack = load_pack(got.pack_dir)
        bad = [r for r in gate.run(pack, [], got.pack_dir) if not r.ok]
        assert not bad, f"{day}: {bad}"
        verdict = study_complete.verdict(paths, now)
        assert verdict.state == "complete", f"{day}: {verdict.why}"
    rows, streak = gate.report(paths.agents_dir / "study" / "packs")
    assert [r["ok"] for r in rows] == [True] * 7
    assert streak == gate.STREAK and gate.unlocked(paths.agents_dir / "study" / "packs")
