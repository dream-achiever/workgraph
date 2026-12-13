# SPDX-License-Identifier: Apache-2.0
"""CodeGraph route discovery (ADR-0023/0034) over a scripted fake CLI:
bad JSON, wrong shapes, failed runs, duplicate routes, caller shapes.
No real ``codegraph`` binary or subprocess runs."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from workgraph.graph import codegraph_routes as cr
from workgraph.plugins.resolve import ToolNotFoundError

Reply = str | None | Exception


class FakeRunner:
    """Answers by a key built from argv; ``None`` = exit 1, Exception = raised."""

    def __init__(self, answer: Callable[[list[str]], Reply]) -> None:
        self.answer = answer
        self.calls: list[list[str]] = []

    def run(
        self, argv: Sequence[str], *, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        args = list(argv)[1:]
        self.calls.append(args)
        out = self.answer(args)
        if isinstance(out, Exception):
            raise out
        if out is None:
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        return subprocess.CompletedProcess(argv, 0, out, "")


def _client(answer: Callable[[list[str]], Reply]) -> cr.CodeGraphRouteClient:
    return cr.CodeGraphRouteClient(
        binary=Path("/x/codegraph"), runner=FakeRunner(answer)
    )


def _repo(tmp_path: Path) -> Path:
    (tmp_path / ".codegraph").mkdir()
    return tmp_path


FEIGN = (
    "```java\n"
    "1\timport feign.RequestLine;\n"
    '2\t@RequestLine("GET /a") @RequestLine("GET /a")\n'
    "3\tString getA();\n"
    '4\t@RequestLine("POST")\n'
    '5\t@GetMapping("")\n'
    "6\t@PostMapping('/b')\n"
    "7\tget(id);\n"
    "```"
)


def test_call_sites_skip_bad_answers_and_dedupe(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "Fallback.java").write_text('import feign.X;\n@RequestLine("PUT /c")\n')

    def answer(args: list[str]) -> Reply:
        cmd = args[0]
        if cmd == "query":
            return {
                "RequestLine": json.dumps(
                    [
                        "x",
                        {"node": "x"},
                        {"node": {"filePath": "Client.java"}},
                        {"node": {"filePath": "Empty.java"}},
                        {"node": {"filePath": "notes.md"}},
                    ]
                ),
                "GetMapping": "{bad json",
                "PostMapping": json.dumps({"not": "a list"}),
            }.get(args[1])
        if cmd == "node":
            return FEIGN if args[4] == "Client.java" else ""
        if cmd == "files":
            return json.dumps(
                [
                    "x",
                    {"path": "Client.java"},
                    {"path": "Fallback.java"},
                    {"path": "Gone.java"},
                    {"path": "x.kt"},
                ]
            )
        if cmd == "callers":
            if args[1] == "getA":
                return json.dumps(
                    {
                        "callers": [
                            "x",
                            {"name": "svc", "filePath": "S.java", "startLine": 3},
                            {"name": "bare"},
                            {"filePath": "noname"},
                        ]
                    }
                )
            return None
        return None

    routes = _client(answer).discover_call_sites(root)
    got = [(r.method, r.path, r.file_path, r.line, r.symbol, r.callers) for r in routes]
    assert got == [
        ("GET", "/a", "Client.java", 2, "getA", ("svc@S.java:3", "bare")),
        ("POST", "/b", "Client.java", 6, "get", ()),
        ("PUT", "/c", "Fallback.java", 2, "", ()),
    ]


def test_callers_shapes() -> None:
    root = Path("/r")
    replies: dict[str, Reply] = {
        "a": "{bad",
        "b": json.dumps([1]),
        "c": json.dumps({"callers": "x"}),
    }
    c = _client(lambda args: replies[args[1]])
    assert c._callers(root, "") == []
    assert c._callers(root, "a") == []
    assert c._callers(root, "b") == []
    assert c._callers(root, "c") == []


def test_run_survives_os_error_and_timeout() -> None:
    c = _client(lambda args: OSError("no exec"))
    assert c._run(["x"]) is None
    c = _client(lambda args: subprocess.TimeoutExpired("codegraph", 1))
    assert c._run(["x"]) is None


def test_wildcard_files_wrong_shapes() -> None:
    root = Path("/r")
    assert _client(lambda a: None)._wildcard_candidate_files(root) == []
    assert _client(lambda a: "{bad")._wildcard_candidate_files(root) == []
    assert _client(lambda a: "{}")._wildcard_candidate_files(root) == []


def test_provider_routes_filter_bad_nodes(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    good = {"name": "GET /x", "filePath": "C.java", "startLine": 4}
    data = [
        "x",
        {"node": "x"},
        {"node": {"name": 1, "filePath": "C.java", "startLine": 1}},
        {"node": {"name": "GET /y", "filePath": 2, "startLine": 1}},
        {"node": {"name": "GET /y", "filePath": "C.java", "startLine": "1"}},
        {"node": {"name": "GET", "filePath": "C.java", "startLine": 1}},
        {"node": good},
        {"node": good},
    ]
    routes = _client(lambda a: json.dumps(data)).discover_provider_routes(root)
    assert [(r.method, r.path_template, r.line) for r in routes] == [("get", "/x", 4)]
    assert _client(lambda a: None).discover_provider_routes(root) == []
    assert _client(lambda a: "{bad").discover_provider_routes(root) == []
    assert _client(lambda a: "{}").discover_provider_routes(root) == []


def test_indexes_are_required(tmp_path: Path) -> None:
    c = _client(lambda a: "")
    with pytest.raises(FileNotFoundError):
        c.discover_call_sites(tmp_path)
    with pytest.raises(FileNotFoundError):
        c.discover_provider_routes(tmp_path)


def test_subprocess_runner_passes_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen["argv"], seen["kw"] = argv, kw
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    monkeypatch.setattr(cr.subprocess, "run", fake_run)
    out = cr.SubprocessCodeGraphRunner().run(("cg", "files"), timeout=3)
    assert out.stdout == "ok"
    assert seen["argv"] == ["cg", "files"]
    assert seen["kw"] == {
        "capture_output": True,
        "text": True,
        "timeout": 3,
        "check": False,
    }


def test_try_create_client_without_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str, override: Path | None) -> Path:
        raise ToolNotFoundError(name)

    monkeypatch.setattr(cr, "resolve_tool_binary", missing)
    assert cr.try_create_client() is None
    monkeypatch.setattr(cr, "resolve_tool_binary", lambda n, o: Path("/bin/cg"))
    c = cr.try_create_client(timeout_seconds=5)
    assert c is not None and c.binary == Path("/bin/cg") and c.timeout_seconds == 5
