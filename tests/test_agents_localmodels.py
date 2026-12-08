# SPDX-License-Identifier: Apache-2.0
"""Free local models: gate, routing, delegation, loopback rule (ADR-0061)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths, guard
from workgraph.agents.localmodels import delegate, manage, policy
from workgraph.agents.localmodels.router import KINDS, model_from, route
from workgraph.agents.localmodels.runtime import (
    ModelRuntimeError,
    Ollama,
    RegistryInfo,
    is_cloud_tag,
    runtime_url,
)

APACHE = "Apache License\n Version 2.0, January 2004"
GB = 1_000_000_000


def _show(
    caps: list[str], params: float, licence: str = "apache-2.0"
) -> dict[str, Any]:
    return {
        "capabilities": caps,
        "model_info": {
            "general.parameter_count": int(params),
            "general.license": licence,
            "x.context_length": 32768,
        },
        "details": {"family": "x"},
    }


SHOWS = {
    "big:9b": _show(["completion", "tools", "thinking", "vision"], 9.7e9),
    "small:4b": _show(["completion", "tools", "thinking"], 4.5e9),
    "tiny:1b": _show(["completion", "tools"], 1.0e9),
    "coder:1.5b-base": _show(["completion", "insert"], 1.5e9),
    "embed:0.6b": _show(["embedding"], 0.6e9),
    "llama:3b": _show(["completion", "tools"], 3.2e9, "llama-community"),
}
SIZES = {
    "big:9b": 7.6,
    "small:4b": 4.0,
    "tiny:1b": 0.8,
    "coder:1.5b-base": 1.0,
    "embed:0.6b": 0.6,
    "llama:3b": 2.0,
}


class FakeOllama(Ollama):
    def __init__(self, names: list[str] | None = None) -> None:
        super().__init__(url="http://127.0.0.1:11434")
        self.names = list(names if names is not None else SHOWS)
        self.digest = {n: "d1" for n in self.names}
        self.registry: dict[str, RegistryInfo] = {}
        self.chats: list[dict[str, Any]] = []
        self.reply = "ok"
        self.deleted: list[str] = []

    def version(self) -> str:
        return "0.0-test"

    def installed(self) -> list[dict[str, Any]]:
        return [
            {"name": n, "size": int(SIZES[n] * GB), "digest": self.digest[n]}
            for n in self.names
        ]

    def loaded(self) -> list[dict[str, Any]]:
        return []

    def show(self, name: str) -> dict[str, Any]:
        return SHOWS[name]

    def delete(self, name: str) -> None:
        self.deleted.append(name)
        self.names.remove(name)

    def pull(self, name: str) -> Iterator[dict[str, Any]]:
        yield {"status": "pulling", "total": 10, "completed": 5}
        if name not in self.names:
            self.names.append(name)
            self.digest[name] = "d1"
        else:
            self.digest[name] = "d2"
        yield {"status": "success"}

    def registry_info(self, name: str) -> RegistryInfo:
        return self.registry.get(name) or RegistryInfo(
            name, int(SIZES.get(name, 1) * GB), APACHE, True
        )

    def chat(self, model: str, system: str, user: str, **kw: Any) -> dict[str, Any]:
        self.chats.append({"model": model, "system": system, "user": user, **kw})
        return {"text": self.reply, "tokens": 5, "seconds": 0.1}


AC = policy.Power(True, False, "100")
BATTERY = policy.Power(False, False, "50")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / ".agents").mkdir()
    return HubPaths(tmp_path)


def _settings(**kw: Any) -> policy.Settings:
    return policy.Settings(max_model_gb=kw.pop("max_model_gb", 8.0), **kw)


def _models(names: list[str] | None = None) -> list[Any]:
    return manage.inventory(FakeOllama(names))


# ---- runtime boundary ---------------------------------------------------------
@pytest.mark.parametrize(
    "url", ["http://10.0.0.5:11434", "https://api.example.com", "ollama.example.com"]
)
def test_runtime_must_be_on_loopback(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("WORKGRAPH_MODELS_URL", url)
    with pytest.raises(ModelRuntimeError, match="not on this machine"):
        runtime_url()


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("0.0.0.0", "http://127.0.0.1:11434"),
        ("http://localhost:9999/", "http://localhost:9999"),
    ],
)
def test_runtime_url_forms(
    monkeypatch: pytest.MonkeyPatch, raw: str, want: str
) -> None:
    monkeypatch.delenv("WORKGRAPH_MODELS_URL", raising=False)
    monkeypatch.setenv("OLLAMA_HOST", raw)
    assert runtime_url() == want


def test_cloud_tags() -> None:
    assert is_cloud_tag("gpt-oss:120b-cloud") and is_cloud_tag("x:cloud")
    assert not is_cloud_tag("qwen3.5:4b") and not is_cloud_tag("cloudy")


def test_down_runtime_names_the_fix() -> None:
    def refuse(*_a: Any, **_k: Any) -> Any:
        raise ConnectionRefusedError("refused")

    with pytest.raises(ModelRuntimeError, match="ollama serve"):
        Ollama(url="http://127.0.0.1:1", opener=refuse).version()


# ---- licence and settings -----------------------------------------------------
@pytest.mark.parametrize(
    ("text", "declared", "want"),
    [
        (APACHE, "", "apache-2.0"),
        ("MIT License\nPermission is", "", "mit"),
        ("LLAMA 3.2 COMMUNITY LICENSE AGREEMENT", "", "llama-community"),
        ("Gemma Terms of Use", "", "gemma"),
        ("custom", "", "unknown"),
        ("", "Apache-2.0", "apache-2.0"),
    ],
)
def test_classify_licence(text: str, declared: str, want: str) -> None:
    assert policy.classify_licence(text, declared) == want


def test_settings_defaults_and_file(paths: HubPaths) -> None:
    assert policy.load_settings(paths, ram_bytes=24 * GB).max_model_gb == 8.0
    policy.settings_path(paths).write_text(
        json.dumps(
            {
                "max_model_gb": 5,
                "accept_licences": ["Llama-Community"],
                "battery": "off",
            }
        )
    )
    s = policy.load_settings(paths, ram_bytes=24 * GB)
    assert (s.max_model_gb, s.battery) == (5.0, "off") and s.licence_ok(
        "llama-community"
    )
    policy.settings_path(paths).write_text('{"battery": "sometimes"}')
    with pytest.raises(ValueError, match="battery"):
        policy.load_settings(paths, ram_bytes=GB)


def test_parse_power() -> None:
    p = policy.parse_power(
        "Now drawing from 'Battery Power'\n -Internal 71%; discharging",
        "lowpowermode 1",
    )
    assert (p.ac, p.low_power, p.battery, p.constrained) == (False, True, "71", True)
    assert (
        policy.parse_power("Now drawing from 'AC Power'", "lowpowermode 0").constrained
        is False
    )


# ---- routing ------------------------------------------------------------------
def test_base_and_fim_models_are_not_chat() -> None:
    caps = {m.name: m.capabilities for m in _models()}
    assert "chat" not in caps["coder:1.5b-base"] and "chat" in caps["small:4b"]
    assert "chat" not in caps["embed:0.6b"]
    assert model_from(
        {"name": "x:latest", "size": 1}, _show(["completion", "insert"], 1e9)
    ).capabilities == {"completion", "insert"}


@pytest.mark.parametrize(
    ("kind", "power", "want"),
    [
        ("summarise", AC, "small:4b"),  # smallest instruct model >= 3B, not tiny:1b
        ("draft", AC, "big:9b"),  # large kind takes the largest
        ("draft", BATTERY, "small:4b"),  # battery: smallest
        ("embed", AC, "embed:0.6b"),
        ("autocomplete", AC, "coder:1.5b-base"),
        ("vision", AC, "big:9b"),
    ],
)
def test_route_by_capability_size_and_power(
    kind: str, power: policy.Power, want: str
) -> None:
    assert route(kind, _models(), _settings(), power).model == want


def test_route_respects_licence_budget_pins_and_switches() -> None:
    models = _models()
    assert route("draft", models, _settings(max_model_gb=5), AC).model == "small:4b"
    assert (
        route(
            "draft",
            models,
            _settings(
                accept_licences=["llama-community"], routes={"draft": "llama:3b"}
            ),
            AC,
        ).model
        == "llama:3b"
    )
    pinned = route("draft", models, _settings(routes={"draft": "llama:3b"}), AC)
    assert pinned.model == "big:9b" and "pin llama:3b skipped (licence" in pinned.reason
    assert (
        route("summarise", models, _settings(disabled_kinds=["summarise"]), AC).model
        is None
    )
    assert route("summarise", models, _settings(battery="off"), BATTERY).model is None
    none = route("summarise", _models(["embed:0.6b"]), _settings(), AC)
    assert none.model is None and "no allowed installed model has chat" in none.reason
    with pytest.raises(ValueError, match="unknown kind"):
        route("translate", models, _settings(), AC)


# ---- install gate, install, update, uninstall ---------------------------------
def test_gate_refuses_cloud_licence_size_and_disk() -> None:
    rt = FakeOllama([])
    s = _settings()
    assert "cloud" in manage.check(rt, "m:120b-cloud", s).problems[0]
    rt.registry["llama:3b"] = RegistryInfo(
        "llama:3b", 2 * GB, "LLAMA 3.2 COMMUNITY LICENSE", True
    )
    assert "not free" in manage.check(rt, "llama:3b", s, free=100 * GB).problems[0]
    rt.registry["huge:30b"] = RegistryInfo("huge:30b", 18 * GB, APACHE, True)
    assert "budget" in manage.check(rt, "huge:30b", s, free=100 * GB).problems[0]
    assert "disk" in manage.check(rt, "small:4b", s, free=3 * GB).problems[0]
    rt.registry["remote:x"] = RegistryInfo("remote:x", 300, APACHE, False)
    assert (
        "no model weights" in manage.check(rt, "remote:x", s, free=100 * GB).problems[0]
    )
    assert manage.check(rt, "small:4b", s, free=100 * GB).ok


def test_install_pulls_logs_and_never_on_refusal(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy, "free_disk", lambda _p: 100 * GB)
    rt = FakeOllama(["embed:0.6b"])
    seen: list[str] = []
    m = manage.install(paths, rt, "small:4b", _settings(), seen.append)
    assert m.name == "small:4b" and "pulling 50%" in seen
    rt.registry["huge:30b"] = RegistryInfo("huge:30b", 18 * GB, APACHE, True)
    with pytest.raises(ValueError, match="not installing huge:30b"):
        manage.install(paths, rt, "huge:30b", _settings(), seen.append)
    assert "huge:30b" not in rt.names
    log = (paths.agents_dir / "models" / "history.jsonl").read_text().splitlines()
    assert [json.loads(x)["op"] for x in log] == ["install"]


def test_install_removes_a_model_whose_runtime_licence_is_not_free(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy, "free_disk", lambda _p: 100 * GB)
    rt = FakeOllama([])  # registry says Apache, runtime card says llama-community
    with pytest.raises(ValueError, match="removed llama:3b again"):
        manage.install(paths, rt, "llama:3b", _settings(), lambda _s: None)
    assert rt.deleted == ["llama:3b"]


def test_update_reports_changed_current_and_skipped(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(policy, "free_disk", lambda _p: 100 * GB)
    rt = FakeOllama(["small:4b", "tiny:1b"])
    rt.registry["tiny:1b"] = RegistryInfo(
        "tiny:1b", GB, "LLAMA 3.2 COMMUNITY LICENSE", True
    )
    out = {
        u.model: u for u in manage.update(paths, rt, _settings(), [], lambda _s: None)
    }
    assert out["small:4b"].status == "updated"
    assert out["tiny:1b"].status == "skipped" and "not free" in out["tiny:1b"].detail
    again = manage.update(
        paths, rt, _settings(), ["small:4b", "nope:1b"], lambda _s: None
    )
    assert [u.status for u in again] == [
        "current",
        "skipped",
    ]  # same digest: nothing new


def test_uninstall(paths: HubPaths) -> None:
    rt = FakeOllama(["small:4b"])
    manage.uninstall(paths, rt, "small:4b")
    assert rt.deleted == ["small:4b"]
    with pytest.raises(ValueError, match="not installed"):
        manage.uninstall(paths, rt, "small:4b")


def test_status_is_json_ready(paths: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy, "power_state", lambda: AC)
    st = manage.status(paths, FakeOllama())
    json.dumps(st)
    assert st["runtime"]["reachable"] and set(st["routes"]) == set(KINDS)
    llama = next(m for m in st["models"] if m["name"] == "llama:3b")
    assert llama["allowed"] is False
    assert st["routes"]["autocomplete"]["delegable"] is False


# ---- delegate -----------------------------------------------------------------
def test_delegate_labels_checks_and_logs_usage(paths: HubPaths) -> None:
    rt = FakeOllama()
    rt.reply = "Fixed ABC-12 in src/a.py and ABC-99."
    r = delegate.run(paths, "summarise", "Fixed ABC-12 in src/a.py", rt=rt, power=AC)
    assert r.model == "small:4b" and r.label == "local-draft"
    assert r.unverified == ["ABC-99"] and "ABC-99 ⚠" in r.text
    assert r.render().startswith("_local-draft by `small:4b`")
    assert rt.chats[0]["max_tokens"] == KINDS["summarise"].max_tokens
    usage = json.loads((paths.agents_dir / "models" / "usage.jsonl").read_text())
    assert usage["unverified"] == 1 and "text" not in usage


def test_delegate_classify_and_extract_clean_output(paths: HubPaths) -> None:
    rt = FakeOllama()
    rt.reply = "The label is: Backend."
    assert (
        delegate.run(
            paths, "classify", "x", labels=["frontend", "backend"], rt=rt, power=AC
        ).text
        == "backend"
    )
    rt.reply = 'Here you go: {"service": "binder", "env": null} done'
    out = delegate.run(
        paths, "extract", "binder failed", fields=["service", "env"], rt=rt, power=AC
    )
    assert json.loads(out.text) == {"service": "binder", "env": None}
    with pytest.raises(ValueError, match="--labels"):
        delegate.run(paths, "classify", "x", rt=rt, power=AC)


def test_delegate_refuses_what_it_should_not_do(paths: HubPaths) -> None:
    rt = FakeOllama()
    for kind, text, msg in (
        ("autocomplete", "x", "cannot be delegated"),
        ("embed", "x", "cannot be delegated"),
        ("summarise", " ", "nothing to work on"),
        ("summarise", "x" * (delegate.MAX_INPUT_CHARS + 1), "split it"),
    ):
        with pytest.raises(ValueError, match=msg):
            delegate.run(paths, kind, text, rt=rt, power=AC)
    with pytest.raises(ValueError, match="not installed"):
        delegate.run(paths, "summarise", "x", model="nope:1b", rt=rt, power=AC)
    r = delegate.run(paths, "summarise", "x", rt=FakeOllama(["embed:0.6b"]), power=AC)
    assert r.model is None and "Do this task yourself" in r.render()


def test_guard_keeps_uninstall_human_only() -> None:
    assert (
        guard.classify_shell("workgraph agents models uninstall x", {}).rule
        == "hub-human-only"
    )
    assert (
        guard.classify_shell("workgraph agents models install x", {}).rule
        != "hub-human-only"
    )
    assert (
        guard.classify_shell("workgraph agents delegate summarise --text x", {}).rule
        != "hub-human-only"
    )


def test_unknown_registry_licence(
    paths: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some manifests carry no licence layer: update trusts the installed copy's
    licence; install needs --licence-after-pull and still checks after."""
    monkeypatch.setattr(policy, "free_disk", lambda _p: 100 * GB)
    rt = FakeOllama(["embed:0.6b"])
    rt.registry["embed:0.6b"] = RegistryInfo("embed:0.6b", GB, "", True)
    [u] = manage.update(paths, rt, _settings(), ["embed:0.6b"], lambda _s: None)
    assert u.status == "updated"
    rt.registry["small:4b"] = RegistryInfo("small:4b", GB, "", True)
    with pytest.raises(ValueError, match="licence-after-pull"):
        manage.install(paths, rt, "small:4b", _settings(), lambda _s: None)
    m = manage.install(
        paths, rt, "small:4b", _settings(), lambda _s: None, licence_after_pull=True
    )
    assert m.licence == "apache-2.0"
    rt.registry["llama:3b"] = RegistryInfo("llama:3b", GB, "", True)
    with pytest.raises(ValueError, match="removed llama:3b again"):
        manage.install(
            paths, rt, "llama:3b", _settings(), lambda _s: None, licence_after_pull=True
        )


