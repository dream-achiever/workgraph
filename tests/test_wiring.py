# SPDX-License-Identifier: Apache-2.0
"""workgraph.wiring: old module paths stay aliases of moved modules, and
"module:attr" references resolve late (ADR-0105)."""

from __future__ import annotations

import importlib
import sys
import types
import warnings

import pytest

from workgraph import wiring


@pytest.fixture
def fake_modules(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    new = types.ModuleType("wg_test_new")
    new.value = 42  # type: ignore[attr-defined]
    new.nested = types.SimpleNamespace(inner="x")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "wg_test_new", new)
    monkeypatch.delitem(sys.modules, "wg_test_old", raising=False)
    return new


def test_alias_makes_old_path_the_same_module(fake_modules: types.ModuleType) -> None:
    wiring.alias_module("wg_test_old", "wg_test_new")
    assert sys.modules["wg_test_old"] is fake_modules
    assert importlib.import_module("wg_test_old").value == 42


def test_alias_is_silent_by_default(
    fake_modules: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(wiring.WARN_ENV, raising=False)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        wiring.alias_module("wg_test_old", "wg_test_new")


def test_alias_warns_under_the_env_flag(
    fake_modules: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(wiring.WARN_ENV, "1")
    with pytest.warns(DeprecationWarning, match="wg_test_old moved to wg_test_new"):
        wiring.alias_module("wg_test_old", "wg_test_new")


def test_moved_secrets_module_is_one_object() -> None:
    import workgraph.agents as agents
    import workgraph.agents.secrets as old
    import workgraph.secrets as new

    assert old is new
    assert agents.secrets is new
    from workgraph.agents.secrets import is_reference

    assert is_reference is new.is_reference


def test_monkeypatch_through_the_old_path_reaches_moved_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import workgraph.secrets as new

    monkeypatch.setattr("workgraph.agents.secrets.is_reference", lambda _v: True)
    assert new.is_reference("plain") is True


def test_hubpaths_is_the_same_class_at_both_paths() -> None:
    from workgraph.agents.context import HubPaths as old
    from workgraph.paths import HubPaths as new

    assert old is new


def test_load_ref_resolves_module_and_dotted_attr(
    fake_modules: types.ModuleType,
) -> None:
    assert wiring.load_ref("wg_test_new:value") == 42
    assert wiring.load_ref("wg_test_new:nested.inner") == "x"


@pytest.mark.parametrize("bad", ["no_colon", ":attr", "mod:", ""])
def test_load_ref_refuses_a_malformed_reference(bad: str) -> None:
    with pytest.raises(ValueError, match="module:attr"):
        wiring.load_ref(bad)


def test_load_ref_missing_targets_raise(fake_modules: types.ModuleType) -> None:
    with pytest.raises(ImportError):
        wiring.load_ref("wg_test_missing_module:x")
    with pytest.raises(AttributeError):
        wiring.load_ref("wg_test_new:nope")
