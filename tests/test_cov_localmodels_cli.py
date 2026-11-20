# SPDX-License-Identifier: Apache-2.0
"""``agents models ...`` and ``agents delegate`` CLI over a fake runtime
(ADR-0061): list/status/route/check/install/uninstall/update, the clients
check, client-config, and delegate exit codes.

The runtime is ``FakeOllama`` (no HTTP); the power state, free disk and the
uninstall prompt are faked. Nothing is pulled or removed for real.
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

import pytest

from test_agents_localmodels import AC, BATTERY, FakeOllama
from workgraph.agents import HubPaths
from workgraph.agents.localmodels import backend, clients, policy
from workgraph.agents.localmodels import cli as mcli
from workgraph.agents.localmodels.runtime import ModelRuntimeError, RegistryInfo

GB = 1_000_000_000


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    for var in ("WORKGRAPH_MODELS_RUNTIME", "WORKGRAPH_MODELS_URL", "OLLAMA_HOST"):
        monkeypatch.delenv(var, raising=False)
    p = HubPaths(tmp_path)
    policy.settings_path(p).write_text(json.dumps({"max_model_gb": 8}))
    monkeypatch.setattr(policy, "power_state", lambda: AC)
    monkeypatch.setattr(policy, "free_disk", lambda _p: 100 * GB)
    return p


@pytest.fixture
def rt(monkeypatch: pytest.MonkeyPatch) -> FakeOllama:
    fake = FakeOllama()
    monkeypatch.setattr(backend, "make_runtime", lambda _p: fake)
    return fake


def _cli(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    asub = parser.add_subparsers(dest="cmd")
    mcli.add_models_parsers(asub)
    args = parser.parse_args(list(argv))
    if args.cmd == "delegate":
        return mcli.cmd_delegate(args, paths)
    return mcli.cmd_models(args, paths)


class DownOllama(FakeOllama):
    def version(self) -> str:
        raise ModelRuntimeError("Ollama not reachable at http://127.0.0.1:11434")

    def installed(self) -> list[dict[str, Any]]:
        raise ModelRuntimeError("Ollama not reachable")


# ---- list / status ------------------------------------------------------------------
def test_list_text_and_json(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "models", "list") == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("embed:0.6b") and "embedding" in lines[0]
    llama = next(x for x in lines if x.startswith("llama:3b"))
    assert "llama-community" in llama and "(not allowed: licence or budget)" in llama
    small = next(x for x in lines if x.startswith("small:4b"))
    assert (
        "4.0 GB" in small and "thinking,tools" in small and "not allowed" not in small
    )
    assert "routes:" not in out
    assert _cli(paths, "models", "list", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and {m["name"] for m in data} == set(rt.names)


def test_status_text_and_json(
    paths: HubPaths,
    rt: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli(paths, "models", "status") == 0
    out = capsys.readouterr().out
    head = out.splitlines()[0]
    assert head.startswith("Ollama 0.0-test at http://127.0.0.1:11434; AC;")
    assert "budget 8.0 GB; loaded: none" in head
    assert "\nroutes:\n" in out
    assert "summarise" in out and "small:4b" in out
    assert "(editor/agent setting, not delegate)" in out  # autocomplete / embed
    monkeypatch.setattr(policy, "power_state", lambda: policy.Power(False, True, "40"))
    assert _cli(paths, "models", "status") == 0
    assert "battery 40%, Low Power Mode;" in capsys.readouterr().out
    assert _cli(paths, "models", "status", "--json") == 0
    st = json.loads(capsys.readouterr().out)
    assert st["runtime"]["reachable"] is True and "routes" in st


def test_list_and_status_when_runtime_is_down(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(backend, "make_runtime", lambda _p: DownOllama())
    assert _cli(paths, "models", "status") == 1
    assert "not reachable" in capsys.readouterr().out
    assert _cli(paths, "models", "list", "--json") == 1
    assert json.loads(capsys.readouterr().out) == []


def test_unknown_runtime_is_refused(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WORKGRAPH_MODELS_RUNTIME", "cloudy")
    assert _cli(paths, "models", "list") == 2
    assert "unknown model runtime 'cloudy'" in capsys.readouterr().out


# ---- route / check ------------------------------------------------------------------
def test_route_found_and_none(
    paths: HubPaths,
    rt: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli(paths, "models", "route", "summarise") == 0
    assert capsys.readouterr().out.startswith("summarise: small:4b (")
    rt.names = ["embed:0.6b"]
    monkeypatch.setattr(policy, "power_state", lambda: BATTERY)
    assert _cli(paths, "models", "route", "summarise") == 3
    assert capsys.readouterr().out.startswith("summarise: none (")


def test_check_ok_and_refused(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "models", "check", "small:4b") == 0
    assert "small:4b: ok  4.0 GB, apache-2.0" in capsys.readouterr().out
    rt.registry["huge:30b"] = RegistryInfo("huge:30b", 18 * GB, "MIT License", True)
    assert _cli(paths, "models", "check", "small:4b", "huge:30b") == 1
    out = capsys.readouterr().out
    assert "huge:30b: refused  18.0 GB, mit" in out
    assert "\n  - " in out  # each problem on its own line


# ---- install / uninstall / update ---------------------------------------------------
def test_install_prints_progress_and_result(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    rt.names = ["embed:0.6b"]
    assert _cli(paths, "models", "install", "small:4b") == 0
    out = capsys.readouterr().out
    assert "  pulling 50%" in out
    assert "installed small:4b: 4.0 GB, apache-2.0, chat, thinking, tools" in out
    assert "small:4b" in rt.names


def test_install_licence_after_pull_flag_is_passed(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    rt.names = []
    rt.registry["small:4b"] = RegistryInfo("small:4b", GB, "", True)
    assert _cli(paths, "models", "install", "small:4b", "--licence-after-pull") == 0
    assert "installed small:4b" in capsys.readouterr().out


def test_uninstall_asks_and_respects_the_answer(
    paths: HubPaths,
    rt: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import workgraph.agents.cli as agents_cli

    answers = iter(["n", None, "YES "])
    prompts: list[str] = []

    def ask(prompt: str) -> str | None:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr(agents_cli, "_ask", ask)
    assert _cli(paths, "models", "uninstall", "tiny:1b", "small:4b", "big:9b") == 0
    out = capsys.readouterr().out
    assert prompts == [
        "remove tiny:1b from disk? [y/N] ",
        "remove small:4b from disk? [y/N] ",
        "remove big:9b from disk? [y/N] ",
    ]
    assert rt.deleted == ["big:9b"]
    assert "removed big:9b (install again with " in out and "tiny:1b" not in out
    assert _cli(paths, "models", "uninstall", "tiny:1b", "--yes") == 0
    assert rt.deleted == ["big:9b", "tiny:1b"]


def test_update_reports_rows_and_fails_on_a_failed_model(
    paths: HubPaths,
    rt: FakeOllama,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rt.names = ["small:4b"]
    assert _cli(paths, "models", "update") == 0
    out = capsys.readouterr().out
    assert "  small:4b:" in out and "updated" in out

    class Broken(FakeOllama):
        def registry_info(self, name: str) -> RegistryInfo:
            raise ModelRuntimeError("registry not reachable (offline)")

    broken = Broken(["tiny:1b"])
    monkeypatch.setattr(backend, "make_runtime", lambda _p: broken)
    assert _cli(paths, "models", "update", "tiny:1b", "nope:1b") == 1
    out = capsys.readouterr().out
    assert "failed  registry not reachable (offline)" in out
    assert "skipped  not installed" in out


# ---- clients ------------------------------------------------------------------------
def test_clients_text_json_and_problems(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    found = [
        clients.ClientModels("zed", None),
        clients.ClientModels(
            "continue",
            "/h/.continue/config.yaml",
            models=["small:4b"],
            endpoints=[],
            problems=[("warn", "model gone", "workgraph agents models install x")],
        ),
    ]
    monkeypatch.setattr(clients, "check", lambda p: found)
    assert _cli(paths, "models", "clients") == 1
    out = capsys.readouterr().out
    assert "zed: no config file" in out
    assert "continue: /h/.continue/config.yaml" in out
    assert "  endpoints: (runtime default)" in out
    assert "  models:    small:4b" in out
    assert "  warn: model gone\n    fix: workgraph agents models install x" in out
    assert _cli(paths, "models", "clients", "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert data[1]["problems"][0]["level"] == "warn"

    found[1].problems.clear()
    assert _cli(paths, "models", "clients") == 0
    monkeypatch.setattr(clients, "check", lambda p: [])
    assert _cli(paths, "models", "clients") == 0
    assert "no installed local-model clients" in capsys.readouterr().out


# ---- client-config ------------------------------------------------------------------
def test_client_config_unknown_client(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "models", "client-config", "zed") == 2
    out = capsys.readouterr().out
    assert "no config writer for 'zed'; writable: continue" in out


def test_client_config_print_write_and_force(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    target = paths.home / ".continue" / "config.yaml"
    assert _cli(paths, "models", "client-config", "continue") == 0
    out = capsys.readouterr().out
    assert out.startswith(f"# would write {target}\n")
    assert 'model: "small:4b"' in out and "apiBase" in out
    assert not target.exists()

    assert _cli(paths, "models", "client-config", "continue", "--write") == 0
    assert f"wrote {target}" in capsys.readouterr().out
    text = target.read_text()
    assert "schema: v1" in text and "127.0.0.1:11434" in text

    target.write_text("mine: true\n")
    assert _cli(paths, "models", "client-config", "continue", "--write") == 1
    assert "exists; add --force" in capsys.readouterr().out
    assert target.read_text() == "mine: true\n"

    assert _cli(paths, "models", "client-config", "continue", "--write", "--force") == 0
    assert target.with_name("config.yaml.bak").read_text() == "mine: true\n"
    assert "schema: v1" in target.read_text()


def test_client_config_runtime_down_and_no_model(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(backend, "make_runtime", lambda _p: DownOllama())
    assert _cli(paths, "models", "client-config", "continue") == 1
    assert "model runtime not reachable" in capsys.readouterr().out
    monkeypatch.setattr(backend, "make_runtime", lambda _p: FakeOllama(["llama:3b"]))
    assert _cli(paths, "models", "client-config", "continue") == 3
    assert "no allowed installed model fits" in capsys.readouterr().out


# ---- delegate -----------------------------------------------------------------------
def test_delegate_text_json_and_exit_codes(
    paths: HubPaths,
    rt: FakeOllama,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rt.reply = "Fixed ABC-12."
    src = tmp_path / "notes.md"
    src.write_text("Fixed ABC-12 in the parser\n")
    assert _cli(paths, "delegate", "summarise", "--input", str(src)) == 0
    out = capsys.readouterr().out
    assert out.startswith("_local-draft by `small:4b`")
    assert "\nFixed ABC-12.\n" in out and out.endswith("sources._\n")
    assert "Fixed ABC-12 in the parser" in rt.chats[-1]["user"]
    assert rt.chats[-1]["timeout"] == 180

    # an id the model made up -> exit 4; sources count as grounds
    rt.reply = "Fixed ABC-12 and ABC-99."
    extra = tmp_path / "src.txt"
    extra.write_text("ABC-99 is related\n")
    assert _cli(paths, "delegate", "summarise", "--text", "Fixed ABC-12") == 4
    capsys.readouterr()
    assert (
        _cli(
            paths,
            "delegate",
            "summarise",
            "--text",
            "Fixed ABC-12",
            "--sources",
            str(extra),
            "--json",
            "--timeout",
            "5",
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["model"] == "small:4b" and data["unverified"] == []
    assert rt.chats[-1]["timeout"] == 5

    # stdin, classify labels
    rt.reply = "backend"
    monkeypatch.setattr("sys.stdin", io.StringIO("the API returns 500"))
    assert (
        _cli(
            paths,
            "delegate",
            "classify",
            "--input",
            "-",
            "--labels",
            "frontend, backend,",
            "--json",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["text"] == "backend"


def test_delegate_no_model_and_errors(
    paths: HubPaths, rt: FakeOllama, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(paths, "delegate", "summarise", "--text", " ") == 2
    assert "error: nothing to work on" in capsys.readouterr().err
    assert _cli(paths, "delegate", "summarise", "--text", "x", "--model", "no:1b") == 2
    assert "not installed" in capsys.readouterr().err
    rt.names = ["embed:0.6b"]
    assert _cli(paths, "delegate", "summarise", "--text", "x") == 3
    assert "Do this task yourself." in capsys.readouterr().out


def test_delegate_runtime_error_exits_2(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(backend, "make_runtime", lambda _p: DownOllama())
    assert _cli(paths, "delegate", "summarise", "--text", "x") == 2
    assert "error: Ollama not reachable" in capsys.readouterr().err
