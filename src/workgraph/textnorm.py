# SPDX-License-Identifier: Apache-2.0
"""Error-text normalisation shared by the feature log and health (ADR-0105).

Moved from ``workgraph.agents.health.issues`` so the platform feature log can
fingerprint a failure without importing the hub. Standard library only.
"""

from __future__ import annotations

import re

_URL = re.compile(r"https?://\S+")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|`[^`]*`?")
_HEX = re.compile(r"\b[0-9a-f]{7,}\b", re.I)
_NUM = re.compile(r"\d+")
_SPACE = re.compile(r"\s+")


def normalise(text: str) -> str:
    """The error text with what changes between runs taken out."""
    t = _URL.sub("URL", text)
    t = _QUOTED.sub("'…'", t)
    t = _HEX.sub("H", t)
    t = _NUM.sub("N", t)
    return _SPACE.sub(" ", t).strip().lower()[:160]
