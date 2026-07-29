# SPDX-License-Identifier: Apache-2.0
"""``workgraph mcp-init``: generated mcp.json entry (Investigation 025, (e)).

Resolution logic itself (``resolve_workgraph_executable``) is exercised in
``test_daemon.py`` — these tests cover entry shape, JSON merge behavior, and
the CLI wiring, mocking only the resolution seam so the generated argv is
deterministic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from workgraph.__main__ import main
from workgraph.mcp_init import (
    MergeResult,
    _looks_like_jsonc,
    generate_workgraph_entry,
    merge_workgraph_entry_into_mcp_json,
)


@pytest.fixture(autouse=True)
def _fixed_executable(monkeypatch: Any) -> None:
    """Deterministic leading argv for every test in this module."""
    monkeypatch.setattr(
        "workgraph.mcp_init.resolve_workgraph_executable",
        lambda: ["/abs/bin/workgraph"],
    )


def test_generate_entry_with_config_sets_args_and_env(tmp_path: Path) -> None:
    cfg = tmp_path / "sub" / ".workgraph.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("", encoding="utf-8")

    entry = generate_workgraph_entry(config=cfg, group=None)

    resolved = str(cfg.resolve())
    assert entry == {
        "command": "/abs/bin/workgraph",
        "args": ["mcp", "--config", resolved],
        "env": {"WORKGRAPH_CONFIG": resolved},
    }


def test_generate_entry_without_config_is_bare_mcp_no_config_key(
    tmp_path: Path,
) -> None:
    entry = generate_workgraph_entry(config=None, group=None)
    assert entry == {"command": "/abs/bin/workgraph", "args": ["mcp"]}
    assert "env" not in entry


def test_generate_entry_group_sets_workgraph_group_without_config(
    tmp_path: Path,
) -> None:
    entry = generate_workgraph_entry(config=None, group="campaign")
    assert entry["args"] == ["mcp"]
    assert entry["env"] == {"WORKGRAPH_GROUP": "campaign"}


def test_generate_entry_config_and_group_both_present(tmp_path: Path) -> None:
    cfg = tmp_path / ".workgraph.toml"
    cfg.write_text("", encoding="utf-8")
    entry = generate_workgraph_entry(config=cfg, group="campaign")
    resolved = str(cfg.resolve())
    assert entry["args"] == ["mcp", "--config", resolved]
    assert entry["env"] == {
        "WORKGRAPH_CONFIG": resolved,
        "WORKGRAPH_GROUP": "campaign",
    }


def test_generate_entry_prefers_real_uv_tool_install_shim_over_venv_python(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Real (unmocked) resolution: mcp-init's ``command`` field must prefer
    a ``uv tool install``-shaped shim (``~/.local/bin/workgraph``, no
    ``.venv`` in its path) over the ``sys.executable -m workgraph``
    fallback — the connective proof that README's documented
    ``uv tool install git+...`` path produces an entry mcp-init would
    actually pick up. Resolution logic itself already has dedicated
    coverage in ``test_daemon.py``; this test restores the real
    ``resolve_workgraph_executable`` (overriding the module's autouse mock)
    to prove `generate_workgraph_entry` calls through to it rather than
    duplicating the rule."""
    from workgraph.daemon import resolve_workgraph_executable

    monkeypatch.setattr(
        "workgraph.mcp_init.resolve_workgraph_executable",
        resolve_workgraph_executable,
    )
    shim = tmp_path / "home" / ".local" / "bin" / "workgraph"
    shim.parent.mkdir(parents=True)
    shim.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr("workgraph.daemon.shutil.which", lambda _name: str(shim))

    entry = generate_workgraph_entry(config=None, group=None)

    assert entry["command"] == str(shim.resolve())


def test_looks_like_jsonc_detects_line_comment() -> None:
    assert _looks_like_jsonc('{\n  // a comment\n  "a": 1\n}')


def test_looks_like_jsonc_detects_block_comment() -> None:
    assert _looks_like_jsonc('{\n  /* comment */\n  "a": 1\n}')


def test_looks_like_jsonc_false_positive_guard_for_url_in_string() -> None:
    """A URL containing "//" inside a JSON string must not trip detection."""
    text = json.dumps({"url": "https://example.com/path"})
    assert not _looks_like_jsonc(text)


