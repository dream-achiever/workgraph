# SPDX-License-Identifier: Apache-2.0
"""CLI coverage for ``worktree``, ``preflight`` and ``graphify-ignore``.

Git, drift proofs, the hub work log and secret scanning are faked; the
checkout store is a real SQLite database under ``tmp_path``.
"""

from __future__ import annotations

import io
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest

import workgraph.__main__ as wg
import workgraph.checkouts as checkouts
import workgraph.drift as drift
import workgraph.index_health as ih
import workgraph.preflight as preflight
from workgraph.__main__ import main
from workgraph.checkouts import CheckoutStore, PinLineResult
from workgraph.db import Database, Migrator


def _config(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    cfg = tmp_path / "workgraph.toml"
    cfg.write_text(f'schema_version = 1\ndata_dir = "{data}"\n', encoding="utf-8")
    return cfg, data


def _store(data: Path) -> tuple[Database, CheckoutStore]:
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    return db, CheckoutStore(db)


def _pin(data: Path, path: Path, *, name: str = "prod", ref: str | None = "v1.0.0"):
    db, store = _store(data)
    try:
        return store.upsert(
            path,
            repo_path=path.parent / "repo",
            name=name,
            role="deployed",
            ref=ref,
            pinned_sha="a" * 40 if ref else None,
            evidence="release notes",
        )
    finally:
        db.close()


# ---- worktree list -------------------------------------------------------------------


def test_worktree_list_empty(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["worktree", "list", "--config", str(cfg)]) == 0
    assert "no checkouts with a role" in capsys.readouterr().out


def test_worktree_list_text_shows_each_state(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    states = {
        "a": {"present": False, "drifted": None},
        "b": {"present": True, "drifted": True},
        "c": {"present": True, "drifted": False},
        "d": {"present": True, "drifted": None},
    }
    for key in states:
        _pin(data, tmp_path / key)

    def fake_describe(c):
        st = states[c.path.name]
        return {
            "role": c.role,
            "path": str(c.path),
            "ref": c.ref if c.path.name != "d" else None,
            "pinned_sha": c.pinned_sha,
            "codegraph": "ok",
            "evidence": c.evidence if c.path.name == "a" else None,
            **st,
        }

    monkeypatch.setattr(checkouts, "describe", fake_describe)
    assert main(["worktree", "list", "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "[missing]" in out
    assert "[DRIFTED]" in out
    assert "[at pin]" in out
    assert "ref=- " in out and "[-]" in out
    assert out.count("evidence: release notes") == 1


# ---- worktree pin argument validation ------------------------------------------------


def test_worktree_pin_flags_need_check_newer(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    rc = main(["worktree", "pin", "r", "n", "--apply", "--config", str(cfg)])
    assert rc == 1
    assert "need --check-newer" in capsys.readouterr().err


def test_worktree_pin_requires_repo_name_ref(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    assert main(["worktree", "pin", "r", "--config", str(cfg)]) == 1
    assert "give REPO NAME --ref REF" in capsys.readouterr().err


def test_worktree_check_newer_rejects_ref(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    rc = main(["worktree", "pin", "--check-newer", "--ref", "v1", "--config", str(cfg)])
    assert rc == 1
    assert "--check-newer takes no --ref or --from" in capsys.readouterr().err


# ---- worktree pin --check-newer ------------------------------------------------------


def _result(c, **over) -> dict:
    base = {
        "path": str(c.path),
        "name": c.name,
        "repo": str(c.repo_path),
        "ref": c.ref,
        "pinned_sha": c.pinned_sha,
        "evidence": c.evidence,
        "skipped": "",
        "fetch_error": "",
        "series": "v1",
        "candidates": [],
        "proofs": [],
        "proof_errors": [],
        "rollback": None,
        "recovery": [],
    }
    base.update(over)
    return base


def test_check_newer_no_pins(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr(drift, "record_drift", lambda d, results: [])
    assert main(["worktree", "pin", "--check-newer", "--config", str(cfg)]) == 0
    assert "no pinned checkouts" in capsys.readouterr().out


def test_check_newer_text_report_with_apply_and_work_item(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    c1 = _pin(data, tmp_path / "wt1", name="prod")
    c2 = _pin(data, tmp_path / "wt2", name="prod")
    _pin(data, tmp_path / "wt3", name="other")
    _pin(data, tmp_path / "unpinned", name="prod", ref=None)

    calls: list[dict] = []

    def fake_check(checkout, *, fetch, proof_argv=None, incident=None):
        calls.append({"path": checkout.path.name, "fetch": fetch, "proof": proof_argv})
        if checkout.path.name == "wt2":
            return _result(checkout, skipped="dirty worktree")
        if not fetch:  # re-check after the move
            return _result(checkout, candidates=[])
        return _result(
            checkout,
            fetch_error="offline",
            candidates=[{"tag": "v1.1.0", "sha": "b" * 40}],
            proofs=[
                {
                    "tag": "v1.1.0",
                    "relation": "newer",
                    "proven": True,
                    "reason": "",
                    "evidence": "deploy log",
                },
                {
                    "tag": "v0.9.0",
                    "relation": "older",
                    "proven": False,
                    "reason": "no match",
                    "evidence": "-",
                },
            ],
            proof_errors=["exit 3"],
            rollback={"tag": "v0.9.0"},
            recovery=["v1.0.1", "v1.0.2"],
        )

    def fake_apply(store, checkout, result):
        return {"action": "moved", "tag": "v1.1.0"}

    started: list[tuple[str, str]] = []

    def fake_start_item(hub, title, project, **kw):
        started.append((title, project))
        # After a move, drift is re-measured from the new pin: no gaps left.
        assert kw["gaps"] == []
        return {"id": "W-7"}

    monkeypatch.setattr(drift, "check_checkout", fake_check)
    monkeypatch.setattr(drift, "apply_proven", fake_apply)
    monkeypatch.setattr(drift, "record_drift", lambda d, results: [results[0]])
    import workgraph.agents.worklog as worklog

    monkeypatch.setattr(worklog, "start_item", fake_start_item)

    rc = main(
        [
            "worktree",
            "pin",
            "repo",
            "prod",
            "--check-newer",
            "--apply",
            "--proof-command",
            "prove --tag {tag}",
            "--incident",
            "v1.0.0",
            "--work-item",
            "--config",
            str(cfg),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    # Only the two "prod" pins with a ref are checked; unpinned/other skipped.
    first = [c["path"] for c in calls if c["fetch"]]
    assert sorted(first) == ["wt1", "wt2"]
    assert calls[0]["proof"] == ["prove", "--tag", "{tag}"]
    # Moved checkout is re-checked from local tags only.
    assert {"path": "wt1", "fetch": False, "proof": None} in calls
    assert started == [(f"Pinned ref drift: prod at {c1.ref}", "repo")]
    assert f"{c1.path}  pinned at v1.0.0 (aaaaaaaaaaaa)" in out
    assert "  pin evidence: release notes" in out
    assert f"{c2.path}" in out and "  skipped: dirty worktree" in out
    assert "  apply: moved v1.1.0" in out
    assert "  work item W-7" in out
    assert "1 pin(s) with new drift" in out


def test_check_newer_text_full_result_lines(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _pin(data, tmp_path / "wt1")

    def fake_check(checkout, *, fetch, proof_argv=None, incident=None):
        return _result(
            checkout,
            fetch_error="offline",
            candidates=[{"tag": "v1.1.0", "sha": None}],
            proofs=[
                {
                    "tag": "v1.1.0",
                    "relation": "newer",
                    "proven": True,
                    "reason": "",
                    "evidence": "log",
                },
                {
                    "tag": "v0.9.0",
                    "relation": "older",
                    "proven": False,
                    "reason": "no match",
                    "evidence": "-",
                },
            ],
            proof_errors=["exit 3"],
            rollback={"tag": "v0.9.0"},
            recovery=["v1.0.1", "v1.0.2"],
        )

    monkeypatch.setattr(drift, "check_checkout", fake_check)
    monkeypatch.setattr(drift, "record_drift", lambda d, results: [])
    rc = main(
        [
            "worktree",
            "pin",
            "--check-newer",
            "--incident",
            "v1.0.0",
            "--config",
            str(cfg),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "git fetch failed (local tags only): offline" in out
    assert "candidate v1.1.0 (): not proven" in out
    assert "proof v1.1.0 [newer] PROVEN: log" in out
    assert "proof v0.9.0 [older] not proven (no match): -" in out
    assert "proof command failed: exit 3" in out
    assert "ROLLBACK: proven v0.9.0 is older than the pin v1.0.0" in out
    assert "recovery candidates after v1.0.0: v1.0.1, v1.0.2" in out
    assert "new drift" not in out


def test_check_newer_no_candidates_and_json(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _pin(data, tmp_path / "wt1")
    monkeypatch.setattr(
        drift, "check_checkout", lambda c, **k: _result(c, series="v1.x")
    )
    monkeypatch.setattr(drift, "record_drift", lambda d, results: [])
    assert main(["worktree", "pin", "--check-newer", "--config", str(cfg)]) == 0
    assert "no newer tag in series v1.x" in capsys.readouterr().out

    rc = main(["worktree", "pin", "--check-newer", "--json", "--config", str(cfg)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["series"] == "v1.x"


def test_check_newer_apply_not_moved_keeps_result(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    cfg, data = _config(tmp_path)
    _pin(data, tmp_path / "wt1")
    checks: list[bool] = []

    def fake_check(c, *, fetch, proof_argv=None, incident=None):
        checks.append(fetch)
        return _result(c)

    monkeypatch.setattr(drift, "check_checkout", fake_check)
    monkeypatch.setattr(
        drift,
        "apply_proven",
        lambda s, c, r: {"action": "kept", "reason": "nothing proven"},
    )
    monkeypatch.setattr(drift, "record_drift", lambda d, results: [])
    rc = main(["worktree", "pin", "--check-newer", "--apply", "--config", str(cfg)])
    assert rc == 0
    assert checks == [True]  # no re-check without a move
    assert "apply: kept  nothing proven" in capsys.readouterr().out


# ---- worktree pin --from -------------------------------------------------------------


def test_pin_from_rejects_repo_or_ref(tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    f = tmp_path / "pins.txt"
    f.write_text("", encoding="utf-8")
    rc = main(["worktree", "pin", "r", "--from", str(f), "--config", str(cfg)])
    assert rc == 1
    assert "--from takes no REPO or --ref" in capsys.readouterr().err


def test_pin_from_file_reports_each_line(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, data = _config(tmp_path)
    f = tmp_path / "pins.txt"
    f.write_text("svc v1 notes\n", encoding="utf-8")
    db = Database(data / "workgraph.sqlite3")
    Migrator(db).migrate()
    db.close()

    @dataclass
    class R:
        path: Path

    import workgraph.discovery as disc

    monkeypatch.setattr(
        disc.RepoStore, "list_repos", lambda self, status=None: [R(Path("/x/svc"))]
    )
    seen: dict = {}

    def fake_pin(store, text, *, name, role, fetch, base_dir, resolve_repo):
        seen.update(text=text, name=name, svc=resolve_repo("svc"))
        return [
            PinLineResult(1, "svc", "v1", True, "pinned"),
            PinLineResult(2, "web", "", False, "unknown repo"),
        ]

    monkeypatch.setattr(checkouts, "pin_from_lines", fake_pin)
    rc = main(["worktree", "pin", "--from", str(f), "--config", str(cfg)])
    assert rc == 1
    out = capsys.readouterr().out
    assert seen == {"text": "svc v1 notes\n", "name": "deployed", "svc": Path("/x/svc")}
    assert "ok   line 1: svc v1: pinned" in out
    assert "FAIL line 2: web -: unknown repo" in out
    assert "1 pinned, 1 failed" in out


def test_pin_from_stdin_with_no_lines(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("# nothing\n"))

    def broken(_cfg):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(wg, "_open_group_store", broken)
    seen: dict = {}

    def fake_pin(store, text, **kw):
        seen["known"] = kw["resolve_repo"]("anything")
        seen["text"] = text
        return []

    monkeypatch.setattr(checkouts, "pin_from_lines", fake_pin)
    rc = main(["worktree", "pin", "--from", "-", "--config", str(cfg)])
    assert rc == 1
    assert seen == {"known": None, "text": "# nothing\n"}
    assert "no 'repo ref evidence' lines found" in capsys.readouterr().out


def test_pin_from_all_ok_returns_zero(monkeypatch, tmp_path: Path, capsys) -> None:
    cfg, _ = _config(tmp_path)
    f = tmp_path / "pins.txt"
    f.write_text("svc v1\n", encoding="utf-8")
    monkeypatch.setattr(
        checkouts,
        "pin_from_lines",
        lambda store, text, **kw: [PinLineResult(1, "svc", "v1", True, "pinned")],
    )
    rc = main(
        ["worktree", "pin", "--from", str(f), "--role", "release", "--config", str(cfg)]
    )
    assert rc == 0
    assert "1 pinned, 0 failed" in capsys.readouterr().out


# ---- preflight -----------------------------------------------------------------------


def test_preflight_value_error_returns_2(monkeypatch, tmp_path: Path, capsys) -> None:
    def bad(repo, *, staged):
        raise ValueError("not a git repo")

    monkeypatch.setattr(preflight, "run_preflight", bad)
    assert main(["preflight", "--repo", str(tmp_path)]) == 2
    assert "preflight: not a git repo" in capsys.readouterr().err


def test_preflight_history_value_error(monkeypatch, tmp_path: Path, capsys) -> None:
    def bad(repo, *, since):
        raise ValueError("no remote")

    monkeypatch.setattr(preflight, "scan_history", bad)
    assert main(["preflight", "--history", "--repo", str(tmp_path)]) == 2
    assert "preflight: no remote" in capsys.readouterr().err


def _hist(rule: str, branches: tuple[str, ...]) -> preflight.HistoryFinding:
    return preflight.HistoryFinding(
        commit="0123456789abcdef", path="cfg.env", rule=rule, branches=branches
    )


def test_preflight_history_json(monkeypatch, tmp_path: Path, capsys) -> None:
    strong = next(iter(preflight.STRONG_RULES))
    findings = [_hist(strong, ("origin/main",))]
    monkeypatch.setattr(preflight, "scan_history", lambda repo, since: findings)
    monkeypatch.setattr(
        preflight, "rotation_todos", lambda repo, f: [("T-1", "created")]
    )
    assert main(["preflight", "--history", "--json", "--repo", str(tmp_path)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"][0]["strong"] is True
    assert payload["findings"][0]["branches"] == ["origin/main"]
    assert payload["todos"] == [{"id": "T-1", "state": "created"}]


def test_preflight_history_json_clean(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(preflight, "scan_history", lambda repo, since: [])
    assert main(["preflight", "--history", "--json", "--repo", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"findings": [], "todos": []}


def test_preflight_history_text(monkeypatch, tmp_path: Path, capsys) -> None:
    findings = [
        _hist("generic-assignment", ("b1", "b2", "b3", "b4", "b5")),
        _hist(next(iter(preflight.STRONG_RULES)), ()),
    ]
    monkeypatch.setattr(preflight, "scan_history", lambda repo, since: findings)
    monkeypatch.setattr(preflight, "rotation_todos", lambda repo, f: [("T-2", "open")])
    assert main(["preflight", "--history", "--repo", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "check   012345678 cfg.env" in out
    assert "on: b1, b2, b3 (+2 more)" in out
    assert "secret  012345678" in out and "on: ?" in out
    assert "todo T-2: rotate (open)" in out
    assert "preflight --history: 2 finding(s)" in out


def test_preflight_history_no_todo_and_clean(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    called: list[bool] = []
    monkeypatch.setattr(preflight, "scan_history", lambda repo, since: [])
    monkeypatch.setattr(
        preflight, "rotation_todos", lambda *a: called.append(True) or []
    )
    assert main(["preflight", "--history", "--no-todo", "--repo", str(tmp_path)]) == 0
    assert "nothing found in pushed history" in capsys.readouterr().out
    assert called == []


# ---- graphify-ignore -----------------------------------------------------------------


def test_graphify_ignore_nothing_to_suggest(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    monkeypatch.setattr(ih, "suggest_ignores", lambda repo: [])
    assert main(["graphify-ignore", "suggest", str(tmp_path)]) == 0
    assert "nothing to suggest" in capsys.readouterr().out


def test_graphify_ignore_write_appends(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr(ih, "suggest_ignores", lambda repo: [("*.csv", 4)])
    written: list[list[str]] = []

    def fake_write(repo, patterns):
        written.append(patterns)
        return repo / ".graphifyignore"

    monkeypatch.setattr(ih, "write_ignores", fake_write)
    assert main(["graphify-ignore", "suggest", str(tmp_path), "--write"]) == 0
    out = capsys.readouterr().out
    assert "*.csv" in out and "# 4 tracked file(s)" in out
    assert written == [["*.csv"]]
    assert f"appended 1 line(s) to {tmp_path.resolve() / '.graphifyignore'}" in out


@pytest.mark.parametrize("write", [False])
def test_graphify_ignore_dry_run_hint(
    monkeypatch, tmp_path: Path, capsys, write
) -> None:
    monkeypatch.setattr(ih, "suggest_ignores", lambda repo: [("*.bin", 1)])
    assert main(["graphify-ignore", "suggest", str(tmp_path)]) == 0
    assert "add --write to append" in capsys.readouterr().out