def test_think_value_maps_gpt_oss_to_levels() -> None:
    from workgraph.agents.localmodels.runtime import think_value

    assert think_value("gpt-oss:20b", False) == "low"
    assert think_value("gpt-oss:120b", True) == "high"
    assert think_value("library/gpt-oss:20b", False) == "low"
    assert think_value("qwen3.5:9b", False) is False
    assert think_value("qwen3.5:9b", True) is True


class _Restarting:
    """A pull on bad wifi: the layer keeps restarting from lower percentages."""

    def pull(self, name: str) -> Iterator[dict[str, Any]]:
        for pct in [50, 60, 70, 66, 70, 69, 70, 68, 70, 65]:
            yield {"status": "pulling 78b0", "total": 100, "completed": pct}


def test_a_pull_that_never_gets_past_its_best_is_stopped() -> None:
    t = [0.0]

    def clock() -> float:
        t[0] += 600  # every progress line 10 minutes apart
        return t[0]

    with pytest.raises(manage.PullStalled, match="no download progress"):
        manage._pull(_Restarting(), "bespoke-minicheck", lambda _s: None, clock)  # type: ignore[arg-type]
    assert isinstance(manage.PullStalled("x"), ModelRuntimeError)  # CLI shows it


def test_a_slow_but_moving_pull_is_not_stopped() -> None:
    class Slow:
        def pull(self, name: str) -> Iterator[dict[str, Any]]:
            for pct in range(1, 101):
                yield {"status": "pulling 78b0", "total": 100, "completed": pct}
            yield {"status": "verifying sha256 digest"}
            yield {"status": "success"}

    t = [0.0]

    def clock() -> float:
        t[0] += 1500  # 25 minutes per percent: slow, but always forward
        return t[0]

    manage._pull(Slow(), "big:30b", lambda _s: None, clock)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "error",
    [
        manage.PullStalled("x: no download progress for 15 min"),
        ModelRuntimeError(
            'pull m: Get "https://r2/x": dial tcp: lookup r2: no such host'
        ),
        ModelRuntimeError("pull m: <urlopen error timed out>"),
    ],
)
def test_network_failures_of_a_pull_are_retried_later(error: Exception) -> None:
    assert manage.network_failure(error)


def test_a_model_problem_is_not_a_network_failure() -> None:
    assert not manage.network_failure(ModelRuntimeError("pull m: file does not exist"))
    assert not manage.network_failure(ValueError("not installing m: too big"))


def test_checker_models_are_never_routed_as_chat_models() -> None:
    show = {"capabilities": ["completion"], "model_info": {}}
    assert "chat" not in model_from({"name": "granite3-guardian:2b"}, show).capabilities
    assert "chat" not in model_from({"name": "bespoke-minicheck"}, show).capabilities
    assert "chat" in model_from({"name": "granite3.3:8b"}, show).capabilities


def test_ollama_sends_custom_messages_as_given() -> None:
    sent: list[dict[str, Any]] = []
    rt = Ollama(url="http://127.0.0.1:11434")

    def req(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        sent.append(payload)
        return {"message": {"content": "No"}}

    rt._req = req  # type: ignore[method-assign]
    msgs = [{"role": "system", "content": "groundedness"}]
    assert (
        rt.chat("g:2b", "", "", max_tokens=8, num_ctx=1, timeout=1, messages=msgs)[
            "text"
        ]
        == "No"
    )
    assert sent[0]["messages"] == msgs  # no clock line added to the system role
