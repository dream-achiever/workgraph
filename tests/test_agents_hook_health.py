# SPDX-License-Identifier: Apache-2.0
"""Hook health and the VS Code / Junie hook formats (plan v3 D8, ADR-0068)."""

from __future__ import annotations

import json
from pathlib import Path

from workgraph.agents import guard, hook_health
from workgraph.agents.client_table import load_clients
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.agents.hooks import builtin_hooks, sync_hooks


def _claude_hooks(home: Path, commands: dict[str, list[str]]) -> None:
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    data = {
        "hooks": {
            event: [{"hooks": [{"type": "command", "command": c}]} for c in cmds]
            for event, cmds in commands.items()
        }
    }
    (home / ".claude/settings.json").write_text(json.dumps(data), encoding="utf-8")


def test_client_table_has_verified_vscode_and_junie() -> None:
    clients = load_clients(HubPaths(Path("/nonexistent")))
    vscode, junie = clients["vscode"].hooks, clients["junie"].hooks
    assert vscode is not None and vscode.path == ".copilot/hooks/workgraph.json"
    assert vscode.events == {
        "prompt_submit": "UserPromptSubmit",
        "pre_tool": "PreToolUse",
        "post_tool": "PostToolUse",
    }
    assert junie is not None and junie.path == ".junie/config.json"
    assert junie.events["pre_tool"] == "PreToolUse" and "post_tool" not in junie.events
    codex = clients["codex"].hooks
    assert codex is not None and codex.path == ".codex/hooks.json"
    assert codex.events == {"prompt_submit": "UserPromptSubmit"}  # no guard
    for name in ("kiro", "copilot"):
        assert clients[name].hooks is None  # not verified: no guard written


def test_sync_writes_prompt_trigger_for_codex_and_vscode(tmp_path: Path) -> None:
    from workgraph.agents.trigger import add_trigger

    (tmp_path / ".copilot/hooks").mkdir(parents=True)
    (tmp_path / ".codex").mkdir()
    other = {"type": "command", "command": "other-tool hook"}
    (tmp_path / ".codex/hooks.json").write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [other]}]}})
    )
    add_trigger(tmp_path, "t", "msg", pattern="x")
    ctx = SyncContext(HubPaths(tmp_path))
    sync_hooks(ctx)
    cx = json.loads((tmp_path / ".codex/hooks.json").read_text())["hooks"]
    groups = cx["UserPromptSubmit"]
    assert groups[0]["hooks"][0] == other  # other tools' hooks kept, first
    inner = groups[1]["hooks"][0]
    assert "workgraph.agents.trigger --client codex" in inner["command"]
    assert "matcher" not in groups[1] and set(cx) == {"UserPromptSubmit"}
    vs = json.loads((tmp_path / ".copilot/hooks/workgraph.json").read_text())
    assert any(
        "workgraph.agents.trigger --client vscode" in e["command"]
        for e in vs["hooks"]["UserPromptSubmit"]
    )


def test_doctor_keeps_codex_a_warning_not_a_missing_guard_error(
    tmp_path: Path,
) -> None:
    from workgraph.agents.doctor import check_hooks

    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/hooks.json").write_text('{"hooks": {}}')
    findings = check_hooks(HubPaths(tmp_path))
    codex = [f for f in findings if f.message.startswith("codex")]
    assert codex and all(f.level == "warn" for f in codex)


def test_sync_writes_guard_for_vscode_and_junie(tmp_path: Path) -> None:
    (tmp_path / ".copilot/hooks").mkdir(parents=True)
    (tmp_path / ".junie").mkdir()
    (tmp_path / "Library/Application Support/Code/User").mkdir(parents=True)
    ctx = SyncContext(HubPaths(tmp_path))
    sync_hooks(ctx)
    vs = json.loads((tmp_path / ".copilot/hooks/workgraph.json").read_text())
    assert any("--client vscode" in e["command"] for e in vs["hooks"]["PreToolUse"])
    ju = json.loads((tmp_path / ".junie/config.json").read_text())
    entry = ju["hooks"]["PreToolUse"][0]
    assert entry["matcher"] == "*" and "--client junie" in entry["hooks"][0]["command"]
    assert "SessionStart" in ju["hooks"]  # session block reaches Junie too
    assert any(h["managed"] for h in builtin_hooks(ctx).values())


