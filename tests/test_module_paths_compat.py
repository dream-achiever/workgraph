# SPDX-License-Identifier: Apache-2.0
"""Every module path that existed when Phase 4 started still imports and still
exposes the same public names (ADR-0105). Moved modules keep their old path as
an alias, so feature.toml ``entry``, schedule ``check: "module:func"``, launchd
plists and ~/.agents/schedule.json argv keep working."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "module_api.txt"


def _api() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in FIXTURE.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        mod, _, names = line.partition(":")
        out[mod.strip()] = names.split()
    return out


API = _api()


def test_fixture_lists_the_package() -> None:
    assert "workgraph" in API and "workgraph.__main__" in API
    assert len(API) >= 597


@pytest.mark.parametrize("module", sorted(API))
def test_old_module_path_keeps_its_public_names(module: str) -> None:
    mod = importlib.import_module(module)
    missing = sorted(set(API[module]) - set(dir(mod)))
    assert not missing, f"{module} lost {missing}"
