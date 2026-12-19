# SPDX-License-Identifier: Apache-2.0
"""ADR-0102: career state (talk tracks, the leads fetch cache) survives a
writer killed mid-write."""

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path

from state_crash import survives


def test_talk_track_survives_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents.career import talktrack

    p = tmp_path / "track.md"
    survives(p, lambda: talktrack.save(p, "new", dt.datetime(2026, 12, 19)))


def test_leads_fetch_cache_survives_a_kill(tmp_path: Path, crash: None) -> None:
    from workgraph.agents.career.leads import fetch

    url = "https://example.invalid/feed"
    p = tmp_path / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".bin")
    get = fetch.cached(tmp_path, max_age_s=0, get=lambda u: b"new")
    survives(p, lambda: get(url))
