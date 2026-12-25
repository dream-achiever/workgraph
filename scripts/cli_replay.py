# SPDX-License-Identifier: Apache-2.0
"""Replay every known `workgraph ...` command line against today's parser.

A command line that worked must keep working (AGENTS.md: backward
compatibility first). This collects the command lines people and jobs use and
parses each one with the live argparse tree (nothing runs):

- this repo: backtick spans and code blocks in docs, shell scripts, hook
  configs, and ``["workgraph", ...]`` argv lists in Python;
- with ``--hub DIR`` (default ``~/.agents`` when it exists and ``--hub`` is
  given without a value): ``schedule.json`` job steps, ``hooks.json``,
  ``chains.json``, ``AGENTS.md``, ``rules/*.md`` and ``skills/**/*.md``.

    uv run python scripts/cli_replay.py               # this repo
    uv run python scripts/cli_replay.py --hub         # plus ~/.agents
    uv run python scripts/cli_replay.py --dump FILE   # parsed namespaces as JSON

Placeholders (``<feature>``, ``HOST``, ``[--json]``, ``a|b``, ``...``) are
filled in; an ``invalid choice`` or number error on a filled-in placeholder
retries with an allowed value. ``--dump`` writes what each line parses to,
so two trees (before and after a change) can be compared line by line.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import shlex
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = (".md", ".txt", ".toml", ".yml", ".yaml", ".sh", ".py", ".json", ".cfg")

BACKTICK = re.compile(r"`((?:[^`\n]*\s)?workgraph\s[^`\n]+)`")
ARGV_LIST = re.compile(r"\[\s*[\"']workgraph[\"']\s*,([^\]]*)\]")
STRING = re.compile(r"""^\s*(?:"([^"\\]*)"|'([^'\\]*)')\s*$""")
FENCE = re.compile(r"^\s*(?:\$\s+)?(?:uv run\s+)?workgraph\s+\S")
CUT = re.compile(r"\s\\?(?:\||&&|\|\||;|>|2>|<--|#)\s|\s2>&1|\$\(|\)|;(?:\s|$)|\s/\s")
PLACEHOLDER = "x"


@dataclass(frozen=True)
class Line:
    origin: str  # file:line
    text: str  # the command line as written


# errors of a command line that names real commands and flags but leaves out
# a value it needs: a mention in prose ("run `workgraph agents lessons add`"),
# not a call that stopped working
INCOMPLETE = re.compile(
    r"the following arguments are required|expected (?:one|at least one) argument"
    r"|one of the arguments .* is required"
)


@dataclass(frozen=True)
class Result:
    line: Line
    argv: tuple[str, ...]
    ok: bool
    error: str = ""
    namespace: str = ""

    @property
    def outcome(self) -> str:
        """parses | mention | fail."""
        if self.ok:
            return "parses"
        return "mention" if INCOMPLETE.search(self.error) else "fail"


# --- collect -------------------------------------------------------------


