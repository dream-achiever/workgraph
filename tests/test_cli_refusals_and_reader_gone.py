# SPDX-License-Identifier: Apache-2.0
"""Answers and hang-ups are not failures in the feature log (health 2026-12-15):
`agents work` input refusals end as `refused`; a reader that quits a piped
command (`| head`) ends it `ok`; other broken pipes stay failures."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

import pytest

import workgraph.__main__ as wmain
from workgraph import featurelog
from workgraph.agents import HubPaths, worklog


def _ends() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in sorted(featurelog.log_dir().glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return [e for e in out if e["ev"] == "end"]


def _work_cli(hub: HubPaths, argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    worklog.add_work_parser(parser.add_subparsers(dest="agents_command"))
    s = featurelog.command(parser, ["work", *argv])
    with s:
        return s.exit(worklog.cmd_work(parser.parse_args(["work", *argv]), hub))


def test_unknown_work_item_is_a_refusal_not_a_failure(tmp_path: Path) -> None:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    rc = _work_cli(hub, ["claim", "deadbeef"])
    end = _ends()[-1]
    assert rc == 1
    assert end["outcome"] == "refused" and end["code"] == "1"
    assert "deadbeef" in end["msg"]


def test_work_os_error_stays_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)

    def broken(*_a: Any, **_k: Any) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(worklog, "_dispatch", broken)
    rc = _work_cli(hub, ["list"])
    end = _ends()[-1]
    assert rc == 1 and end["outcome"] == "exit:1"


class _ClosedPipe(io.StringIO):
    def flush(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")

    def fileno(self) -> int:
        raise ValueError("no fd")


def test_reader_that_quits_ends_the_command_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def dispatch(_args: Any) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(wmain, "_dispatch", dispatch)
    monkeypatch.setattr(wmain.sys, "stdout", _ClosedPipe())
    assert wmain.main(["version"]) == 0
    assert _ends()[-1]["outcome"] == "ok"


def test_broken_pipe_elsewhere_is_still_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def dispatch(_args: Any) -> int:
        raise BrokenPipeError(32, "Broken pipe")  # a subprocess pipe, stdout fine

    monkeypatch.setattr(wmain, "_dispatch", dispatch)
    monkeypatch.setattr(wmain.sys, "stdout", io.StringIO())
    with pytest.raises(BrokenPipeError):
        wmain.main(["version"])
    assert _ends()[-1]["outcome"] == "fail"
