# SPDX-License-Identifier: Apache-2.0
"""A complete check for every scheduled job without its own (ADR-0104 §5):
the job's output contract at its last run's end, a known skip reason, or the
exact gap; ``health status`` prints one line per job."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import e2e_hub
from workgraph.agents.context import HubPaths
from workgraph.agents.health import job_complete
from workgraph.agents.schedule.model import Job, Step, save_jobs, save_state

END = "2026-12-18T10:05:00"


def _job(paths: HubPaths, name: str = "mine", **kw: Any) -> Job:
    out = paths.home / "out.md"
    kw.setdefault("writes", [{"path": str(out), "min_bytes": 1}])
    return Job(name=name, steps=[Step(["true"], 60)], **kw)


def _ran(status: str = "ok", **kw: Any) -> dict[str, Any]:
    return {"last_status": status, "last_start": END, "last_end": END, **kw}


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def test_whole_output_is_complete_and_a_broken_one_names_the_gap(
    paths: HubPaths,
) -> None:
    job = _job(paths)
    (paths.home / "out.md").write_text("done")
    assert job_complete.verdict(paths, job, _ran()).state == "complete"
    (paths.home / "out.md").write_text("")
    v = job_complete.verdict(paths, job, _ran())
    assert v.state == "incomplete"
    assert v.why == "output-invalid: " + str(paths.home / "out.md") + (
        ": out.md holds 0 B, wants >= 1"
    )
    # an `incomplete` run is judged by the same contract, not by its status
    (paths.home / "out.md").unlink()
    v = job_complete.verdict(paths, job, _ran("incomplete"))
    assert v.state == "incomplete" and v.why.startswith("output-missing: ")


@pytest.mark.parametrize(
    ("job_kw", "js", "want"),
    [
        ({"enabled": False}, _ran(), ("skipped", "disabled")),
        ({}, {}, ("incomplete", "never ran")),
        ({}, _ran("failed", last_exit=2), ("incomplete", "last run failed (exit 2)")),
        (
            {},
            _ran("deferred", last_skip_reason="network: no default route"),
            ("skipped", "network: no default route"),
        ),
        (
            {},
            _ran("deferred", last_skip_reason="felt like it"),
            ("incomplete", "deferred for an unknown reason: felt like it"),
        ),
        ({}, _ran("deferred"), ("incomplete", "deferred without a reason")),
        (
            {"writes": []},
            _ran(),
            (
                "incomplete",
                "no output contract (set one: workgraph agents schedule "
                "contract mine --writes PATH)",
            ),
        ),
    ],
)
def test_every_state_has_a_known_reason(
    paths: HubPaths,
    job_kw: dict[str, Any],
    js: dict[str, Any],
    want: tuple[str, str],
) -> None:
    v = job_complete.verdict(paths, _job(paths, **job_kw), js)
    assert (v.state, v.why) == want


def test_run_all_skips_jobs_with_their_own_check(paths: HubPaths) -> None:
    save_jobs(paths, {n: _job(paths, n) for n in ("study", "mine", "other")})
    save_state(paths, {"jobs": {"mine": _ran(), "other": _ran("failed")}})
    (paths.home / "out.md").write_text("done")
    got = job_complete.run_all(paths, {"study"})
    assert [(v.name, v.state) for v in got] == [
        ("mine", "complete"),
        ("other", "incomplete"),
    ]
    assert job_complete.run_all(HubPaths(paths.home / "nothing")) == []


def test_health_status_prints_a_line_for_every_scheduled_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    save_jobs(
        paths,
        {
            "mine": _job(paths, "mine"),
            "bare": _job(paths, "bare", writes=[]),
            "off": _job(paths, "off", enabled=False),
        },
    )
    save_state(paths, {"jobs": {"mine": _ran(), "bare": _ran()}})
    (paths.home / "out.md").write_text("done")
    rc, out = e2e_hub.cli("agents", "health", "status")
    assert rc == 0, out
    assert "  mine: complete" in out
    assert "  bare: incomplete (no output contract (set one:" in out
    assert "  off: skipped (disabled)" in out
