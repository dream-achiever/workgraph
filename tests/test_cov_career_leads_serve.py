# SPDX-License-Identifier: Apache-2.0
"""Leads board server (ADR-0084): form fill and draft endpoints, reveal,
request guards, detached start and the LaunchAgent helpers. The model,
``open``, ``launchctl`` and ``Popen`` are faked; the server binds 127.0.0.1
only and the hub lives in tmp_path."""

from __future__ import annotations

import datetime as dt
import json
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph import daemon
from workgraph.agents import HubPaths
from workgraph.agents.career import cli as career_cli
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import formfill, resumes, runner, serve
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import write_obj


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _lead(i: str, title: str, text: str = "") -> Lead:
    return Lead(
        source="t",
        label="Test",
        url=f"https://example.com/j/{i}",
        title=title,
        company=f"Co{i}",
        text=text,
        id=i,
        night="fit",
    )


@pytest.fixture
def seeded(paths: HubPaths, tmp_path: Path) -> lcfg.LeadsConfig:
    general = tmp_path / "general.md"
    general.write_text("Java Python Kafka Redis AWS Docker microservices")
    other = tmp_path / "other.md"
    other.write_text("Technical Interviewing Candidate Evaluation")
    cfg = lcfg.LeadsConfig(
        tz="Asia/Kolkata",
        resumes=[
            resumes.Resume("general", str(general)),
            resumes.Resume("other", str(other)),
        ],
    )
    lcfg.save(paths, cfg)
    write_obj(
        runner.day_path(paths, dt.date(2026, 11, 24)),
        {
            "day": "2026-11-24",
            "generated": "2026-11-24T19:30:00",
            "new_ids": ["a"],
            "leads": [_lead("a", "Backend Engineer", "Kafka Redis").to_json()],
        },
    )
    return cfg


# ------------------------------------------------------------------ fill/draft
def test_fill_data_uses_board_link_and_resume(
    paths: HubPaths, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def build(
        p: Any, cfg: Any, lead: Any, link: Any, sug: Any, get: Any, skills: Any
    ) -> dict[str, Any]:
        seen.update(link=link, sug=sug, skills=skills)
        return {"fields": [], "lead": lead.id}

    monkeypatch.setattr(formfill, "build", build)
    assert serve.fill_data(paths, "a") == {"fields": [], "lead": "a"}
    assert seen["link"].url == "https://example.com/j/a"
    assert "not looked up yet" in str(seen["link"])
    assert seen["sug"].name == "general"
    with pytest.raises(ValueError, match="no lead 'zz'"):
        serve.fill_data(paths, "zz")


def test_resume_for_named_and_unknown(paths: HubPaths, seeded: Any) -> None:
    lead = runner.find_lead(paths, "a")
    sug, skills = serve._resume_for(paths, seeded, lead, "other")
    assert sug is not None and sug.name == "other" and skills == []
    with pytest.raises(ValueError, match="no résumé named 'ghost'"):
        serve._resume_for(paths, seeded, lead, "ghost")


def test_draft_answer_paths(
    paths: HubPaths, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="no question"):
        serve.draft_answer(paths, "a", "   ")
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: None)
    with pytest.raises(ValueError, match="no local model"):
        serve.draft_answer(paths, "a", "Why us?")
    monkeypatch.setattr(career_cli, "try_models", lambda p, c: ("chat", "w:9b", []))
    monkeypatch.setattr(formfill, "draft", lambda *a: ("", ""))
    with pytest.raises(ValueError, match="returned nothing"):
        serve.draft_answer(paths, "a", "Why us?")
    monkeypatch.setattr(
        formfill,
        "draft",
        lambda c, m, q, lead, text: (f"Because {lead.company}", "check numbers"),
    )
    got = serve.act(paths, "draft", {"id": "a", "label": "Why\n us?"})
    assert got == {"ok": True, "answer": "Because Coa", "note": "check numbers"}
    assert formfill.saved_drafts(paths, "a")