def test_looks_like_jsonc_plain_json_is_not_jsonc() -> None:
    assert not _looks_like_jsonc(json.dumps({"mcpServers": {"codegraph": {}}}))


def test_merge_creates_minimal_file_when_missing(tmp_path: Path) -> None:
    target = tmp_path / "mcp.json"
    entry = {"command": "/abs/bin/workgraph", "args": ["mcp"]}

    result = merge_workgraph_entry_into_mcp_json(target, entry)

    assert result == MergeResult(written=True)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data == {"mcpServers": {"workgraph": entry}}


def test_merge_preserves_sibling_entry_untouched(tmp_path: Path) -> None:
    """Real shape: an existing ``codegraph`` entry must survive the merge.

    "Untouched" is verified as JSON-value equality of the sibling entry
    before vs. after, not byte-identical file text — the merge round-trips
    through ``json.load``/``json.dump`` (reformatting whitespace/indent),
    so whole-file byte equality was never on the table; what matters is that
    the sibling's *value* is neither dropped nor mutated.
    """
    codegraph_entry = {
        "type": "stdio",
        "command": "codegraph",
        "args": ["serve", "--mcp"],
    }
    target = tmp_path / "mcp.json"
    target.write_text(
        json.dumps({"mcpServers": {"codegraph": codegraph_entry}}, indent=2),
        encoding="utf-8",
    )
    new_entry = {"command": "/abs/bin/workgraph", "args": ["mcp"]}

    result = merge_workgraph_entry_into_mcp_json(target, new_entry)

    assert result.written is True
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["mcpServers"]["codegraph"] == codegraph_entry
    assert data["mcpServers"]["workgraph"] == new_entry


def test_merge_refuses_jsonc_target_and_does_not_modify_it(tmp_path: Path) -> None:
    target = tmp_path / "mcp.json"
    original_text = (
        "{\n"
        "  // hand-edited, has a comment\n"
        '  "mcpServers": {\n'
        '    "codegraph": {"command": "codegraph"}\n'
        "  }\n"
        "}\n"
    )
    target.write_text(original_text, encoding="utf-8")
    entry = {"command": "/abs/bin/workgraph", "args": ["mcp"]}

    result = merge_workgraph_entry_into_mcp_json(target, entry)

    assert result.written is False
    assert result.reason is not None
    assert "JSON-with-Comments" in result.reason
    assert target.read_text(encoding="utf-8") == original_text


def test_merge_refuses_invalid_json(tmp_path: Path) -> None:
    target = tmp_path / "mcp.json"
    target.write_text("{not valid json", encoding="utf-8")
    result = merge_workgraph_entry_into_mcp_json(
        target, {"command": "/abs/bin/workgraph", "args": ["mcp"]}
    )
    assert result.written is False
    assert "invalid JSON" in (result.reason or "")


def test_cli_prints_snippet_to_stdout_by_default(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["mcp-init"])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload == {"workgraph": {"command": "/abs/bin/workgraph", "args": ["mcp"]}}


def test_cli_write_merges_into_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "mcp.json"
    target.write_text(
        json.dumps({"mcpServers": {"codegraph": {"command": "codegraph"}}}, indent=2),
        encoding="utf-8",
    )

    rc = main(["mcp-init", "--group", "campaign", "--write", str(target)])

    assert rc == 0
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["mcpServers"]["codegraph"] == {"command": "codegraph"}
    assert data["mcpServers"]["workgraph"]["env"] == {"WORKGRAPH_GROUP": "campaign"}


def test_cli_write_refuses_jsonc_and_prints_snippet_instead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "mcp.json"
    original_text = '{\n  // comment\n  "mcpServers": {}\n}\n'
    target.write_text(original_text, encoding="utf-8")

    rc = main(["mcp-init", "--write", str(target)])
    captured = capsys.readouterr()

    assert rc == 1
    assert "not written" in captured.err
    assert json.loads(captured.out) == {
        "workgraph": {"command": "/abs/bin/workgraph", "args": ["mcp"]}
    }
    assert target.read_text(encoding="utf-8") == original_text
