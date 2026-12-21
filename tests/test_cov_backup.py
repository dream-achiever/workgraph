# SPDX-License-Identifier: Apache-2.0
"""Hub backup: config, filter, Markdown blocks, scans, check and export edges.

Git, run, restore, schedule and CLI paths are in test_cov_backup_cli.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from workgraph.agents import HubPaths
from workgraph.agents import backup as bk
from workgraph.agents import backup_export as bk_export
from workgraph.agents import backup_filter as bk_filter

EMPTY_FILTER: dict[str, list[str]] = {
    "content_patterns": [],
    "doc_terms": [],
    "name_terms": [],
    "allow_names": [],
}


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _filter(paths: HubPaths, **data: object) -> bk.Filter:
    _write(bk.filter_path(paths), json.dumps({**EMPTY_FILTER, **data}))
    return bk.load_filter(paths)


# ---- config and state -----------------------------------------------------------
def test_config_defaults_and_round_trip(paths: HubPaths) -> None:
    assert bk.load_config(paths) is None
    _write(bk.config_path(paths), json.dumps({"remote": "r"}))
    config = bk.load_config(paths)
    assert config == bk.BackupConfig("r", paths.home / ".agents-backup")
    full = bk.BackupConfig("r2", paths.home / "co", (".mcp/lib",), ("x/*",))
    bk.save_config(paths, full)
    saved = json.loads(bk.config_path(paths).read_text())
    assert saved["include"] == [".mcp/lib"] and saved["exclude"] == ["x/*"]
    assert bk.load_config(paths) == full


def test_config_must_be_an_object(paths: HubPaths) -> None:
    _write(bk.config_path(paths), "[1]")
    with pytest.raises(ValueError, match="expected a JSON object"):
        bk.load_config(paths)


def test_state_ignores_non_objects(paths: HubPaths) -> None:
    _write(bk.state_path(paths), "[1, 2]")
    assert bk.load_state(paths) == {}
    bk._save_state(paths, last_run="x")
    assert bk.load_state(paths) == {"last_run": "x"}


# ---- filter ---------------------------------------------------------------------
def test_term_entries_skip_empty_terms() -> None:
    assert bk._term_entries(["", {"term": ""}, {"term": "a", "substring": 1}]) == [
        ("a", True)
    ]
    assert bk._term_entries(None) == []


def test_first_hit_without_hits_and_with_more() -> None:
    rules = bk.Filter.from_data({**EMPTY_FILTER, "doc_terms": ["acme"]})
    assert rules.first_hit("nothing here") == ""
    assert rules.first_hit("acme\nacme again") == "doc term 'acme', line 1, +1 more"
    assert rules.explain("acme", soft=False) == []


def test_allow_names_override_name_terms() -> None:
    rules = bk.Filter.from_data(
        {**EMPTY_FILTER, "name_terms": ["acme"], "allow_names": ["acme.md"]}
    )
    assert rules.name_term("x/acme.md") is None
    assert rules.name_blocked("x/acme-2.md")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{nope", "is not valid JSON"),
        ("[1]", "expected a JSON object"),
        (json.dumps({"content_patterns": ["(unclosed"]}), "bad content pattern"),
    ],
)
def test_load_filter_refuses_broken_files(
    paths: HubPaths, text: str, message: str
) -> None:
    _write(bk.filter_path(paths), text)
    with pytest.raises(bk.FilterMissingError, match=message):
        bk.load_filter(paths)


# ---- Markdown blocks ------------------------------------------------------------
def test_md_blocks_code_rows_and_item_continuations() -> None:
    text = "```sh\necho a\n```\n| a | b |\n- item\n  continued\n- next\npara\nmore para"
    kinds = [(k, len(lines)) for k, lines in bk.md_blocks(text)]
    assert kinds == [("code", 3), ("row", 1), ("item", 2), ("item", 1), ("para", 2)]
    # An unclosed fence runs to the end.
    assert bk.md_blocks("```\nx\ny") == [("code", ["```", "x", "y"])]


def test_filter_markdown_front_matter_and_headings_only() -> None:
    rules = bk.Filter.from_data({**EMPTY_FILTER, "doc_terms": ["acme"]})
    assert bk.filter_markdown("---\nname: acme\n---\nbody\n", rules) == ("", 1)
    kept, dropped = bk.filter_markdown("---\nname: ok\n---\nbody\n", rules)
    assert kept.startswith("---") and dropped == 0
    # Only headings remain once the acme paragraph is gone: nothing is left.
    assert bk.filter_markdown("# Title\n\nacme only\n", rules) == ("", 1)


def test_filter_markdown_drops_code_block_with_term() -> None:
    rules = bk.Filter.from_data({**EMPTY_FILTER, "doc_terms": ["acme"]})
    text = "# T\n\nkeep\n\n```\ncurl acme\n```\n\n| acme | x |\n| ok | y |\n"
    out, dropped = bk.filter_markdown(text, rules)
    assert dropped == 2
    assert "acme" not in out and "keep" in out and "| ok | y |" in out


def test_filter_json_drops_matching_keys() -> None:
    rules = bk.Filter.from_data({**EMPTY_FILTER, "doc_terms": ["acme"]})
    data = {"acme-host": 1, "list": ["acme", "ok"], "nested": {"k": "acme"}}
    assert bk.filter_json(data, rules) == {"list": ["ok"], "nested": {}}


# ---- secret scans ---------------------------------------------------------------
def test_scan_file_binary_and_bad_json(tmp_path: Path) -> None:
    binary = tmp_path / "x.bin"
    binary.write_bytes(b"\x00\x01")
    assert bk.scan_file(binary) == ["binary or unreadable"]
    bad = _write(tmp_path / "x.json", "{not json")
    assert bk.scan_file(bad) == []
    toml = _write(tmp_path / "x.toml", 'password = "hunter2hunter2"\n')
    assert any(h.startswith("secret at") for h in bk.scan_file(toml))


def test_scan_text_matches_scan_file(tmp_path: Path) -> None:
    assert any(
        "secret at" in h
        for h in bk.scan_text('{"token": "ghp_' + "a" * 36 + '"}', ".json")
    )
    assert bk.scan_text("{broken", ".json") == []
    assert bk.scan_text('x = "y"', ".toml") == []


def test_url_credentials_reference_is_not_a_hit() -> None:
    assert bk.text_secret_hits("mongodb://user:${PASSWORD}@host") == []
    assert bk.text_secret_hits("mongodb://admin:hunter2pass@host") == [
        "url-credentials"
    ]


def test_read_text_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert bk._read_text(tmp_path / "missing") is None
    latin = tmp_path / "latin.txt"
    latin.write_bytes("caf\xe9".encode("latin-1"))
    assert bk._read_text(latin) is None
    big = _write(tmp_path / "big.txt", "x")
    monkeypatch.setattr(bk_filter, "MAX_FILE", 0)  # the code lives there (ADR-0105)
    assert bk._read_text(big) is None


# ---- check ----------------------------------------------------------------------
def test_check_file_verdicts(paths: HubPaths, tmp_path: Path) -> None:
    rules = _filter(paths, doc_terms=["acme"], content_patterns=[r"corp-\d+"])
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00")
    assert bk.check_file(binary, rules).verdict == "unreadable"
    bad = _write(tmp_path / "bad.json", "{oops")
    assert bk.check_file(bad, rules).hits == ["invalid JSON"]
    hard_json = _write(tmp_path / "h.json", json.dumps({"k": "corp-1"}))
    # The value is filtered out, so the file is kept with a block dropped.
    assert bk.check_file(hard_json, rules).verdict == "blocks dropped"
    hard_text = _write(tmp_path / "h.sh", "echo corp-42\n")
    result = bk.check_file(hard_text, rules)
    assert result.verdict == "left out" and result.hits == [
        "line 1: content_patterns[0]"
    ]
    only = _write(tmp_path / "only.md", "acme\n")
    assert bk.check_file(only, rules).verdict == "left out"
    leaky = _write(
        tmp_path / "leak.md", "# A\n\nacme\n\n## B\n\napi_token = 'abcd1234efgh5678'\n"
    )
    assert bk.check_file(leaky, rules).verdict == "blocked"
    secret = _write(tmp_path / "s.sh", "export API_TOKEN=abcd1234efgh5678\n")
    assert bk.check_file(secret, rules).verdict == "blocked"
    plain = _write(tmp_path / "ok.json", json.dumps({"a": 1}))
    assert bk.check_file(plain, rules).to_json() == {
        "path": str(plain),
        "verdict": "kept",
        "hits": [],
    }


def test_check_file_json_hard_hit_after_filter(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _filter(paths, content_patterns=[r"corp-\d+"])
    monkeypatch.setattr(bk, "filter_json", lambda data, _r: data)
    leaky = _write(tmp_path / "x.json", json.dumps({"k": "corp-1"}))
    assert bk.check_file(leaky, rules).verdict == "left out"


def test_check_paths_missing_file_and_home_relative(paths: HubPaths) -> None:
    _filter(paths, name_terms=["agents"])
    one = _write(paths.home / "notes" / "a.md", "# A\n\nfine\n")
    results = bk.check_paths(paths, [paths.home / "nope.md", one])
    assert results[0].verdict == "unreadable" and results[0].hits == ["no such file"]
    assert results[1].verdict == "kept"
    inside = bk.check_paths(paths, [paths.agents_dir])
    # Names are matched against the path under home, so ".agents" hits.
    assert all(r.verdict == "left out" for r in inside)


# ---- export ---------------------------------------------------------------------
def _export(paths: HubPaths, out: Path, **filt: object) -> bk.Export:
    rules = _filter(paths, **filt)
    config = bk.load_config(paths)
    ex, _ = bk.build_export(paths, rules, out, config)
    return ex


def test_export_file_edges(paths: HubPaths, tmp_path: Path) -> None:
    a = paths.agents_dir
    (a / "hub.json").symlink_to(_write(tmp_path / "real-hub.json", "{}"))
    (a / "doctor.json").write_bytes(b"\x00binary")
    _write(a / "gate.json", "{not json")
    _write(a / "guard.json", json.dumps({"allow": ["corp-1"], "k": 1}))
    _write(a / "AGENTS.md", "acme only\n")
    _write(a / "clients.toml", "host = 'corp-9'\n")
    _write(
        a / "backup.json", json.dumps({"remote": "r", "checkout": str(tmp_path / "co")})
    )
    ex = _export(
        paths, tmp_path / "out", doc_terms=["acme"], content_patterns=[r"corp-\d+"]
    )
    reasons = dict(ex.excluded)
    assert ".agents/hub.json" in ex.linked
    assert reasons[".agents/doctor.json"] == "binary, unreadable or larger than 2 MB"
    assert reasons[".agents/gate.json"] == "invalid JSON"
    assert reasons[".agents/AGENTS.md"] == "nothing left after the filter"
    assert reasons[".agents/clients.toml"].startswith("hard filter pattern (")
    # The guard list entry is filtered out; the rest is kept.
    guard = json.loads((tmp_path / "out/home/.agents/guard.json").read_text())
    assert guard == {"allow": [], "k": 1}
    assert ".agents/backup.json" not in ex.included  # NEVER copied


def test_export_json_hard_hit_after_filter(
    paths: HubPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(paths.agents_dir / "hub.json", json.dumps({"k": "corp-1"}))
    monkeypatch.setattr(bk_export, "filter_json", lambda data, _r: data)
    ex = _export(paths, tmp_path / "out", content_patterns=[r"corp-\d+"])
    assert dict(ex.excluded)[".agents/hub.json"].startswith(
        "hard filter pattern after JSON filtering"
    )


def test_export_config_exclude_and_tree_walk(paths: HubPaths, tmp_path: Path) -> None:
    g = paths.agents_dir / "guides"
    _write(g / "keep.md", "# K\n\nok\n")
    _write(g / "skip" / "x.md", "# X\n\nok\n")
    _write(g / "node_modules" / "m.js", "x\n")
    _write(g / "__pycache__" / "c.pyc", "x")
    (g / "outside").symlink_to(_write(tmp_path / "ext" / "e.md", "# E\n").parent)
    _write(g / "acme-notes" / "n.md", "# N\n\nok\n")
    _write(paths.agents_dir / "worklog" / "acme" / "1.json", "{}")
    _write(
        bk.config_path(paths),
        json.dumps({"remote": "r", "checkout": str(tmp_path / "co"),
                    "exclude": [".agents/guides/skip"],
                    "include": ["extra/acme-dir", "extra/tool.txt"]}),
    )  # fmt: skip
    _write(paths.home / "extra" / "acme-dir" / "a.txt", "x\n")
    _write(paths.home / "extra" / "tool.txt", "plain\n")
    ex = _export(paths, tmp_path / "out", name_terms=["acme"])
    assert ".agents/guides/keep.md" in ex.included
    assert ".agents/guides/skip/x.md" not in ex.included
    assert not any("node_modules" in p or "__pycache__" in p for p in ex.included)
    assert ".agents/guides/outside" in ex.linked
    reasons = dict(ex.excluded)
    assert reasons[".agents/guides/acme-notes/n.md"].startswith("filtered name")
    assert reasons["extra/acme-dir"] == "filtered name (name term 'acme')"
    assert "extra/tool.txt" in ex.included


def test_auto_kind() -> None:
    assert bk._auto_kind("a.json") == "json"
    assert bk._auto_kind("a.md") == "doc"
    assert bk._auto_kind("a.sh") == "file"


def test_export_skills_edges(paths: HubPaths, tmp_path: Path) -> None:
    s = paths.agents_dir / "skills"
    _write(s / "loose-file.md", "not a skill folder\n")
    _write(s / "gstack" / "SKILL.md", "# gstack\n")
    _write(s / "gstack" / "VERSION", "1.2.3\n")
    _write(s / "browse" / "SKILL.md", "---\ndescription: B (gstack)\n---\n")
    _write(s / "acme-gstack" / "SKILL.md", "description: x (gstack)\n")
    _write(s / "acme-own" / "SKILL.md", "# own\n")
    _write(s / "excluded" / "SKILL.md", "# ex\n")
    _write(s / "only-doc" / "SKILL.md", "acme\n")
    _write(s / "only-doc" / "notes.txt", "fine\n")
    _write(s / "bad-lock" / "SKILL.md", "# fine\n\nok\n")
    _write(paths.agents_dir / ".skill-lock.json", "{broken")
    _write(
        bk.config_path(paths),
        json.dumps({"remote": "r", "checkout": str(tmp_path / "co"),
                    "exclude": [".agents/skills/excluded"]}),
    )  # fmt: skip
    ex = _export(paths, tmp_path / "out", name_terms=["acme"], doc_terms=["acme"])
    owners = {d["skill"]: d for d in ex.installer_owned}
    assert owners["gstack"]["version"] == "1.2.3"
    assert owners["browse"]["owner"] == "gstack"
    assert owners["browse"]["version"] == "1.2.3"  # falls back to the gstack VERSION
    assert "acme-gstack" not in owners  # withheld by name, never listed
    reasons = dict(ex.excluded)
    assert reasons[".agents/skills/acme-own"] == "filtered name"
    assert reasons[".agents/skills/only-doc"] == "SKILL.md is filtered"
    assert not (tmp_path / "out/home/.agents/skills/only-doc/notes.txt").exists()
    assert not any(p.startswith(".agents/skills/excluded") for p in ex.included)
    assert ".agents/skills/bad-lock/SKILL.md" in ex.included


def test_export_memory_edges(paths: HubPaths, tmp_path: Path) -> None:
    m = paths.agents_dir / "memory"
    _write(m / "p" / "fact.md", "Use uv.\n")
    _write(m / "p" / "acme-fact.md", "name blocked\n")
    _write(m / "p" / "secret.md", "talks about acme\n")
    _write(
        m / "p" / "MEMORY.md",
        "# Memory\n\n- [Fact](fact.md) uv\n- [Gone](secret.md) x\n- acme line\n",
    )
    _write(m / "acme" / "MEMORY.md", "# Hidden\n\n- line\n")
    _write(m / "empty" / "MEMORY.md", "# Only a heading\n\n- [Gone](nope.md)\n")
    ex = _export(paths, tmp_path / "out", name_terms=["acme"], doc_terms=["acme"])
    reasons = dict(ex.excluded)
    assert reasons[".agents/memory/p/acme-fact.md"] == "filtered name"
    assert reasons[".agents/memory/p/secret.md"] == "filtered content"
    index = (tmp_path / "out/home/.agents/memory/p/MEMORY.md").read_text()
    assert "fact.md" in index and "secret.md" not in index and "acme" not in index
    assert ".agents/memory/acme/MEMORY.md" not in ex.included
    assert ".agents/memory/empty/MEMORY.md" not in ex.included


def test_export_memory_and_skills_that_are_files(
    paths: HubPaths, tmp_path: Path
) -> None:
    _write(paths.agents_dir / "memory", "a file, not a folder\n")
    _write(paths.agents_dir / "skills", "a file, not a folder\n")
    ex = _export(paths, tmp_path / "out")
    assert ex.included == [] and ex.excluded == []


def test_node_packages_edges(paths: HubPaths) -> None:
    assert bk.node_packages(paths) == {}
    node = paths.mcp_dir / "node"
    _write(node / "package.json", json.dumps({"dependencies": {"a": "^1"}}))
    _write(node / "package-lock.json", "{broken")
    assert bk.node_packages(paths) == {"a": "^1"}
    _write(node / "package-lock.json", "[]")
    assert bk.node_packages(paths) == {"a": "^1"}


def test_workgraph_version_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata as md

    def missing(_name: str) -> str:
        raise md.PackageNotFoundError("workgraph")

    monkeypatch.setattr(md, "version", missing)
    assert bk._workgraph_version() == ""


def test_manifest_keeps_generated_when_unchanged(
    paths: HubPaths, tmp_path: Path
) -> None:
    _write(paths.agents_dir / "AGENTS.md", "# R\n\nbe kind\n")
    rules = _filter(paths)
    ex, first = bk.build_export(paths, rules, tmp_path / "a", None)
    first["generated"] = "2020-01-01T00:00:00"
    again = bk.build_manifest(ex, first)
    assert again["generated"] == "2020-01-01T00:00:00"
    other = bk.build_manifest(ex, {**first, "files": 99})
    assert other["generated"] != "2020-01-01T00:00:00"


def test_export_write_keeps_owner_bits(paths: HubPaths, tmp_path: Path) -> None:
    tool = _write(paths.mcp_dir / "bin" / "tool", "#!/bin/sh\necho hi\n")
    tool.chmod(0o750)
    _export(paths, tmp_path / "out")
    mode = os.stat(tmp_path / "out/home/.mcp/bin/tool").st_mode & 0o777
    assert mode == 0o750
