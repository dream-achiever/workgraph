# SPDX-License-Identifier: Apache-2.0
"""LLD graders (ADR-0093 §7): AST metrics, SOLID findings, scores, adapters."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from workgraph.agents import HubPaths
from workgraph.agents.career import cli_lld, lld_metrics, lld_solid, lld_tools, mock
from workgraph.agents.career import config as cfgmod

GOOD = """
from abc import ABC, abstractmethod


class Store(ABC):
    @abstractmethod
    def get(self, key): ...


class Cache:
    def __init__(self, store, cap=10):
        self.store = store
        self.cap = cap
        self.items = {}

    def get(self, key):
        if key in self.items:
            return self.items[key]
        return self.store.get(key)

    def put(self, key, value):
        self.items[key] = value
        self.evict()

    def evict(self):
        while len(self.items) > self.cap:
            self.items.pop(next(iter(self.items)))
"""

SMELLY = """
class Repo:
    def save(self, x):
        return x


class Base:
    def area(self, a):
        return a

    def name(self):
        return "b"


class Child(Base):
    def area(self, a, b):
        return a * b

    def name(self):
        raise NotImplementedError


class God:
    def __init__(self):
        self.repo = Repo()

    def a(self):
        return self.x

    def b(self):
        return self.y

    def c(self):
        return self.z

    def d(self):
        return 1

    def e(self):
        return 2

    def f(self):
        return 3

    def g(self, items=[]):
        try:
            return items
        except:
            return None


def kind(v):
    if isinstance(v, int):
        return "i"
    elif isinstance(v, str) and v:
        return "s"
    elif isinstance(v, list):
        return "l"
    return "?"
