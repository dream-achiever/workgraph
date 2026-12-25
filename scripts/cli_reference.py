# SPDX-License-Identifier: Apache-2.0
"""Write the `workgraph` command reference and lint the command tree.

Both read the live argparse tree (``workgraph.__main__.build_parser``), so the
reference cannot drift from the code and the lint sees every command:

    uv run python scripts/cli_reference.py --write    # write docs/reference/cli.md
    uv run python scripts/cli_reference.py --check    # exit 1 if the page is stale
    uv run python scripts/cli_reference.py --lint     # list today's violations
    uv run python scripts/cli_reference.py --shrink   # drop fixed baseline entries

Lint rules (tests/test_cli_lint.py; today's violations are frozen in
tests/fixtures/cli_lint_baseline.json, which may only shrink):

- ``help``: every command and every visible argument has help text.
- ``name-style``: command names and long options are lower-case kebab-case.
- ``flag-meaning``: one long option takes a value (or not) and pairs with one
  short option the same way everywhere; ``positional-vs-flag``: a value that
  is a ``--flag`` elsewhere is also accepted as that flag.
- ``json``: a command that prints data (status, list, show, ...) has ``--json``.

The page renders from the argument objects, not from ``format_help``, so it
is the same on every Python version and terminal width.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "docs" / "reference" / "cli.md"
BASELINE = ROOT / "tests" / "fixtures" / "cli_lint_baseline.json"

KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LONG = re.compile(r"^--[a-z0-9]+(-[a-z0-9]+)*$")
# leaf command names that print data: they should offer --json
DATA_VERBS = frozenset(
    {
        "status",
        "list",
        "ls",
        "show",
        "report",
        "stats",
        "info",
        "history",
        "metrics",
        "scorecard",
        "digest",
        "coverage",
    }
)
# positional names too generic to mean the same as a --flag of that name
# elsewhere (``action`` of one command is not ``--action`` of another)
GENERIC = frozenset(
    {
        "action",
        "args",
        "argv",
        "cmd",
        "command",
        "dir",
        "file",
        "id",
        "items",
        "kind",
        "name",
        "out",
        "path",
        "paths",
        "query",
        "result",
        "target",
        "text",
        "value",
        "what",
        "words",
    }
)


@dataclass
class Command:
    path: tuple[str, ...]
    help: str
    parser: argparse.ArgumentParser
    aliases: list[str] = field(default_factory=list)
    children: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return " ".join(("workgraph", *self.path))

    @property
    def key(self) -> str:
        return " ".join(self.path) or "<root>"

    def arguments(self) -> list[argparse.Action]:
        """Visible arguments, without --help and the subcommand slot."""
        return [
            a
            for a in self.parser._actions
            if not isinstance(a, argparse._HelpAction | argparse._SubParsersAction)
            and a.help is not argparse.SUPPRESS
        ]

    def options(self) -> dict[str, argparse.Action]:
        return {
            s: a
            for a in self.parser._actions
            if not isinstance(a, argparse._HelpAction)
            for s in a.option_strings
        }


def build() -> argparse.ArgumentParser:
    sys.path.insert(0, str(ROOT / "src"))
    from workgraph.__main__ import build_parser

    return build_parser()


def walk(parser: argparse.ArgumentParser | None = None) -> list[Command]:
    """Every command, parents before children, in definition order."""
    out: list[Command] = []

    def visit(p: argparse.ArgumentParser, path: tuple[str, ...], help_: str) -> Command:
        cmd = Command(path, help_, p)
        out.append(cmd)
        for action in p._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            helps = {c.dest: c.help for c in action._choices_actions}
            seen: dict[int, Command] = {}
            for name, child in action.choices.items():
                if id(child) in seen:  # an alias of a command already walked
                    seen[id(child)].aliases.append(name)
                    continue
                h = helps.get(name)
                if h is argparse.SUPPRESS:
                    continue  # a hidden command
                cmd.children.append(name)
                seen[id(child)] = visit(child, (*path, name), h or "")
        return cmd

    root = parser or build()
    visit(root, (), root.description or "")
    return out


# --- reference page ------------------------------------------------------


def _home(text: str) -> str:
    return text.replace(str(Path.home()), "~")


def _help_of(action: argparse.Action, prog: str) -> str:
    if not action.help:
        return ""
    try:
        text = argparse.HelpFormatter(prog)._expand_help(action)
    except (KeyError, TypeError, ValueError):
        text = action.help
    return _home(" ".join(text.split()))


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def _metavar(action: argparse.Action) -> str:
    if action.metavar is not None:
        mv = action.metavar
        return " ".join(mv) if isinstance(mv, tuple) else str(mv)
    if action.choices is not None and not action.option_strings:
        return "{" + ",".join(str(c) for c in action.choices) + "}"
    return action.dest.upper() if action.option_strings else action.dest


def _takes_value(action: argparse.Action) -> bool:
    return action.nargs != 0


def _spelling(action: argparse.Action) -> str:
    if not action.option_strings:
        mv = _metavar(action)
        if action.nargs in ("?",):
            return f"[{mv}]"
        if action.nargs in ("*",):
            return f"[{mv} ...]"
        if action.nargs in ("+",):
            return f"{mv} [{mv} ...]"
        return mv
    names = ", ".join(action.option_strings)
    return f"{names} {_metavar(action)}" if _takes_value(action) else names


def _usage(cmd: Command) -> str:
    parts = [cmd.name]
    if cmd.children:
        parts.append("{" + ",".join(cmd.children) + "}")
    for a in cmd.arguments():
        if a.option_strings:
            first = (
                a.option_strings[-1]
                if len(a.option_strings) > 1
                else a.option_strings[0]
            )
            for s in a.option_strings:
                if s.startswith("--"):
                    first = s
                    break
            text = f"{first} {_metavar(a)}" if _takes_value(a) else first
            parts.append(text if a.required else f"[{text}]")
        else:
            parts.append(_spelling(a))
    return " ".join(parts)


def _choices(action: argparse.Action) -> str:
    if action.choices is None or not action.option_strings:
        return ""
    return " Choices: " + ", ".join(f"`{c}`" for c in action.choices) + "."


def render(commands: list[Command] | None = None) -> str:
    cmds = commands if commands is not None else walk()
    leaves = [c for c in cmds if not c.children and c.path]
    lines = [
        "# Command reference",
        "",
        "<!-- Generated by scripts/cli_reference.py from the argparse tree:",
        "     edit the code, then: uv run python scripts/cli_reference.py --write",
        "     tests/test_cli_reference.py fails when this page is out of date. -->",
        "",
        f"`workgraph` has {len(cmds) - 1} commands ({len(leaves)} that run "
        "something, the rest group them). Every command also takes `-h`/`--help`.",
        "",
        "| Command | What it does |",
        "| --- | --- |",
    ]
    for c in cmds[1:]:
        lines.append(f"| `{c.name}` | {_cell(_home(' '.join(c.help.split())))} |")
    for c in cmds:
        depth = min(len(c.path), 4)
        lines += ["", f"{'#' * (depth + 1) if c.path else '##'} {c.name}", ""]
        if c.help:
            lines += [_cell(_home(" ".join(c.help.split()))), ""]
        if c.aliases:
            lines += [
                "Also spelled: " + ", ".join(f"`{a}`" for a in c.aliases) + ".",
                "",
            ]
        lines += ["```text", _home(_usage(c)), "```"]
        args = c.arguments()
        if args:
            lines += ["", "| Argument | Meaning |", "| --- | --- |"]
            for a in args:
                text = _help_of(a, c.name)
                req = " Required." if a.required and a.option_strings else ""
                meaning = f"{_cell(text)}{req}{_cell(_choices(a))}"
                lines.append(f"| `{_cell(_spelling(a))}` | {meaning} |")
        if c.children:
            lines += [
                "",
                "Subcommands: " + ", ".join(f"`{n}`" for n in c.children) + ".",
            ]
    return "\n".join(lines).rstrip() + "\n"


# --- lint ----------------------------------------------------------------


def _signature(action: argparse.Action) -> str:
    if not _takes_value(action):
        return "switch"
    kind = getattr(action.type, "__name__", None) or (
        "str" if action.type is None else "custom"
    )
    return f"value:{kind}"


def lint(commands: list[Command] | None = None) -> dict[str, list[str]]:
    """rule -> sorted violations (``path :: detail``)."""
    cmds = commands if commands is not None else walk()
    found: dict[str, set[str]] = defaultdict(set)
    sig_by_flag: dict[str, Counter[str]] = defaultdict(Counter)
    long_by_short: dict[str, Counter[str]] = defaultdict(Counter)
    flag_names: set[str] = set()
    for c in cmds:
        for opt, a in c.options().items():
            if opt.startswith("--"):
                sig_by_flag[opt][_signature(a)] += 1
                flag_names.add(opt[2:].replace("-", "_"))
                shorts = [s for s in a.option_strings if not s.startswith("--")]
                for s in shorts:
                    long_by_short[s][opt] += 1
    for c in cmds:
        if c.path and not c.help.strip():
            found["help"].add(f"{c.key} :: command has no help")
        for a in c.arguments():
            if not (a.help or "").strip():
                found["help"].add(f"{c.key} :: {_spelling(a)} has no help")
        if c.path and not KEBAB.match(c.path[-1]):
            found["name-style"].add(f"{c.key} :: command name {c.path[-1]!r}")
        opts = c.options()
        for opt, a in opts.items():
            if opt.startswith("--") and not LONG.match(opt):
                found["name-style"].add(f"{c.key} :: option {opt}")
            if opt.startswith("--") and len(sig_by_flag[opt]) > 1:
                want, n = sig_by_flag[opt].most_common(1)[0]
                got = _signature(a)
                if got != want and n > 1:
                    found["flag-meaning"].add(
                        f"{c.key} :: {opt} is {got}, elsewhere {want}"
                    )
            if (
                not opt.startswith("--")
                and opt.startswith("-")
                and len(long_by_short[opt]) > 1
            ):
                longs = [s for s in a.option_strings if s.startswith("--")]
                want, n = long_by_short[opt].most_common(1)[0]
                if longs and want not in longs and n > 1:
                    found["flag-meaning"].add(
                        f"{c.key} :: {opt} means {longs[0]}, elsewhere {want}"
                    )
        for a in c.arguments():
            if a.option_strings or a.dest not in flag_names or a.dest in GENERIC:
                continue
            flag = "--" + a.dest.replace("_", "-")
            if flag not in opts:
                found["positional-vs-flag"].add(
                    f"{c.key} :: positional {a.dest} is not also accepted as {flag}"
                )
        if (
            c.path
            and not c.children
            and c.path[-1] in DATA_VERBS
            and "--json" not in opts
        ):
            found["json"].add(f"{c.key} :: prints data without --json")
    return {rule: sorted(v) for rule, v in sorted(found.items())}


def load_baseline() -> dict[str, list[str]]:
    data: dict[str, list[str]] = json.loads(BASELINE.read_text(encoding="utf-8"))
    return data


def write_baseline(data: dict[str, list[str]]) -> None:
    BASELINE.write_text(
        json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def count(data: dict[str, list[str]]) -> int:
    return sum(len(v) for v in data.values())


def iter_new(
    now: dict[str, list[str]], base: dict[str, list[str]]
) -> Iterator[tuple[str, str]]:
    for rule, items in now.items():
        known = set(base.get(rule, []))
        for item in items:
            if item not in known:
                yield rule, item


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="write the reference page")
    mode.add_argument(
        "--check", action="store_true", help="exit 1 if the page is stale"
    )
    mode.add_argument("--lint", action="store_true", help="print today's violations")
    mode.add_argument(
        "--shrink", action="store_true", help="drop fixed violations from the baseline"
    )
    mode.add_argument(
        "--init",
        action="store_true",
        help="first write of the baseline (never on an existing one)",
    )
    args = ap.parse_args(argv)
    cmds = walk()
    if args.write or args.check:
        text = render(cmds)
        old = PAGE.read_text(encoding="utf-8") if PAGE.exists() else ""
        if args.check:
            if old != text:
                page = PAGE.relative_to(ROOT)
                print(f"{page} is stale: run scripts/cli_reference.py --write")
                return 1
            return 0
        PAGE.parent.mkdir(parents=True, exist_ok=True)
        PAGE.write_text(text, encoding="utf-8")
        print(f"wrote {PAGE.relative_to(ROOT)} ({len(cmds) - 1} commands)")
        return 0
    now = lint(cmds)
    if args.lint:
        for rule, items in now.items():
            for item in items:
                print(f"{rule}: {item}")
        print(f"{count(now)} violations", file=sys.stderr)
        return 0
    if args.init:
        if BASELINE.exists():
            print("baseline exists: use --shrink", file=sys.stderr)
            return 1
        write_baseline(now)
        print(f"baseline: {count(now)} violations")
        return 0
    base = load_baseline()
    new = list(iter_new(now, base))
    if new:
        for rule, item in new:
            print(f"new {rule}: {item}", file=sys.stderr)
        print("fix the new violations; --shrink never adds one", file=sys.stderr)
        return 1
    kept = {
        r: [i for i in items if i in set(now.get(r, []))] for r, items in base.items()
    }
    kept = {r: v for r, v in kept.items() if v}
    write_baseline(kept)
    print(f"baseline: {count(base)} -> {count(kept)} violations")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
