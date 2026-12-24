# SPDX-License-Identifier: Apache-2.0
"""``agents learn``: sources, scan, classify, decide, check, report (ADR-0063)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.learn import classify, ledger, report, scan
from workgraph.agents.learn import cli as learn_cli
from workgraph.agents.learn import config as cfg


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _commit(repo: Path, files: dict[str, str | bytes], subject: str) -> str:
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    (tmp_path / "home" / ".agents").mkdir(parents=True)
    return HubPaths(tmp_path / "home")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "tooling"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev")
    _commit(root, {"README.md": "team repo\n"}, "team: initial")
    _git(root, "checkout", "-q", "-b", "mine")
    return root


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    root = tmp_path / "plan"
    root.mkdir()
    (root / "README.md").write_text(
        "| E11 | Conditional jobs | Planned |\n", encoding="utf-8"
    )
    return root


def _setup(paths: HubPaths, repo: Path, plan: Path | None = None) -> cfg.Config:
    cfg.add_source(paths, cfg.Source("tooling", str(repo), "mine", base="main"))
    config = cfg.load(paths)
    if plan:
        config.plan_dir = str(plan)
        cfg.save(paths, config)
    return cfg.load(paths)


# ---- classify ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("skills/x/SKILL.md", "skill"),
        ("AGENTS.md", "rule"),
        ("launchd/com.x.plist", "schedule"),
        (".claude/hooks/pre.sh", "hook"),
        (".mcp.json", "mcp-config"),
        ("tools/tests/test_a.py", "test"),
        ("topology/scripts/sync.py", "script"),
        ("bin/do-thing", "script"),
        ("notes/rca.md", "doc"),
        ("topology/services.yaml", "data"),
        ("build/x.class", "other"),
    ],
)
def test_file_kind(path: str, kind: str) -> None:
    assert classify.file_kind(path) == kind


def test_classify_themes_and_suggestion() -> None:
    themes = classify.load_themes()
    found = classify.classify(
        "Run daily sync on local Ollama model, connect VPN first",
        ["scripts/daily-sync.py", "scripts/tests/test_daily.py"],
        themes,
    )
    assert {"schedule", "local-model", "precondition"} <= set(found.themes)
    assert found.kinds == {"script": 1, "test": 1}
    assert found.suggestion.startswith("compare with ")
    docs = classify.classify("Added notes", ["notes/a.md", "data/x.csv"], themes)
    assert "site-specific" in docs.suggestion
    assert classify.classify("x", [], themes).suggestion == "empty commit: skip"
    unknown = classify.classify("misc", ["tools/zzz.sh"], themes)
    assert "candidate new feature" in unknown.suggestion


def test_user_theme_replaces_builtin_and_bad_pattern_fails() -> None:
    themes = classify.load_themes(
        [{"id": "schedule", "title": "mine", "paths": ["^x$"]}]
    )
    sched = next(t for t in themes if t.id == "schedule")
    assert sched.title == "mine" and not sched.subject
    with pytest.raises(ValueError, match="bad theme pattern"):
        classify.load_themes([{"id": "z", "paths": ["("]}])


# ---- config ----------------------------------------------------------------
def test_source_add_validates(paths: HubPaths, tmp_path: Path, repo: Path) -> None:
    with pytest.raises(ValueError, match="not a git repository"):
        cfg.add_source(paths, cfg.Source("x", str(tmp_path), "mine"))
    with pytest.raises(ValueError, match="bad source name"):
        cfg.add_source(paths, cfg.Source("bad name", str(repo), "mine"))
    cfg.add_source(paths, cfg.Source("t", str(repo), "mine", base="main"))
    cfg.add_source(paths, cfg.Source("t", str(repo), "other"))  # replaces
    assert [s.branch for s in cfg.load(paths).sources] == ["other"]
    assert cfg.remove_source(paths, "t") and not cfg.remove_source(paths, "t")


# ---- scan + decide + check -----------------------------------------------------------
def test_scan_only_own_commits_skips_merges_and_is_idempotent(
    paths: HubPaths, repo: Path
) -> None:
    a = _commit(repo, {"scripts/sync.py": "print(1)\n"}, "Add one-command sync")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, {"team.md": "x\n"}, "team: more")
    _git(repo, "checkout", "-q", "mine")
    _git(repo, "merge", "-q", "--no-edit", "main")
    config = _setup(paths, repo)
    first = scan.scan(paths, config)
    assert [r["sha"] for r in first.added["tooling"]] == [a]
    row = first.added["tooling"][0]
    assert row["status"] == "new" and row["patch_id"] and "one-command" in row["themes"]
    assert scan.scan(paths, config).count == 0


def test_scan_handles_binary_and_excludes(paths: HubPaths, repo: Path) -> None:
    _commit(repo, {"gen/blob.bin": b"\x00\xfc\xff" * 100, "tool.sh": "echo\n"}, "bin")
    cfg.add_source(
        paths, cfg.Source("tooling", str(repo), "mine", base="main", exclude=["gen/*"])
    )
    row = scan.scan(paths, cfg.load(paths)).added["tooling"][0]
    assert row["files"] == ["tool.sh"] and row["files_excluded"] == 1
    assert row["files_total"] == 2


def test_scan_reports_bad_ref(paths: HubPaths, repo: Path) -> None:
    cfg.add_source(paths, cfg.Source("tooling", str(repo), "nope"))
    result = scan.scan(paths, cfg.load(paths))
    assert "tooling" in result.errors


def test_same_patch_is_linked(paths: HubPaths, repo: Path) -> None:
    a = _commit(repo, {"x.sh": "echo a\n"}, "first")
    _git(repo, "revert", "--no-edit", "HEAD")
    b = _git(repo, "cherry-pick", a) and _git(repo, "rev-parse", "HEAD")
    config = _setup(paths, repo)
    rows = {r["sha"]: r for r in scan.scan(paths, config).added["tooling"]}
    assert rows[b]["same_patch_as"] == a


def test_decide_rules(paths: HubPaths, repo: Path, plan: Path) -> None:
    a = _commit(repo, {"x.sh": "echo\n"}, "one")
    b = _commit(repo, {"y.sh": "echo\n"}, "two")
    config = _setup(paths, repo, plan)
    scan.scan(paths, config)
    with pytest.raises(ValueError, match="needs --item"):
        ledger.decide(paths, [a[:9]], "planned")
    with pytest.raises(ValueError, match="needs --note"):
        ledger.decide(paths, [a[:9]], "site-specific")
    with pytest.raises(ValueError, match="needs --of"):
        ledger.decide(paths, [a[:9]], "duplicate")
    with pytest.raises(ValueError, match="at least 7"):
        ledger.decide(paths, ["abc"], "skipped", note="x")
    with pytest.raises(ValueError, match="not in the ledger"):
        ledger.decide(paths, ["0000000"], "skipped", note="x")
    with pytest.raises(ValueError, match="status must be"):
        ledger.decide(paths, [a[:9]], "new")
    done = ledger.decide(paths, [a[:9]], "planned", item="E11", by="test")
    assert done[0]["decided_by"] == "test" and done[0]["decided_at"]
    ledger.decide(paths, [b], "duplicate", of=a[:8])
    assert ledger.find(ledger.load(paths), b)[0]["duplicate_of"] == a


def test_check_is_complete(paths: HubPaths, repo: Path, plan: Path) -> None:
    a = _commit(repo, {"x.sh": "echo\n"}, "one")
    config = _setup(paths, repo, plan)
    res = scan.check(paths, config)
    assert not res.ok and "not scanned" in res.problems[0] and res.total == 1
    scan.scan(paths, config)
    assert "not decided" in scan.check(paths, config).problems[0]
    ledger.decide(paths, [a], "planned", item="E99")
    res = scan.check(paths, config)
    assert any("E99, which is not in" in p for p in res.problems)
    ledger.decide(paths, [a], "planned", item="E11")
    res = scan.check(paths, config)
    assert res.ok and res.coverage == "1/1 decided (100%)"
    # E1 must not match inside E11
    ledger.decide(paths, [a], "planned", item="E1")
    assert not scan.check(paths, config).ok


def test_check_flags_rebased_commit_and_forget(
    paths: HubPaths, repo: Path, plan: Path
) -> None:
    a = _commit(repo, {"x.sh": "echo\n"}, "one")
    config = _setup(paths, repo, plan)
    scan.scan(paths, config)
    ledger.decide(paths, [a], "skipped", note="noise")
    with pytest.raises(ValueError, match="still in"):
        scan.forget(paths, config, "tooling", a)
    _git(repo, "commit", "-q", "--amend", "-m", "one (reworded)")
    res = scan.check(paths, config)
    assert any("no longer" in p for p in res.problems)
    assert any("not scanned" in p for p in res.problems)
    scan.forget(paths, config, "tooling", a)
    scan.scan(paths, config)
    new = ledger.rows(ledger.load(paths), status="new")[0]
    assert "same_patch_as" not in new  # a was forgotten, so nothing to link
    ledger.decide(paths, [new["sha"]], "skipped", note="noise")
    assert scan.check(paths, config).ok


def test_check_without_plan_dir_and_without_sources(
    paths: HubPaths, repo: Path
) -> None:
    assert "no sources" in scan.check(paths, cfg.Config()).problems[0]
    a = _commit(repo, {"x.sh": "echo\n"}, "one")
    config = _setup(paths, repo)
    scan.scan(paths, config)
    ledger.decide(paths, [a], "adopted", item="ADR-0056")
    assert "plan_dir is not set" in scan.check(paths, config).problems[0]


def test_report_and_waiting_count(paths: HubPaths, repo: Path, plan: Path) -> None:
    a = _commit(repo, {"skills/x/SKILL.md": "---\n---\n"}, "Add skill")
    _commit(repo, {"y.sh": "echo\n"}, "two")
    config = _setup(paths, repo, plan)
    assert report.waiting_count(paths, config) == 2  # not scanned counts too
    scan.scan(paths, config)
    ledger.decide(paths, [a], "planned", item="E11")
    assert report.waiting_count(paths, config) == 1
    rows = report.waiting_rows(paths, config)  # the inbox's rows (ADR-0109)
    assert len(rows) == report.waiting_count(paths, config)
    assert rows[0]["subject"] == "two" and rows[0]["sha"] != a
    path = report.write(paths, scan.check(paths, config))
    text = path.read_text(encoding="utf-8")
    assert "Coverage: 1/2 decided (50%)" in text and "### Not decided (1)" in text
    assert "two" in text and "Add skill" not in text.split("### Not decided")[1]


# ---- CLI + hooks into brief and session -------------------------------------
def _run(paths: HubPaths, *argv: str) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    learn_cli.add_learn_parser(sub)
    return learn_cli.cmd_learn(parser.parse_args(["learn", *argv]), paths)


def test_cli_round_trip(
    paths: HubPaths, repo: Path, plan: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a = _commit(repo, {"x.sh": "echo\n"}, "one")
    assert (
        _run(paths, "source", "add", str(repo), "--branch", "mine", "--base", "main")
        == 0
    )
    assert _run(paths, "source", "plan", str(plan)) == 0
    capsys.readouterr()
    assert _run(paths, "check") == 1
    capsys.readouterr()
    assert _run(paths, "scan", "--json") == 0
    assert json.loads(capsys.readouterr().out)["added"]["tooling"] == [a]
    assert _run(paths, "decide", a[:9], "--as", "planned") == 2  # missing item
    assert _run(paths, "decide", a[:9], "--as", "planned", "--item", "E11") == 0
    capsys.readouterr()
    assert _run(paths, "check", "--json") == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert _run(paths, "list", "--status", "planned") == 0
    assert "[E11]" in capsys.readouterr().out
    assert _run(paths, "status", "--json") == 0
    assert json.loads(capsys.readouterr().out)["waiting"] == 0


def test_session_block_and_brief_mention_waiting_commits(
    paths: HubPaths, repo: Path
) -> None:
    from workgraph.agents.brief import facts
    from workgraph.agents.review import session_block

    _commit(repo, {"x.sh": "echo\n"}, "one")
    _setup(paths, repo)
    assert "1 tooling commit(s) wait for a product decision" in session_block(paths)
    items = [i for i in facts.hub_items(paths) if i.type == "learn"]
    assert len(items) == 1 and "one" in items[0].text