def test_guard_output_contracts() -> None:
    decision = guard.Decision(guard.ASK, "x", "risky", fix="ask the developer")
    code, out, _ = guard.respond("vscode", decision)
    assert code == 0
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"
    code, out, _ = guard.respond("junie", decision)
    assert code == 0 and json.loads(out)["decision"] == "ask"
    code, _, err = guard.respond("cursor", guard.Decision(guard.DENY, "x", "no"))
    assert code == 2 and "workgraph guard" in err


def test_guard_reads_vscode_tool_names() -> None:
    payload = {"tool_name": "run_in_terminal",
               "tool_input": {"command": "kubectl delete pod x -n prod"}}  # fmt: skip
    decision, _ = guard.classify(payload, {})
    assert decision.severity != guard.ALLOW


def test_inventory_and_findings_with_budget(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    _claude_hooks(tmp_path, {"UserPromptSubmit": ["a", "b"], "PreToolUse": ["c"]})
    rows = {(r.client, r.event): r for r in hook_health.inventory(paths)}
    assert rows[("claude", "prompt_submit")].commands == ("a", "b")
    notes = hook_health.findings(paths)
    assert any("not measured" in m for _, m, _ in notes)
    cache = {"clients": {"claude": {"prompt_submit": {
        "count": 2, "total_ms": 1500,
        "commands": [{"command": "a", "median_ms": 1400},
                     {"command": "b", "median_ms": 100}],
    }}}}  # fmt: skip
    (tmp_path / ".agents").mkdir()
    hook_health.cache_path(paths).write_text(json.dumps(cache))
    warns = [m for level, m, _ in hook_health.findings(paths) if level == "warn"]
    assert len(warns) == 1 and "1500 ms" in warns[0] and "slowest: a" in warns[0]
    (tmp_path / ".agents/budgets.json").write_text(
        json.dumps({"hook_ms": {"prompt_submit": 2000}})
    )
    assert not [1 for level, _, _ in hook_health.findings(paths) if level == "warn"]


def test_budgets_file_with_hook_ms_still_lints(tmp_path: Path) -> None:
    from workgraph.agents.lint import load_budgets

    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents/budgets.json").write_text(json.dumps({"hook_ms": {}}))
    assert load_budgets(HubPaths(tmp_path)).hard("skill") == 150


def test_measure_uses_throwaway_home_and_times_out(tmp_path: Path) -> None:
    paths = HubPaths(tmp_path)
    marker = tmp_path / "touched"
    _claude_hooks(
        tmp_path,
        {
            "UserPromptSubmit": ['touch "$HOME/probe"; cat >/dev/null'],
            "PreToolUse": ["true"],
        },
    )
    timing = hook_health.time_command("sleep 5", {}, runs=1, timeout=0.2)
    assert timing["status"] == "timeout"
    result = hook_health.measure(paths, runs=1)
    assert result["clients"]["claude"]["prompt_submit"]["count"] == 1
    assert not (tmp_path / "probe").exists() and not marker.exists()
    assert hook_health.load_cache(paths)["clients"]


def test_rule_only_lists_hookless_clients(tmp_path: Path) -> None:
    for folder in (".codex", ".claude", "Library/Application Support/Code/User"):
        (tmp_path / folder).mkdir(parents=True)
    rules = hook_health.rule_only(HubPaths(tmp_path))
    assert "production guard" in rules["codex"]
    assert "claude" not in rules
    assert "production guard" not in rules["vscode"]
    assert any("session block" in b for b in rules["vscode"])


def test_prompt_only_hook_client_is_not_guarded(tmp_path: Path) -> None:
    from workgraph.agents.mcp_admin import guarded_clients

    guarded = guarded_clients(HubPaths(tmp_path))
    assert "codex" not in guarded  # prompt hook only: label-only MCP stays out
    assert {"claude", "vscode", "junie"} <= guarded