"""


@pytest.fixture
def paths(tmp_path: Path) -> HubPaths:
    hub = HubPaths(tmp_path / "home")
    hub.agents_dir.mkdir(parents=True)
    return hub


def _folder(tmp_path: Path, name: str, code: str) -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "code.py").write_text(code, encoding="utf-8")
    (d / "test_code.py").write_text("def test_x():\n    assert True\n", "utf-8")
    return d


def test_good_code_metrics_and_full_scores(tmp_path: Path) -> None:
    m = lld_metrics.analyse(_folder(tmp_path, "good", GOOD))
    assert m.files == ["code.py"]  # tests skipped
    c = {x.name: x for x in m.classes}["Cache"]
    assert (len(c.methods), c.public, c.lcom4, c.depth) == (4, 3, 1, 0)
    assert c.max_complexity == 2  # get: one if; evict: one while
    assert {x.name: x for x in m.classes}["Store"].abstract
    rep = lld_solid.report(m)
    assert rep["findings"] == []
    assert rep["scores"]["overall"] == 10.0
    assert rep["signals"] and "Store" in rep["signals"][0]


def test_smelly_code_findings_and_scores(tmp_path: Path) -> None:
    m = lld_metrics.analyse(_folder(tmp_path, "bad", SMELLY))
    god = {x.name: x for x in m.classes}["God"]
    assert (len(god.methods), god.public, god.lcom4) == (8, 7, 7)
    assert {x.name: x for x in m.classes}["Child"].depth == 1
    kind = {f.name: f for f in m.funcs}["kind"]
    assert kind.complexity == 5  # 3 if/elif + 1 extra and-operand + 1
    rules = [f.rule for f in lld_solid.findings(m)]
    assert sorted(rules) == sorted(
        [
            "god-class",
            "low-cohesion",
            "changed-signature",
            "refused-bequest",
            "concrete-collaborator",
            "type-switch",
            "mutable-default",
            "bare-except",
        ]
    )
    s = lld_solid.scores(lld_solid.findings(m))
    assert s["S"] == 6.0 and s["O"] == 7.0 and s["L"] == 5.0 and s["I"] == 10.0
    assert s["D"] == 8.0 and s["cohesion"] == 4.0 and s["hygiene"] == 6.0
    assert s["complexity"] == 10.0
    assert s["overall"] == round(sum(s[b] for b in lld_solid.BUCKETS) / 8, 1)
    where = [f.where for f in lld_solid.findings(m) if f.rule == "type-switch"]
    assert where == ["code.py:53"]


def test_fat_interface_and_match_switch(tmp_path: Path) -> None:
    code = "from typing import Protocol\n\nclass P(Protocol):\n" + "".join(
        f"    def m{i}(self): ...\n" for i in range(5)
    )
    code += (
        "\ndef f(x):\n    match x:\n        case int(): return 1\n"
        "        case str(): return 2\n        case list(): return 3\n"
    )
    rep = lld_solid.report(lld_metrics.analyse(_folder(tmp_path, "p", code)))
    assert {f["rule"] for f in rep["findings"]} == {"fat-interface", "type-switch"}
    assert rep["scores"]["I"] == 7.0


def test_syntax_error_is_reported_not_raised(tmp_path: Path) -> None:
    m = lld_metrics.analyse(_folder(tmp_path, "x", "def (:\n"))
    assert m.files == [] and "syntax error" in m.errors[0]


def test_facts_and_table_cite_file_line(tmp_path: Path) -> None:
    rep = lld_solid.report(lld_metrics.analyse(_folder(tmp_path, "b", SMELLY)))
    facts = lld_solid.facts(rep)
    assert "god-class" in facts and "code.py:" in facts and "LCOM4" in facts
    assert any("overall" in ln for ln in lld_solid.table(rep))


RUFF_JSON = json.dumps(
    [
        {
            "code": "E722",
            "message": "Do not use bare `except`",
            "filename": "/r/a.py",
            "location": {"row": 5, "column": 5},
        },
        {"code": "C901", "message": "too complex", "filename": "/r/b.py",
         "location": {"row": 2, "column": 1}},
    ]
)  # fmt: skip
PMD_JSON = json.dumps(
    {
        "formatVersion": 0,
        "files": [
            {
                "filename": "/r/A.java",
                "violations": [
                    {"beginline": 3, "rule": "GodClass", "priority": 3,
                     "description": "Possible God Class"},
                    {"beginline": 9, "rule": "CyclomaticComplexity", "priority": 1,
                     "description": "complex"},
                ],
            }
        ],
    }
)  # fmt: skip


class _Proc:
    def __init__(self, out: str, rc: int) -> None:
        self.stdout, self.stderr, self.returncode = out, "", rc


def test_ruff_adapter_with_fake_runner() -> None:
    seen: list[list[str]] = []

    def run(cmd: list[str], **kw: Any) -> _Proc:
        seen.append(cmd)
        return _Proc(RUFF_JSON, 1)

    found, note = lld_tools.ruff(Path("/r"), run, lambda n: f"/bin/{n}")
    assert [f.rule for f in found] == ["ruff:E722", "ruff:C901"]
    assert [f.bucket for f in found] == ["hygiene", "complexity"]
    assert found[0].where == "a.py:5" and "--output-format" in seen[0]
    assert "2 finding" in note


def test_pmd_adapter_and_missing_tools() -> None:
    def run(cmd: list[str], **kw: Any) -> _Proc:
        assert "category/java/design.xml" in cmd and "json" in cmd
        return _Proc(PMD_JSON, 4)

    found, _ = lld_tools.pmd(Path("/r"), run, lambda n: "/bin/pmd")
    assert [(f.rule, f.bucket, f.penalty) for f in found] == [
        ("pmd:GodClass", "S", 1.0),
        ("pmd:CyclomaticComplexity", "complexity", 2.0),
    ]
    assert lld_tools.pmd(Path("/r"), run, lambda n: None) == ([], lld_tools.PMD_HINT)
    assert lld_tools.ruff(Path("/r"), run, lambda n: None)[1] == lld_tools.RUFF_HINT
    bad = lld_tools.pmd(Path("/r"), lambda *a, **k: _Proc("", 2), lambda n: "/x")
    assert bad[0] == [] and "exit 2" in bad[1]


def test_parse_handles_garbage() -> None:
    assert lld_tools.parse_ruff("not json", Path("/")) == []
    assert lld_tools.parse_pmd("[]", Path("/")) == []


def test_review_java_folder_uses_pmd(tmp_path: Path) -> None:
    (tmp_path / "A.java").write_text("class A {}", encoding="utf-8")

    def run(cmd: list[str], **kw: Any) -> _Proc:
        return _Proc(PMD_JSON, 0)

    rep, _ = cli_lld.review(tmp_path, run=run, which=lambda n: f"/bin/{n}")
    assert rep["language"] == "java" and len(rep["findings"]) == 2
    assert rep["scores"]["S"] == 9.0


def _parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    cli_lld.add_parsers(p.add_subparsers(dest="career_command"))
    return p.parse_args(argv)


def test_cli_review_no_model_saves_history(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    d = _folder(tmp_path, "b", SMELLY)
    args = _parse(["lld", "review", str(d), "--no-model", "--no-tools"])
    assert cli_lld.HANDLERS["lld"](args, paths, cfgmod.CareerConfig()) == 0
    out = capsys.readouterr().out
    assert "god-class" in out and "Scores" in out
    rows = [json.loads(x) for x in cli_lld.reviews_path(paths).read_text().splitlines()]
    assert rows[-1]["grade"] is None and "god-class" in rows[-1]["rules"]


def test_judge_prompt_gets_facts() -> None:
    prompts: list[str] = []

    def chat(model: str, system: str, user: str, tokens: int) -> str:
        prompts.append(user)
        return json.dumps({"lines": [], "strong": [], "fix": []})

    rubric = mock.load_rubric(None, "lld")
    s = mock.Session("lld", "senior", "lld", mock.Question("q", "x"), 1)
    mock.grade(rubric, s, [(chat, "m")], "FACT-123 god-class")
    mock.grade(rubric, s, [(chat, "m")])
    assert "FACT-123" in prompts[0] and "Measured facts" not in prompts[1]


def test_kata_check_shows_metrics_and_stores_lld(
    paths: HubPaths, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from workgraph.agents.career import cli_prep, kata

    dest = tmp_path / "k"
    kata.start(
        kata.load("lru-cache"), dest, None, __import__("datetime").datetime.now()
    )
    p = argparse.ArgumentParser()
    cli_prep.add_parsers(p.add_subparsers(dest="career_command"))
    args = p.parse_args(["kata", "check", str(dest), "--no-judge"])
    if kata.pytest_missing():
        pytest.skip("pytest missing")
    assert cli_prep.HANDLERS["kata"](args, paths, cfgmod.CareerConfig()) == 0
    assert "Design metrics" in capsys.readouterr().out
    row = kata.history(paths)[-1]
    assert "overall" in row["lld"]["scores"] and "passed" in row


def test_subprocess_default_is_real_run() -> None:
    assert lld_tools.ruff.__defaults__ is not None
    assert lld_tools.ruff.__defaults__[0] is subprocess.run
