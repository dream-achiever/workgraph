# SPDX-License-Identifier: Apache-2.0
"""The study sub-package move (ADR-0110) kept every old module path.

Each of the 247 flat ``workgraph.agents.study.<name>`` paths still imports, *is*
the moved module (so monkeypatches and ``module:func`` references reach the
moved code) and exposes every public name it had before the move. No new flat
module appears, and late-bound upward calls stay on their shrinking list.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
from pathlib import Path

import pytest

from workgraph.agents.study.core import upcall

ROOT = Path(__file__).resolve().parent.parent
STUDY = ROOT / "src" / "workgraph" / "agents" / "study"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
MAP: dict[str, str] = json.loads((FIXTURES / "study_module_map.json").read_text())
# hub modules aliased before ADR-0110 (ADR-0105 Stage D): they stay flat
HUB_ALIASES = {"claims", "config", "curriculum", "feeds", "llm", "notifier"}
HUB_ALIASES |= {"notifier_swift"}


def _api() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in (FIXTURES / "study_module_api.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        mod, _, names = line.partition(":")
        out[mod.strip()] = names.split()
    return out


API = _api()


def test_fixtures_cover_every_flat_module() -> None:
    assert len(API) == 247
    assert set(MAP) <= set(API)
    assert len(MAP) == 240
    flat = {f"workgraph.agents.study.{n}" for n in HUB_ALIASES}
    assert set(API) == set(MAP) | flat


@pytest.mark.parametrize("old", sorted(API))
def test_old_path_imports_and_keeps_its_public_names(old: str) -> None:
    mod = importlib.import_module(old)
    missing = sorted(set(API[old]) - set(dir(mod)))
    assert not missing, f"{old} lost {missing}"


@pytest.mark.parametrize("old", sorted(MAP))
def test_old_path_is_the_moved_module(old: str) -> None:
    assert importlib.import_module(old) is importlib.import_module(MAP[old])


def test_mock_patch_on_an_old_path_reaches_the_moved_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from workgraph.agents.study.siteindex import reader

    monkeypatch.setattr(
        "workgraph.agents.study.siteindex_reader.fingerprint", lambda _s: "x"
    )
    assert reader.fingerprint([]) == "x"


def test_no_new_flat_module() -> None:
    """A new study module goes into a sub-package; the flat files are the
    aliases of ADR-0110 and of ADR-0105 Stage D."""
    flat = {p.stem for p in STUDY.glob("*.py")} - {"__init__"}
    allowed = {k.rsplit(".", 1)[1] for k in MAP} | HUB_ALIASES
    assert flat <= allowed, sorted(flat - allowed)
    for p in STUDY.glob("*.py"):
        if p.stem in allowed:
            assert "alias_module(__name__," in p.read_text(), p.name


def _upcall_targets() -> list[tuple[str, str]]:
    out = []
    for p in sorted(STUDY.rglob("*.py")):
        for node in ast.walk(ast.parse(p.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "module"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "upcall"
            ):
                arg = node.args[0]
                assert isinstance(arg, ast.Constant), f"{p}: upcall with a non-literal"
                out.append((p.relative_to(STUDY).as_posix(), str(arg.value)))
    return out


def test_upcalls_are_listed_and_the_list_only_shrinks() -> None:
    """ADR-0110 rule 4: 15 late-bound call sites (14 module imports cut) to
    13 modules when the map was introduced; a new one is a layer break, not
    an entry to add."""
    sites = _upcall_targets()
    unlisted = sorted({t for _, t in sites} - upcall.UPCALLS)
    assert not unlisted, unlisted
    assert len(upcall.UPCALLS) <= 13
    assert len(sites) <= 15
    assert {t for _, t in sites} == set(upcall.UPCALLS)  # no stale entry


def test_upcall_refuses_an_unlisted_module() -> None:
    with pytest.raises(ValueError, match="not a listed study upcall"):
        upcall.module("workgraph.agents.study.pack.runner_steps")


def test_reader_fingerprint_survives_the_move(monkeypatch: pytest.MonkeyPatch) -> None:
    """The moved reader keeps the fingerprint the sites saw before the move,
    so no goal page is re-read; any other fingerprint passes through."""
    from workgraph.agents.study.siteindex import reader

    after = "b7582e54c1b5"  # the move; later same-output edits map there too
    before = reader.SAME_READER[after]
    assert before == "aa39caad7197"
    assert set(reader.SAME_READER.values()) == {before}
    for fp, want in ((after, before), ("0123456789ab", "0123456789ab")):
        reader.version.cache_clear()
        monkeypatch.setattr(reader, "fingerprint", lambda _s, fp=fp: fp)
        assert reader.version() == want
    reader.version.cache_clear()


def test_reader_and_plan_cache_read_the_moved_files() -> None:
    from workgraph.agents.study.siteindex import plan_cache, reader

    for name in (*reader.MODULES, *plan_cache.MODULES):
        spec = importlib.util.find_spec(name)
        assert spec is not None and spec.origin is not None
        assert "alias_module" not in Path(spec.origin).read_text(), name


def test_data_files_are_found_from_the_moved_modules() -> None:
    from workgraph.agents.study.learnsites import sites_catalog
    from workgraph.agents.study.pack import reader, render, sources

    assert reader.HERE == STUDY and render.HERE == STUDY
    assert (render.HERE / "card.css").is_file()
    assert sources.BUILTIN == STUDY / "sources.toml" and sources.BUILTIN.is_file()
    assert sites_catalog.BUILTIN.parent == STUDY


def test_flat_name_rule_matches_the_move() -> None:
    from workgraph.agents.study.core import flatname

    for old, new in MAP.items():
        _, _, _, pkg, leaf = new.split(".")
        assert flatname.flat(pkg, leaf) == old.rsplit(".", 1)[1], new
        path = f"/x/site-packages/workgraph/agents/study/{pkg}/{leaf}.py"
        assert flatname.stem(path) == old.rsplit(".", 1)[1]
    assert flatname.stem("/x/workgraph/agents/study/siteindex_run.py") == (
        "siteindex_run"
    )
    assert flatname.stem("/x/workgraph/agents/schedule/runner.py") == "runner"


def test_heal_names_a_moved_frame_by_its_flat_name() -> None:
    from workgraph.agents.study.siteindex import heal

    tail = (
        '  File "/x/site-packages/workgraph/agents/study/siteindex/star.py", '
        "line 40 in cards\n"
    )
    assert heal.where(tail) == "siteindex_star:cards"
