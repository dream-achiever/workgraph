# SPDX-License-Identifier: Apache-2.0
"""Stage C of ADR-0105: the hub and the features reach a feature's code
through ``[[hooks]]`` in its ``feature.toml`` (agents/hub/feature_hooks.py),
not by importing it."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import workgraph
from workgraph.agents.hub import feature_hooks

SRC = Path(workgraph.__file__).resolve().parent


def _toml(root: Path, rel: str, body: str) -> None:
    f = root / rel / "feature.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body, encoding="utf-8")


def test_load_resolves_a_module_and_an_attribute(tmp_path: Path) -> None:
    _toml(
        tmp_path,
        "a",
        'feature = "a"\n'
        '[[hooks]]\nname = "a.json"\nentry = "json"\n'
        '[[hooks]]\nname = "a.dumps"\nentry = "json:dumps"\n',
    )
    import json

    assert feature_hooks.load("a.json", tmp_path) is json
    assert feature_hooks.load("a.dumps", tmp_path) is json.dumps
    hooks = feature_hooks.discover(tmp_path)
    assert hooks["a.json"].feature == "a"


def test_unknown_hook_raises_missing_hook(tmp_path: Path) -> None:
    _toml(tmp_path, "a", 'feature = "a"\n')
    with pytest.raises(feature_hooks.MissingHook, match=r"b\.c"):
        feature_hooks.load("b.c", tmp_path)
    assert issubclass(feature_hooks.MissingHook, LookupError)


def test_one_name_offered_twice_is_an_error(tmp_path: Path) -> None:
    for rel in ("a", "b"):
        _toml(tmp_path, rel, '[[hooks]]\nname = "x"\nentry = "json"\n')
    with pytest.raises(ValueError, match="offered twice"):
        feature_hooks.discover(tmp_path)


@pytest.mark.parametrize(
    "body",
    ['[[hooks]]\nname = "x"\n', '[[hooks]]\nentry = "json"\n', "not toml ["],
)
def test_a_broken_manifest_names_its_file(tmp_path: Path, body: str) -> None:
    _toml(tmp_path, "a", body)
    with pytest.raises(ValueError, match=r"feature\.toml"):
        feature_hooks.discover(tmp_path)


def test_every_declared_hook_resolves() -> None:
    hooks = feature_hooks.discover()
    assert hooks, "the package offers no hooks"
    for hook in hooks.values():
        assert feature_hooks.resolve(hook.entry) is not None, hook


def _load_literals() -> set[tuple[str, str]]:
    """(file, name) of every ``feature_hooks.load("name")`` in the package."""
    out = set()
    for f in SRC.rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "load"
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "feature_hooks"
                and n.args
                and isinstance(n.args[0], ast.Constant)
            ):
                out.add((str(f.relative_to(SRC)), str(n.args[0].value)))
    return out


def test_every_hook_the_package_loads_is_declared() -> None:
    declared = set(feature_hooks.discover())
    used = _load_literals()
    assert used, "no feature_hooks.load call found"
    assert {(f, n) for f, n in used if n not in declared} == set()


@pytest.fixture(scope="module")
def graph():  # type: ignore[no-untyped-def]
    import grimp

    return grimp.build_graph("workgraph", cache_dir=None)


# (importer, imported package): an upward or cross-feature import replaced by
# a hook. Each row fails on the code before its change.
CUT: list[tuple[str, str]] = [
    ("workgraph.agents.health", "workgraph.agents.study"),
    ("workgraph.agents.health", "workgraph.agents.career"),
    ("workgraph.agents.goalsync", "workgraph.agents.career"),
    ("workgraph.agents.goalsync", "workgraph.agents.study"),
    ("workgraph.agents.doctor", "workgraph.agents.study"),
    ("workgraph.agents.localmodels", "workgraph.agents.study"),
    ("workgraph.agents.review", "workgraph.agents.evolve"),
    ("workgraph.agents.review", "workgraph.agents.learn"),
    ("workgraph.agents.sync", "workgraph.agents.study"),
    ("workgraph.agents.brief", "workgraph.agents.career"),
    ("workgraph.agents.brief", "workgraph.agents.learn"),
    ("workgraph.agents.brief", "workgraph.agents.study"),
    ("workgraph.agents.evolve", "workgraph.agents.study"),
    ("workgraph.agents.evolve", "workgraph.agents.improve"),
    ("workgraph.agents.evolve", "workgraph.agents.plan"),
    ("workgraph.agents.improve", "workgraph.agents.study"),
    ("workgraph.agents.career", "workgraph.agents.study"),
    ("workgraph.agents.study", "workgraph.agents.career"),
]


@pytest.mark.parametrize(("importer", "imported"), CUT)
def test_feature_edge_is_gone(graph, importer: str, imported: str) -> None:  # type: ignore[no-untyped-def]
    def inside(m: str, pkg: str) -> bool:
        return m == pkg or m.startswith(pkg + ".")

    back = sorted(
        f"{a} -> {b}"
        for a in graph.modules
        if inside(a, importer)
        for b in graph.find_modules_directly_imported_by(a)
        if inside(b, imported)
    )
    assert back == [], "use feature_hooks.load, not an import (ADR-0105)"


def test_scans_the_same_manifest_as_metrics_and_only_the_agents_package() -> None:
    from workgraph.agents.hub import metrics

    assert feature_hooks.MANIFEST == metrics.MANIFEST
    assert feature_hooks.AGENTS_DIR == SRC / "agents"
    assert all(
        h.source.is_relative_to(SRC / "agents")
        for h in feature_hooks.discover().values()
    )
