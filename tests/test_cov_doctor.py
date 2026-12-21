# SPDX-License-Identifier: Apache-2.0
"""Coverage for agents/doctor.py: unreadable inputs and rarely seen states."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workgraph.agents import doctor, doctor_checks, doctor_skills
from workgraph.agents.context import HubPaths


@pytest.fixture
def hub(tmp_path: Path) -> HubPaths:
    paths = HubPaths(tmp_path)
    paths.agents_dir.mkdir(parents=True, exist_ok=True)
    return paths


def _boom(exc: Exception) -> Any:
    def raise_it(*_a: object, **_k: object) -> Any:
        raise exc

    return raise_it


def test_workgraph_version_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor, "version", _boom(doctor.PackageNotFoundError("workgraph"))
    )
    assert doctor.workgraph_version() == "unknown"


def test_front_matter_folds_indented_lines() -> None:
    text = "---\nname: x\ndescription: first\n  second\n\nother: y\n---\nbody"
    fm = doctor._front_matter(text)
    assert fm["name"] == "x"
    assert fm["description"].startswith("first")
    assert "second" in fm["description"]


def test_description_limit_by_pattern() -> None:
    rules = {"description_max": {"cmp-*": 300, "bad-*": "x"}}
    assert doctor.description_limit(rules, "cmp-workgraph-x") == 300
    assert doctor.description_limit(rules, "bad-one") == doctor.DEFAULT_DESCRIPTION_MAX
    assert doctor.description_limit({}, "a") == doctor.DEFAULT_DESCRIPTION_MAX


def test_check_skills_skips_hidden_folders_and_bad_hub(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    (hub.skills_dir / ".git").mkdir(parents=True)
    monkeypatch.setattr(
        doctor_skills, "load_enabled", _boom(ValueError("bad hub.json"))
    )
    found = doctor.check_skills(hub)
    assert not any(".git" in f.message for f in found)


@pytest.mark.parametrize(
    "check",
    [
        doctor.check_mcp_health,
        doctor.check_mcp_risk,
        doctor.check_launchers,
        doctor.check_readonly_proxy,
    ],
)
def test_registry_unreadable_means_no_findings(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch, check: Any
) -> None:
    monkeypatch.setattr(doctor, "load_registry", _boom(ValueError("broken")))
    monkeypatch.setattr(doctor_checks, "load_registry", _boom(ValueError("broken")))
    assert check(hub) == []


def test_check_mcp_reports_unreadable_registry(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_checks, "load_registry", _boom(ValueError("bad json")))
    found = doctor.check_mcp(hub)
    assert found == [
        doctor.Finding(
            "error", "mcp", "servers.json unreadable: bad json", "fix the JSON"
        )
    ]


def test_launcher_dirs_without_registry(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_skills, "load_registry", _boom(OSError("gone")))
    assert doctor._launcher_dirs(hub) == {(hub.mcp_dir / "bin").resolve()}


def test_check_hooks_reports_unreadable_hub(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_checks, "load_enabled", _boom(ValueError("broken")))
    found = doctor.check_hooks(hub)
    assert any("hub.json unreadable: broken" in f.message for f in found)


def test_check_clients_unreadable_hub(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "load_enabled", _boom(OSError("x")))
    # every client is then checked as if enabled; it must not raise
    assert isinstance(doctor.check_clients(hub), list)


def test_guard_built_missing_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from workgraph.agents import guard

    monkeypatch.setattr(guard, "__file__", "/nonexistent/guard.py")
    assert doctor._guard_built() == 0.0


def test_check_guard_log_counts_recent_audit_rows(hub: HubPaths) -> None:
    folder = hub.agents_dir / "guard"
    folder.mkdir()
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    rows = [
        {"ts": now, "severity": "deny", "rule": "kube-mutate"},
        {"ts": now, "severity": "deny", "rule": "kube-mutate"},
        {"ts": now, "severity": "ask", "rule": "git-push"},
        {"ts": "2000-01-01T00:00:00", "severity": "ask", "rule": "old"},
        {"severity": "ask"},
    ]
    lines = [json.dumps(r) for r in rows] + ["not json"]
    (folder / "audit.jsonl").write_text("\n".join(lines), encoding="utf-8")
    found = doctor.check_guard_log(hub)
    assert len(found) == 1
    assert found[0].level == "info"
    assert "ask:git-push x1" in found[0].message
    assert "deny:kube-mutate x2" in found[0].message
    assert "old" not in found[0].message


def test_check_guard_log_old_audit_only(hub: HubPaths) -> None:
    folder = hub.agents_dir / "guard"
    folder.mkdir()
    row = {"ts": "2000-01-01T00:00:00", "severity": "ask", "rule": "old"}
    (folder / "audit.jsonl").write_text(json.dumps(row), encoding="utf-8")
    assert doctor.check_guard_log(hub) == []


def test_check_instructions_oversized_and_duplicate_claude_block(
    hub: HubPaths,
) -> None:
    hub.instructions.parent.mkdir(parents=True, exist_ok=True)
    hub.instructions.write_text(
        "x" * (doctor.MAX_INSTRUCTIONS_BYTES + 1), encoding="utf-8"
    )
    claude = hub.home / ".claude" / "CLAUDE.md"
    claude.parent.mkdir(parents=True)
    mark = doctor.MARK_START.split(" (")[0]
    claude.write_text(f"{mark}\na\n{mark}\nb\n", encoding="utf-8")
    found = doctor.check_instructions(hub)
    levels = {f.level for f in found}
    assert "warn" in levels and "error" in levels


def test_check_lessons_unreadable(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "list_lessons", _boom(ValueError("bad ledger")))
    found = doctor.check_lessons(hub)
    assert found[0].level == "error" and "bad ledger" in found[0].message
    assert doctor.check_lessons_waiting(hub) == []


def test_check_lessons_waiting_over_limit(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = [("id", {"count": 1})] * (doctor.LESSONS_WAITING_LIMIT + 1)
    monkeypatch.setattr(doctor, "list_lessons", lambda *_a: many)
    found = doctor.check_lessons_waiting(hub)
    assert found[0].level == "warn"
    assert f"{doctor.LESSONS_WAITING_LIMIT + 1} lessons wait" in found[0].message


def test_check_todo_unreadable(hub: HubPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "list_items", _boom(OSError("locked")))
    found = doctor.check_todo(hub)
    assert found[0].message == "queue unreadable: locked"


def test_check_mcp_health_states(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_probe

    servers = {
        "failed": {"command": "a"},
        "away": {"command": "b"},
        "flaky": {"command": "c"},
        "fine": {"command": "d"},
    }
    monkeypatch.setattr(
        doctor_checks, "load_registry", lambda _p: SimpleNamespace(servers=servers)
    )
    monkeypatch.setattr(mcp_probe, "entry_sha", lambda _e: "sha")
    health = {
        "failed": {"entry_sha": "sha", "status": mcp_probe.FAILED, "error": "x"},
        "away": {"entry_sha": "sha", "status": mcp_probe.UNREACHABLE, "error": "vpn"},
        "flaky": {"entry_sha": "sha", "status": "ok", "flaky": True},
        "fine": {"entry_sha": "sha", "status": "ok"},
    }
    monkeypatch.setattr(mcp_probe, "load_health", lambda _p: health)
    found = {f.message.split(":")[0]: f for f in doctor.check_mcp_health(hub)}
    assert set(found) == {"failed", "away", "flaky"}
    assert found["away"].level == "info"
    assert "answered only on retry" in found["flaky"].message


def test_script_shell_unreadable(tmp_path: Path) -> None:
    assert doctor._script_shell(tmp_path / "missing.sh") is None


def test_check_launchers_without_shell_and_secret_mode(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = hub.mcp_dir / "bin" / "launch.sh"
    script.parent.mkdir(parents=True)
    script.write_text(
        "#!/bin/bash\nsecurity find-generic-password -s x\n", encoding="utf-8"
    )
    os.chmod(script, 0o755)
    servers = {"s": {"command": str(script)}}
    monkeypatch.setattr(
        doctor_checks, "load_registry", lambda _p: SimpleNamespace(servers=servers)
    )
    monkeypatch.setattr(doctor_checks.shutil, "which", lambda _n: None)
    found = doctor.check_launchers(hub)
    assert [f.fix for f in found] == [f"chmod 700 {hub.display(script)}"]


def test_check_secrets_bad_specs(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import mcp_clients

    monkeypatch.setattr(mcp_clients, "mcp_specs", _boom(ValueError("bad clients")))
    assert isinstance(doctor.check_secrets(hub), list)


def test_check_handoff_files(hub: HubPaths) -> None:
    (hub.agents_dir / "HANDOFF.md").write_text("x", encoding="utf-8")
    found = doctor.check_handoff_files(hub)
    assert found and {f.level for f in found} == {"info"}
    assert "hand-written handover" in found[0].message


def test_check_agent_files_levels(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import lint

    rows = [
        SimpleNamespace(
            level="over", unit="lines", kind="skill", hard=10, path="a#x", value=12
        ),
        SimpleNamespace(level="invalid", path="b", detail="no front matter"),
        SimpleNamespace(level="ok", path="c"),
    ]
    monkeypatch.setattr(lint, "run_lint", lambda _p: SimpleNamespace(results=rows))
    found = doctor.check_agent_files(hub)
    assert [f.fix for f in found] == [
        "split it: workgraph agents split-doc FILE (skill agent-hub)",
        "workgraph agents lint --fix",
    ]
    assert found[1].message == "b: no front matter"
    monkeypatch.setattr(lint, "run_lint", _boom(ValueError("bad budgets")))
    found = doctor.check_agent_files(hub)
    assert found == [
        doctor.Finding(
            "warn", "agent-files", "bad budgets", "fix ~/.agents/budgets.json"
        )
    ]


def test_check_skill_size_cache_and_quick_bounds(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import bundle

    names = ["alpha", "beta", "gamma", "delta"]
    bodies = {
        "alpha": "a" * 500,
        "beta": "a" * 500,
        "gamma": "abcdefghij" * 60,
        "delta": "z" * 3000,
    }
    for name in names:
        folder = hub.skills_dir / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\n---\n{bodies[name]}", encoding="utf-8"
        )
    monkeypatch.setattr(bundle, "owned_skills", lambda _p: names)
    cache = hub.agents_dir / "health" / "skill-duplicates.json"
    cache.parent.mkdir(parents=True)
    cache.write_text("[]", encoding="utf-8")  # not a dict: ignored
    found = doctor.check_skill_size(hub)
    assert len(found) == 1
    assert "alpha" in found[0].message and "beta" in found[0].message
    again = doctor.check_skill_size(hub)  # cached ratios
    assert again == found


def test_check_version_unreadable_stamp(hub: HubPaths) -> None:
    doctor.stamp_path(hub).write_text("{not json", encoding="utf-8")
    found = doctor.check_version(hub)
    assert found[0].message == ".hub-version unreadable"


def test_check_proposals_lists_staged(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import pending

    monkeypatch.setattr(pending, "list_proposals", lambda _p: [{"id": "p1"}])
    monkeypatch.setattr(pending, "stray_proposals", lambda _p: [])
    found = doctor.check_proposals(hub)
    assert found[0].message == "1 staged proposal(s): p1"
    assert found[0].fix == pending.APPLY_COMMAND


def test_models_in_use_skips_broken_configs(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.evolve import config as evolve_cfg
    from workgraph.agents.study import config as study_cfg

    monkeypatch.setattr(study_cfg, "load", _boom(ValueError("broken")))
    monkeypatch.setattr(
        evolve_cfg, "load", lambda _p: SimpleNamespace(models=SimpleNamespace())
    )
    from workgraph.agents.study import models

    monkeypatch.setattr(
        models,
        "pick",
        lambda *_a, **_k: SimpleNamespace(writer="m1", reviewer="", embedder=None),
    )
    out = doctor._models_in_use(hub, [{"name": "m1", "gb": 1}])
    assert out == {"m1": ["evolve writer"]}


def test_check_personal_scripts_bad_config(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import adopt

    monkeypatch.setattr(adopt, "scan", _boom(ValueError("bad adopt.toml")))
    found = doctor.check_personal_scripts(hub)
    assert found == [
        doctor.Finding("error", "adopt", "bad adopt.toml", "fix ~/.agents/adopt.toml")
    ]


def test_check_personal_launchagents_blocked(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents import adopt_launchd

    agents = [
        SimpleNamespace(state="blocked", label="com.x", blockers=["no trigger"]),
        SimpleNamespace(state="other", label="com.y", blockers=[]),
    ]
    monkeypatch.setattr(adopt_launchd, "scan", lambda _p: agents)
    found = doctor.check_personal_launchagents(hub)
    assert len(found) == 1
    assert "cannot move to the schedule yet: no trigger" in found[0].message


def test_check_model_clients_bad_config(
    hub: HubPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workgraph.agents.localmodels import clients as lmc

    monkeypatch.setattr(lmc, "check", _boom(ValueError("bad toml")))
    found = doctor.check_model_clients(hub, probe=lambda *_a: None)
    assert found[0].level == "error" and found[0].message == "bad toml"


def test_render_empty() -> None:
    assert doctor.render([]) == ["OK: no problems found"]
