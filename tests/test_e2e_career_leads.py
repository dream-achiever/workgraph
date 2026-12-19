# SPDX-License-Identifier: Apache-2.0
"""Smoke test (ADR-0104): today's job leads, through the CLI and as the
scheduled ``career-leads`` job: every enabled source answered or is listed
as failed, a moved board is still shown (never dropped), the board renders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import e2e_hub
from workgraph import clock
from workgraph.agents.career import complete as career_complete
from workgraph.agents.career.cli_leads import leads_job
from workgraph.agents.career.leads import boards, sources
from workgraph.agents.career.leads import config as lcfg

pytestmark = pytest.mark.e2e


def test_leads_cli_and_job_cover_every_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = e2e_hub.make_hub(tmp_path, monkeypatch)
    cfg = lcfg.load(paths)
    cfg.companies = ["greenhouse:gone"]  # a company board of yours
    lcfg.save(paths, cfg)
    names = [s.name for s in sources.enabled(cfg)]
    first = names[0]

    def offline_collect(srcs: list[Any], fetch: Any, log: Any = None) -> Any:
        # the network is off in tests: one source fails, the rest answer empty
        status = {s.name: "0 leads" for s in srcs}
        status[first] = "error: tests are offline"
        return [], status

    monkeypatch.setattr(sources, "collect", offline_collect)
    boards.save(
        paths,
        {"greenhouse:gone": {"state": "moved", "moved_at": "2026-12-01", "misses": 3}},
    )
    rc, out = e2e_hub.cli("agents", "career", "leads", "run", "--quiet")
    assert rc == 0, out
    job = leads_job(cfg)
    now = clock.local()
    log: list[str] = []
    rep = e2e_hub.run_job(paths, job, now, log)
    assert rep.status == "ok", (rep.summary(), rep.contract, log)
    assert e2e_hub.broken(paths, job, now) == []
    import json

    f = sorted((paths.agents_dir / "career" / "leads").glob("20??-??-??.json"))[-1]
    status = json.loads(f.read_text())["status"]
    assert status[first].startswith("error") and "greenhouse:gone" in status
    v = career_complete.verdict(paths, now)
    assert v.state in ("complete", "skipped"), v.why
    if v.state == "skipped":  # not a leads day: the list must still be whole
        assert career_complete.leads_run(f, now) == ""
