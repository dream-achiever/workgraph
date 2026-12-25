# SPDX-License-Identifier: Apache-2.0
"""Lint of the `workgraph` command tree (scripts/cli_reference.py).

Rules: help text on every command and argument; kebab-case names; one long
option means one thing everywhere (switch or value, one short form); a value
that is a ``--flag`` elsewhere is accepted as that flag too; a command that
prints data has ``--json``.

Today's violations are frozen in tests/fixtures/cli_lint_baseline.json. It may
only shrink: a new violation fails here, and so does an entry that is fixed
but still listed (drop it with ``scripts/cli_reference.py --shrink``).
"""

from __future__ import annotations

import argparse

from helpers_cli_scripts import load

# the baseline's size when it was frozen; lower it when the baseline shrinks
CEILING = 668


def test_no_new_violations() -> None:
    ref = load("cli_reference")
    new = list(ref.iter_new(ref.lint(), ref.load_baseline()))
    assert (
        new == []
    ), f"new CLI lint violations (fix them, never add to the baseline): {new}"


def test_the_baseline_only_shrinks() -> None:
    ref = load("cli_reference")
    now = ref.lint()
    base = ref.load_baseline()
    fixed = [
        (rule, item)
        for rule, items in base.items()
        for item in items
        if item not in set(now.get(rule, []))
    ]
    assert (
        fixed == []
    ), f"fixed: run scripts/cli_reference.py --shrink to drop {fixed[:5]}"
    assert ref.count(base) <= CEILING


def _tree(build: object) -> list[object]:
    ref = load("cli_reference")
    parser = argparse.ArgumentParser(prog="t")
    sub = parser.add_subparsers(dest="cmd")
    build(sub)  # type: ignore[operator]
    commands: list[object] = ref.walk(parser)
    return commands


def test_each_rule_finds_its_violation() -> None:
    ref = load("cli_reference")

    def build(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
        a = sub.add_parser("status", help="show")  # no --json
        a.add_argument("feature", nargs="?", help="one")  # --feature exists below
        b = sub.add_parser("Bad_Name", help="x")
        b.add_argument("--snake_case", help="x")
        b.add_argument("--days", type=int, help="x")
        c = sub.add_parser("other")  # no help
        c.add_argument("--days", type=int, help="x")
        c.add_argument("--feature", help="x")
        d = sub.add_parser("third", help="x")
        d.add_argument("--days", action="store_true", help="x")  # a switch here

    found = ref.lint(_tree(build))
    assert "status :: prints data without --json" in found["json"]
    assert "status :: positional feature is not also accepted as --feature" in (
        found["positional-vs-flag"]
    )
    assert "Bad_Name :: command name 'Bad_Name'" in found["name-style"]
    assert "Bad_Name :: option --snake_case" in found["name-style"]
    assert "other :: command has no help" in found["help"]
    assert "third :: --days is switch, elsewhere value:int" in found["flag-meaning"]


def test_a_flag_alias_of_a_positional_is_clean() -> None:
    ref = load("cli_reference")

    def build(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
        a = sub.add_parser("status", help="show")
        a.add_argument("feature", nargs="?", default=argparse.SUPPRESS, help="one")
        a.add_argument("--feature", default="", help="same as FEATURE")
        a.add_argument("--json", action="store_true", help="as JSON")

    assert ref.lint(_tree(build)) == {}