def test_draft_needs_a_resume(
    paths: HubPaths, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    lcfg.save(paths, lcfg.LeadsConfig(tz="Asia/Kolkata"))
    with pytest.raises(ValueError, match="add a résumé first"):
        serve.draft_answer(paths, "a", "Why us?")


def test_reveal_opens_finder_on_mac_only(
    paths: HubPaths, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[list[str]] = []
    monkeypatch.setattr(serve.subprocess, "run", lambda argv, **k: opened.append(argv))
    monkeypatch.setattr(serve.sys, "platform", "darwin")
    got = serve.act(paths, "reveal", {"id": "a", "resume": "general"})
    assert got["ok"] and got["path"].endswith("general.md")
    assert opened == [["/usr/bin/open", "-R", got["path"]]]
    monkeypatch.setattr(serve.sys, "platform", "linux")
    serve.act(paths, "reveal", {"id": "a", "resume": "general"})
    assert len(opened) == 1


# ------------------------------------------------------------------ server
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def live(paths: HubPaths, seeded: Any) -> Iterator[tuple[str, str]]:
    port = _free_port()
    handler = serve.make_handler(paths, port, "tok")
    server = serve.ThreadingHTTPServer(("127.0.0.1", port), handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}", f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def _call(url: str, data: bytes | None = None, **headers: str) -> tuple[int, Any]:
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read() or b"{}")


def test_get_routes_and_errors(live: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    base, _ = live
    monkeypatch.setenv("WORKGRAPH_LEADS_LOG", "1")
    assert _call(base + "/nope") == (404, {"error": "not found"})
    monkeypatch.setattr(serve, "fill_data", lambda p, i: {"id": i})
    assert _call(base + "/api/fill?id=a") == (200, {"id": "a"})

    def bad(p: Any, i: str) -> Any:
        raise ValueError("bad id") if i == "v" else OSError("disk")

    monkeypatch.setattr(serve, "fill_data", bad)
    assert _call(base + "/api/fill?id=v") == (400, {"error": "bad id"})
    assert _call(base + "/api/fill?id=o") == (500, {"error": "disk"})


def test_post_body_guards(live: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    base, origin = live
    ok = {"X-Board-Token": "tok", "Origin": origin}
    code, out = _call(base + "/api/skip", b"[1]", **ok)
    assert code == 400 and out["error"] == "body must be an object"
    code, out = _call(base + "/api/skip", b"x" * (serve.MAX_BODY + 1), **ok)
    assert code == 400 and out["error"] == "body size"
    monkeypatch.setattr(serve, "act", lambda p, a, b: {"ok": True, "action": a})
    code, out = _call(base + "/api/skip", b'{"id": "a"}', **{"X-Board-Token": "tok"})
    assert code == 200 and out == {"ok": True, "action": "skip"}


# ------------------------------------------------------------------ detached
def test_running_and_start_detached(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = lcfg.LeadsConfig(port=_free_port())
    assert serve.running(cfg, 0.2) is False

    class Resp:
        status = 200

        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(serve.urllib.request, "urlopen", lambda u, timeout: Resp())
    assert serve.running(cfg) is True
    assert serve.start_detached(cfg) is True


def test_start_detached_spawns_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = lcfg.LeadsConfig()
    started: list[list[str]] = []
    monkeypatch.setattr(
        serve.subprocess, "Popen", lambda argv, **k: started.append(argv)
    )
    monkeypatch.setattr(daemon, "resolve_workgraph_executable", lambda: ["/bin/wg"])
    monkeypatch.setattr(serve.time, "sleep", lambda s: None)
    answers = iter([False, False, True])
    monkeypatch.setattr(serve, "running", lambda c, t=1.0: next(answers))
    assert serve.start_detached(cfg, wait=5.0) is True
    assert started == [["/bin/wg", "agents", "career", "leads", "serve"]]
    monkeypatch.setattr(serve, "running", lambda c, t=1.0: False)
    assert serve.start_detached(cfg, wait=0.0) is False


# ------------------------------------------------------------------ LaunchAgent
def test_install_and_remove_agent(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph import platform as platmod

    calls: list[str] = []
    monkeypatch.setattr(daemon, "_launchctl_bootout", lambda label: calls.append("out"))
    monkeypatch.setattr(
        daemon, "_launchctl_bootstrap", lambda dest, label: calls.append("in")
    )
    monkeypatch.setattr(daemon, "resolve_workgraph_executable", lambda: ["/bin/wg"])
    logs = tmp_path / "logs"
    mac = SimpleNamespace(
        name="darwin", default_paths=lambda: SimpleNamespace(log_dir=logs)
    )
    monkeypatch.setattr(platmod, "get_platform", lambda: mac)
    assert serve.agent_installed(paths) is False
    dest = serve.install_agent(paths, load=False)
    assert dest.is_file() and calls == [] and logs.is_dir()
    text = dest.read_text()
    assert serve.LABEL in text and "<string>serve</string>" in text
    serve.install_agent(paths)
    assert calls == ["out", "in"] and serve.agent_installed(paths)
    assert serve.remove_agent(paths) is True and not dest.exists()
    assert serve.remove_agent(paths) is False
    monkeypatch.setattr(platmod, "get_platform", lambda: SimpleNamespace(name="linux"))
    with pytest.raises(RuntimeError, match="macOS-only"):
        serve.install_agent(paths)


def test_chrome_profiles_bad_state(tmp_path: Path) -> None:
    assert serve.chrome_profiles(tmp_path) == {}
    state = tmp_path / serve.CHROME_STATE
    state.parent.mkdir(parents=True)
    state.write_text("{not json")
    assert serve.chrome_profiles(tmp_path) == {}
    state.write_text(
        json.dumps(
            {"profile": {"info_cache": {"Default": {"name": "Person 1"}, "Bad": "x"}}}
        )
    )
    assert serve.chrome_profiles(tmp_path) == {"Default": "Person 1"}
