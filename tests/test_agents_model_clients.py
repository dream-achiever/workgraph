# SPDX-License-Identifier: Apache-2.0
"""Local-model front ends as clients (plan v3 E6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from workgraph.agents import doctor
from workgraph.agents.client_table import _parse, builtin_clients
from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import clients as lmc
from workgraph.agents.localmodels.runtime import ModelRuntimeError

CONTINUE = """\
models:
  - provider: ollama
    model: qwen3.5:4b
    apiBase: http://127.0.0.1:11434
  - provider: anthropic
    model: claude-sonnet
  - provider: ollama
    model: missing:7b
    apiBase: http://127.0.0.1:11434
"""


def _hub(tmp_path: Path) -> HubPaths:
    return HubPaths(tmp_path / "home")


def _continue(paths: HubPaths, text: str = CONTINUE) -> None:
    (paths.home / ".continue").mkdir(parents=True, exist_ok=True)
    (paths.home / ".continue/config.yaml").write_text(text)


def _only(name: str):
    return {name: builtin_clients()[name]}


def test_strip_jsonc_keeps_strings_and_drops_comments_and_trailing_commas():
    text = '{\n // c\n "a": "http://x//y", /* b */ "b": [1, 2,],\n}'
    assert json.loads(lmc.strip_jsonc(text)) == {"a": "http://x//y", "b": [1, 2]}


def test_walk_star_and_keys():
    data = {
        "p": {"ollama": {"models": {"a:1b": {}, "b:2b": {}}}},
        "l": [{"n": 1}, {"n": 2}],
    }
    assert [v for v, _ in lmc.walk(data, "p.ollama.models.@keys")] == ["a:1b", "b:2b"]
    assert [v for v, _ in lmc.walk(data, "l.*.n")] == [1, 2]
    assert list(lmc.walk(data, "nope.x")) == []


def test_read_skips_non_local_providers(tmp_path):
    paths = _hub(tmp_path)
    _continue(paths)
    cm = lmc.read(paths, builtin_clients()["continue"])
    assert cm.models == ["qwen3.5:4b", "missing:7b"]
    assert cm.endpoints == ["http://127.0.0.1:11434"]


def test_check_flags_missing_model_only(tmp_path):
    paths = _hub(tmp_path)
    _continue(paths)
    calls = []

    def probe(ep):
        calls.append(ep)
        return ["qwen3.5:4b"]

    [cm] = lmc.check(paths, probe, _only("continue"))
    assert calls == ["http://127.0.0.1:11434"]  # one probe per endpoint
    assert [m for _, m, _ in cm.problems] == [
        f"continue: model missing:7b is named in {cm.path} but not installed at "
        "http://127.0.0.1:11434"
    ]


def test_check_latest_tag_matches_bare_name(tmp_path):
    paths = _hub(tmp_path)
    _continue(paths, "models:\n  - provider: ollama\n    model: llama3\n")
    [cm] = lmc.check(paths, lambda ep: ["llama3:latest"], _only("continue"))
    assert cm.problems == []


def test_check_remote_endpoint_is_never_probed(tmp_path):
    paths = _hub(tmp_path)
    _continue(
        paths,
        "models:\n  - provider: ollama\n    model: a:1b\n"
        "    apiBase: http://10.0.0.5:11434\n",
    )

    def probe(ep):
        raise AssertionError("must not call a remote endpoint")

    [cm] = lmc.check(paths, probe, _only("continue"))
    assert "not on this Mac" in cm.problems[0][1]


def test_check_endpoint_down(tmp_path):
    paths = _hub(tmp_path)
    _continue(paths)

    def probe(ep):
        raise ModelRuntimeError("connection refused")

    [cm] = lmc.check(paths, probe, _only("continue"))
    assert len(cm.problems) == 1 and "does not answer" in cm.problems[0][1]


def test_openai_style_endpoint_maps_to_api_root(tmp_path):
    paths = _hub(tmp_path)
    oc = paths.home / ".config/opencode"
    oc.mkdir(parents=True)
    (oc / "opencode.jsonc").write_text(
        '{ // opencode\n "provider": {"ollama": {"options": '
        '{"baseURL": "http://localhost:11434/v1"}, "models": {"a:1b": {},}}}}'
    )
    seen = []
    [cm] = lmc.check(
        paths, lambda ep: seen.append(lmc._base(ep)) or ["a:1b"], _only("opencode")
    )
    assert seen == ["http://localhost:11434"] and cm.problems == []


def test_uninstalled_client_and_missing_file(tmp_path):
    paths = _hub(tmp_path)
    assert lmc.check(paths, lambda ep: [], _only("continue")) == []
    (paths.home / ".continue").mkdir(parents=True)
    [cm] = lmc.check(paths, lambda ep: [], _only("continue"))
    assert cm.path is None and cm.problems == []


def test_continue_picks_two_models_and_one():
    two = lmc.continue_picks(
        {"summarise": "s:4b", "draft": "d:9b", "autocomplete": "c:1b", "embed": None}
    )
    assert [(p.model, p.roles[0]) for p in two] == [
        ("s:4b", "chat"),
        ("d:9b", "chat"),
        ("c:1b", "autocomplete"),
    ]
    one = lmc.continue_picks({"summarise": "s:4b", "draft": "s:4b"})
    assert len(one) == 1 and "summarize" in one[0].roles
    assert lmc.continue_picks({}) == []


def test_continue_yaml_is_valid_and_round_trips(tmp_path):
    picks = lmc.continue_picks(
        {"summarise": "s:4b", "draft": "d:9b", "embed": "e:0.6b"}
    )
    data = yaml.safe_load(lmc.continue_yaml(picks, "http://127.0.0.1:11434"))
    assert data["schema"] == "v1"
    assert [m["model"] for m in data["models"]] == ["s:4b", "d:9b", "e:0.6b"]
    paths = _hub(tmp_path)
    _continue(paths, lmc.continue_yaml(picks, "http://127.0.0.1:11434"))
    assert lmc.read(paths, builtin_clients()["continue"]).models == [
        "s:4b",
        "d:9b",
        "e:0.6b",
    ]


def test_bad_models_table_is_rejected():
    with pytest.raises(ValueError, match="needs 'path' and 'models'"):
        _parse("x", {"installed": ".x", "models": {"path": "a"}}, "t")
    with pytest.raises(ValueError, match="writer"):
        _parse(
            "x",
            {
                "installed": ".x",
                "models": {"path": "a", "models": "m", "writer": "nope"},
            },
            "t",
        )


def test_doctor_reports_model_client_problems(tmp_path, monkeypatch):
    paths = _hub(tmp_path)
    _continue(paths)
    monkeypatch.setattr(lmc, "load_clients", lambda p: _only("continue"))
    found = doctor.check_model_clients(paths, lambda ep: ["qwen3.5:4b"])
    assert [(f.level, f.area) for f in found] == [("warn", "models")]
    assert "missing:7b" in found[0].message