def _tracked(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return [p for p in root.rglob("*") if p.is_file()]
    return [root / f for f in out.splitlines()]


def _skip_repo_file(rel: str) -> bool:
    # generated files restate the parser; tests and fixtures hold deliberate
    # bad command lines; CHANGELOG records commands as they were
    return (
        rel.startswith(("tests/", "docs/reference/cli.md", ".claude/", "graphify-out/"))
        or rel == "CHANGELOG.md"
        or "/fixtures/" in rel
    )


def _from_text(origin: str, text: str, *, fences: bool) -> Iterator[Line]:
    in_fence = False
    lines = text.splitlines()
    for n, raw in enumerate(lines, 1):
        if raw.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        for m in BACKTICK.finditer(raw):
            yield Line(f"{origin}:{n}", m.group(1))
        if fences and in_fence and FENCE.match(raw):
            whole, i = raw.strip(), n
            while whole.endswith("\\") and i < len(lines):  # a continued line
                whole, i = whole[:-1] + " " + lines[i].strip(), i + 1
            yield Line(f"{origin}:{n}", whole)


def _from_python(origin: str, text: str) -> Iterator[Line]:
    for m in ARGV_LIST.finditer(text):
        items = [i for i in m.group(1).split(",") if i.strip()]
        words: list[str] = []
        for item in items:
            s = STRING.match(item)
            if not s:
                break  # a computed item: keep the literal prefix only
            words.append(s.group(1) if s.group(1) is not None else s.group(2))
        if len(words) == len(items) and words:
            n = text.count("\n", 0, m.start()) + 1
            yield Line(f"{origin}:{n}", shlex.join(["workgraph", *words]))


def _from_shell(origin: str, text: str) -> Iterator[Line]:
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if s.startswith("workgraph ") or s.startswith("exec workgraph "):
            yield Line(f"{origin}:{n}", s.removeprefix("exec "))


def repo_lines(root: Path = ROOT) -> list[Line]:
    out: list[Line] = []
    for path in _tracked(root):
        rel = path.relative_to(root).as_posix()
        if (
            _skip_repo_file(rel)
            or not rel.endswith(TEXT_SUFFIXES)
            or not path.is_file()
        ):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        out += _from_text(rel, text, fences=rel.endswith(".md"))
        if rel.endswith(".py"):
            out += _from_python(rel, text)
        if rel.endswith(".sh"):
            out += _from_shell(rel, text)
    return out


def _json_strings(data: Any) -> Iterator[str]:
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for v in data.values():
            yield from _json_strings(v)
    elif isinstance(data, list):
        for v in data:
            yield from _json_strings(v)


def _schedule_argvs(data: Any) -> Iterator[list[str]]:
    jobs = data.get("jobs") if isinstance(data, dict) else None
    for job in (jobs or {}).values():
        for step in job.get("steps") or [] if isinstance(job, dict) else []:
            argv = step.get("argv") if isinstance(step, dict) else None
            if isinstance(argv, list) and argv and str(argv[0]).endswith("workgraph"):
                yield [str(a) for a in argv]


def hub_lines(hub: Path) -> list[Line]:
    out: list[Line] = []
    sched = hub / "schedule.json"
    if sched.is_file():
        data = json.loads(sched.read_text(encoding="utf-8"))
        for argv in _schedule_argvs(data):
            out.append(Line(str(sched), shlex.join(["workgraph", *argv[1:]])))
    for name in ("hooks.json", "chains.json"):
        f = hub / name
        if f.is_file():
            for s in _json_strings(json.loads(f.read_text(encoding="utf-8"))):
                for m in re.finditer(r"(?:^|\s)(workgraph\s[^;&|\n]+)", s):
                    out.append(Line(str(f), m.group(1)))
    docs = [hub / "AGENTS.md", *sorted(hub.glob("rules/*.md"))]
    docs += sorted(hub.glob("skills/**/*.md"))
    for f in docs:
        if f.is_file():
            out += _from_text(str(f), f.read_text(encoding="utf-8"), fences=True)
    return out


# --- replay --------------------------------------------------------------


def _words(text: str) -> list[str] | None:
    """The argv after ``workgraph``, placeholders filled in; None if not a command."""
    text = re.sub(r"<[^<>]*>", PLACEHOLDER, text)  # <lead id>, <feature>
    m = CUT.search(text)
    text = text[: m.start()] if m else text
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    while tokens and tokens[0] != "workgraph":
        tokens.pop(0)
    if not tokens:
        return None
    words: list[str] = []
    for tok in tokens[1:]:
        if tok in ("...", "…") or tok.startswith(("...", "…")):
            break
        tok = tok.strip("[]").rstrip(".,:")
        if not tok:
            continue
        if "|" in tok:
            tok = tok.split("|")[0]
        if tok.startswith("{") and tok.endswith("}"):
            tok = tok[1:-1].split(",")[0]
        if re.fullmatch(r"<[^>]*>|[A-Z][A-Z0-9_]*(?:=\S*)?|\$\w+|\$\{\w+\}", tok):
            tok = PLACEHOLDER
        elif (
            "=" in tok
            and tok.startswith("--")
            and re.search(r"=<[^>]*>$|=[A-Z_]+$", tok)
        ):
            tok = tok.split("=")[0] + "=" + PLACEHOLDER
        words.append(tok)
    return words


def _parse(parser: argparse.ArgumentParser, argv: list[str]) -> tuple[bool, str, Any]:
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        try:
            ns = parser.parse_args(argv)
        except SystemExit as e:
            last = err.getvalue().strip().splitlines()[-1:]
            return e.code in (0, None), (last[0] if last else ""), None
    return True, "", ns


_CHOICE = re.compile(r"invalid choice: '?x'? \(choose from ([^)]*)\)")
_ALTERNATIVES = re.compile(r"invalid choice: '([\w-]+)/[\w/-]+'")
_NUMBER = re.compile(r"invalid (int|float|_\w+|\w+) value: '?x'?")


def _retry_value(error: str) -> str | None:
    m = _CHOICE.search(error)
    if m:
        allowed = [c.strip().strip("'\"") for c in m.group(1).split(",")]
        return next((c for c in allowed if c), None)
    if _NUMBER.search(error):
        return "1"
    return None


def _show(ns: Any) -> str:
    def plain(v: Any) -> Any:
        if callable(v):
            return f"<{getattr(v, '__qualname__', type(v).__name__)}>"
        if isinstance(v, list | tuple):
            return [plain(i) for i in v]
        if isinstance(v, dict):
            return {str(k): plain(i) for k, i in v.items()}
        if isinstance(v, str | int | float | bool) or v is None:
            return v
        return str(v)

    return json.dumps(
        {k: plain(v) for k, v in sorted(vars(ns).items())}, sort_keys=True
    )


def replay(parser: argparse.ArgumentParser, lines: Iterable[Line]) -> list[Result]:
    top = {
        name
        for a in parser._actions
        if isinstance(a, argparse._SubParsersAction)
        for name in a.choices
    } | {"--version", "--help", "-h"}
    out: list[Result] = []
    seen: set[tuple[str, ...]] = set()
    for line in lines:
        words = _words(line.text)
        if not words or words[0] not in top:
            continue  # prose ("workgraph itself") or not a command line
        key = tuple(words)
        if key in seen:
            continue
        seen.add(key)
        argv = list(words)
        ok, error, ns = _parse(parser, argv)
        for _ in range(6):
            alt = _ALTERNATIVES.search(error)  # "start/log" in prose: the first
            if not ok and alt:
                bad = next(w for w in argv if w.startswith(alt.group(1) + "/"))
                argv[argv.index(bad)] = alt.group(1)
            elif ok or PLACEHOLDER not in argv or _retry_value(error) is None:
                break
            else:
                argv[argv.index(PLACEHOLDER)] = str(_retry_value(error))
            ok, error, ns = _parse(parser, argv)
        out.append(
            Result(line, tuple(argv), ok, error, _show(ns) if ns is not None else "")
        )
    return out


def build() -> argparse.ArgumentParser:
    sys.path.insert(0, str(ROOT / "src"))
    from workgraph.__main__ import build_parser

    return build_parser()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument(
        "--hub",
        nargs="?",
        const=str(Path.home() / ".agents"),
        default=None,
        help="also replay the hub's schedule.json, hooks, chains, rules and skills",
    )
    ap.add_argument(
        "--dump", type=Path, default=None, help="write parsed namespaces as JSON"
    )
    ap.add_argument(
        "--quiet", action="store_true", help="print failures and the total only"
    )
    args = ap.parse_args(argv)
    lines = repo_lines()
    if args.hub:
        lines += hub_lines(Path(args.hub).expanduser())
    results = replay(build(), lines)
    bad = [r for r in results if r.outcome == "fail"]
    mentions = sum(r.outcome == "mention" for r in results)
    if args.dump:
        args.dump.write_text(
            json.dumps(
                {
                    shlex.join(r.argv): r.namespace or f"ERROR {r.error}"
                    for r in results
                },
                indent=1,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    for r in bad:
        line = shlex.join(["workgraph", *r.argv])
        print(f"FAIL {r.line.origin}: {line}\n     {r.error}")
    print(
        f"{len(results)} command lines: {len(results) - len(bad) - mentions} parse, "
        f"{mentions} name real commands but leave out a value, {len(bad)} fail"
    )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
