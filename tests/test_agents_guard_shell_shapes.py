# SPDX-License-Identifier: Apache-2.0
"""Shell shapes the guard's parser once could not read (``case``, a piped
subshell, compound commands piped on): a corpus taken from real agent commands
(hosts, paths and names made generic), safety checks that no decision drops, and
seeded fuzz/property tests of the lexer."""

from __future__ import annotations

import contextlib
import random
from collections.abc import Iterator
from typing import Any

import pytest

from workgraph.agents import guard, guard_shell

RANK = {"allow": 0, "ask": 1, "deny": 2}


@pytest.fixture
def reported(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Calls of report.exception, the swallowed event behind health issues."""
    from workgraph import report

    seen: list[str] = []
    monkeypatch.setattr(report, "exception", lambda *a, **k: seen.append(repr(a)))
    return seen


# ---- corpus: real commands that fell back with a reported ShellParseError --------
PIPED_SUBSHELL = [
    '(echo \'{"jsonrpc":"2.0","id":1}\'; sleep 3) | timeout 10 tool run srv 2>&1'
    ' | head -c 400; echo; echo "exit=$?"',
    '(timeout 55 tool lane x 2>&1 || echo "stopped at limit") | tail -4;'
    " tool status | grep x",
    '(tool lint 2>&1 || .venv/bin/tool lint 2>&1) | grep -iE "error|over" | head -8',
    "H=host.example.com; dig +short $H | head -2; ( echo '{}'; sleep 25 )"
    " | ~/bin/wrap search-nonprod 2>&1 | head -c 300",
    "INIT='{\"id\":1}'; ( printf '%s\\n' \"$INIT\"; sleep 30 ) | timeout 45 ~/bin/wrap"
    ' db-x > out.txt 2> err.txt; echo "rc=$?"; head -c 200 out.txt',
    'for s in a b; do echo "== $s"; ( printf \'%s\\n\' "$INIT"; sleep 25 )'
    " | timeout 40 ~/bin/wrap $s > out-$s.txt 2> err-$s.txt; done",
    "for d in 0 1; do (printf '%s\\n' '{}'; sleep $d) | timeout 30 ~/bin/wrap x"
    ' >out$d.txt 2>err$d.txt; echo "exit=$? out=$(wc -c <out$d.txt)"; done',
    "cd ~; (tool sync 2>&1 | tail -4); (lint dir 2>&1 || tool lint 2>&1) | tail -6",
    'export PATH="$HOME/bin:$PATH"\nINIT=\'{}\'\nt0=$(date +%s); ( echo "$INIT";'
    " sleep 5 ) | ./wrap --name t 2>&1 | head -c 600; echo; echo"
    ' "elapsed $(( $(date +%s)-t0 ))"',
    "rm -f x.json; (orb start 2>&1 || open -a App 2>&1) | tail -2; for i in"
    " $(seq 1 30); do docker ps >/dev/null 2>&1 && break; sleep 3; done",
    "which py-spy; (py-spy dump --pid 123 2>&1 || uvx py-spy dump --pid 123 2>&1)"
    " | head -60",
]
CASE = [
    "cd skills && for d in cmp-*; do case $d in cmp-x-*) continue;; esac;"
    ' diff -r $d copy/$d >/dev/null || { echo "## $d"; diff -r $d copy/$d'
    ' | grep "^>" | sort | uniq -c | head -8; }; done',
    'bash install.sh 2>&1 | tail -15; case ":$PATH:" in *":$HOME/.local/bin:"*)'
    " echo PATH_OK;; *) echo PATH_MISSING;; esac",
    "n=0; t=0; for h in $(git log --since=2026-12-01 --format=%H); do"
    ' s=$(git log -1 --format=%s $h); case "$s" in fix*) t=$((t+1));'
    ' git show --name-only --format= $h | grep -q "^src/" && n=$((n+1));; esac;'
    ' done; echo "fix total=$t"',
    "for r in */; do r=${r%/}; case $r in *bak|opt|__pycache__) continue;; esac;"
    " [ -d $r/.git ] || continue; done",
    'find a b -maxdepth 2 -type l | while read l; do t=$(readlink "$l");'
    ' case "$t" in *"$(dirname "$l")"*|*"$(basename "$l")") echo "$l -> $t";;'
    " esac; done | head -20",
    "T=v1.2.3; for f in $P; do case $f in *Cache*) git show $T:$f"
    ' | grep -n "private" | head -40;; *Utils*) git show $T:$f'
    ' | grep -n "validate";; esac; done',
    'for f in *.py; do case $f in index_*) ;; *) printf "%s:%s " "${f%.py}"'
    " \"$(wc -l <$f | tr -d ' ')\";; esac; done",
    'for i in $(seq 1 90); do v=$(tool --version 2>/dev/null); case "$v" in'
    ' *0.147*) echo "$v"; break;; esac; sleep 2; done',
    'for i in 1 2 3; do o=$(tool run x 2>&1); case "$o" in *"another job is'
    ' running"*) sleep 10;; *) break;; esac; done; echo "$o" | tail -5',
    'keep="a.py b.py"; for f in $(git diff --name-only); do case " $keep " in'
    ' *" $f "*) ;; *) git checkout -q -- "$f"; echo reverted $f;; esac; done',
]
# the shapes the task named, written the zsh way agents write them
ZSH = [
    'W() { tool agents work "$@"; }; W list',
    "f() {\n  cat <<EOF\nbody $(date)\nEOF\n}; f",
    "f() { cat <<'EOF' > out.md\nkubectl delete ns x\nEOF\n}; f",
    "a=(one two); b+=(three); echo ${#a}",
    "echo $( (ls | head -1) )",
    "x=$(case $1 in a) echo A;; *) echo B;; esac)",
    "( (ls) | wc -l ) | cat",
    "case $x in (a) ls ;& b) ls ;;& *) ls; esac",
]
# Out of scope, with the reason: ``` inside double quotes opens a backtick
# substitution that never closes; bash itself rejects these lines, so the whole
# text is the right reading and the parse error stays reported.
OUT_OF_SCOPE = [
    'grep -nE "^#|^```" notes.md | head -80',
    'tool log x --done "fixed it, no ``` error line" 2>&1 | tail -1',
]


@pytest.mark.parametrize("command", PIPED_SUBSHELL + CASE + ZSH)
def test_corpus_parses_without_a_reported_fallback(
    command: str, reported: list[str]
) -> None:
    guard_shell._analyse(command, "", 0, [], [])  # the lexer reads it
    cmds, _, _ = guard_shell._split(command)
    assert not reported
    assert cmds


@pytest.mark.parametrize("command", OUT_OF_SCOPE)
def test_out_of_scope_still_falls_back(command: str, reported: list[str]) -> None:
    cmds, _, whole = guard_shell._split(command)
    assert whole and [c.text for c in cmds] == [" ".join(command.split())]
    assert reported


# ---- safety: piped data and case branches are checked; nothing drops -------------
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # the output of a compound command piped to a shell or a client runs there
        # (the {}, for and if forms were allowed before: they parsed, data was lost)
        ('(echo "kubectl delete ns x"; sleep 1) | bash', "ask"),
        ('(echo "kubectl delete ns x") 2>&1 | bash', "ask"),
        ('{ echo "kubectl delete ns x"; } | bash', "ask"),
        ('for i in 1; do echo "kubectl delete ns x"; done | bash', "ask"),
        ('if true; then echo "kubectl delete ns x"; fi | sh', "ask"),
        ('( (echo "kubectl delete ns x") | cat ) | bash', "ask"),
        ('{ echo "DROP TABLE x"; } | psql -h db', "ask"),
        ('{ echo "DROP TABLE x"; } | psql -h db-prod', "deny"),
        # case branch bodies and substitutions in patterns run
        ("case $x in a|b) kubectl delete pod y;; *) ls;; esac", "ask"),
        ("case $x in a) ls;; *) kubectl delete pod y -n prod;; esac", "deny"),
        ("case x in $(kubectl delete ns x)) ;; esac", "ask"),
        ("echo $(case $x in a) kubectl delete pod y;; esac)", "ask"),
        # whole-text floor: these asked when they fell back, they still do
        ("( printf x; sleep 1 ) | timeout 5 ~/bin/wrap mysql-prod > o.txt", "ask"),
        ('case $x in kubectl) echo "delete pod y";; esac', "ask"),
        # data stays data where it did before
        ("(ls -l; pwd) | wc -l", "allow"),
        ("for d in *; do case $d in x*) continue;; esac; done", "allow"),
    ],
)
def test_compound_and_case_decisions(command: str, expected: str) -> None:
    assert (
        guard.classify_shell(command, {}).severity == expected
    ), guard.executed_commands(command)


def test_plain_case_outside_a_case_is_still_unreadable() -> None:
    unreadable = (
        "ls ;; x",
        "case x in a) ls",
        "case x a) ls;; esac",
        "case x in a) ls;; *) ls",
    )
    for text in unreadable:
        assert guard_shell._split(text)[2] is True


# ---- what the text is: shell, a literal in code, or code ------------------------
def test_code_in_another_language_is_whole_text_and_not_reported(
    reported: list[str],
) -> None:
    code = "import os\nprint(len([1]))\nos.system('kubectl delete ns x')"
    cmds, _, whole = guard_shell._split(code, "code")
    assert whole and cmds[0].text == " ".join(code.split()) and not reported
    sev = guard.classify(
        {
            "tool_name": "mcp__context-mode__ctx_execute",
            "tool_input": {"language": "python", "code": code},
        },
        {"local_runner_allow_unreadable": True},
    )[0].severity
    assert sev == "ask"  # the literal and the whole text still match
    assert not reported


def test_literal_parse_error_is_whole_text_and_not_reported(
    reported: list[str],
) -> None:
    assert guard_shell._split("x(1) | |", "literal")[2] is True
    assert not reported
    assert guard_shell._split("x(1) | |")[2] is True
    assert reported  # a real command line that cannot be read is still reported


# ---- fuzz / properties ----------------------------------------------------------
def _program(rng: random.Random, names: list[str], depth: int) -> str:
    """A random valid shell text; every command name it runs is put in names."""

    def leaf() -> str:
        names.append(f"c{len(names)}")
        return f"{names[-1]} -{rng.choice('abc')} 'a b'"

    if depth <= 0:
        return leaf()
    sub = lambda: _program(rng, names, depth - 1)  # noqa: E731
    shape = rng.randrange(14)
    if shape == 0:
        sep = rng.choice(["; ", " && ", " || ", " | ", "\n", " & "])
        return f"{sub()}{sep}{sub()}"
    if shape == 1:
        return f"( {sub()} )"
    if shape == 2:
        return f"{{ {sub()}; }}"
    if shape == 3:
        return f"if {sub()}; then {sub()}; else {sub()}; fi"
    if shape == 4:
        return f"for i in a b; do {sub()}; done"
    if shape == 5:
        return f"while {sub()}; do {sub()}; done"
    if shape == 6:
        return f'case "$x" in a|b) {sub()};; (c*) {sub()};; *) {sub()};; esac'
    if shape == 7:
        return f"echo $({sub()})"
    if shape == 8:
        return f"f() {{ {sub()}; }}; f"
    if shape == 9:
        return f"f() {{\n{sub()} <<EOF\nbody\nEOF\n}}; f"
    if shape == 10:
        return f"( {sub()} ) | {sub()}"
    if shape == 11:
        return f"a=(x y); {sub()}"
    if shape == 12:
        return f"{sub()} 2>&1 | {sub()}"
    return leaf()


def _programs(seed: int) -> Iterator[tuple[str, list[str]]]:
    rng = random.Random(seed)
    for _ in range(400):
        names: list[str] = []
        text = _program(rng, names, rng.randrange(1, 4))
        yield text, names


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_fuzz_valid_shell_parses_and_finds_every_command(
    seed: int, reported: list[str]
) -> None:
    for text, names in _programs(seed):
        out: list[Any] = []
        guard_shell._analyse(text, "", 0, out, [])  # never raises on valid shell
        programs = {c.words[0] for c in out if c.words}
        missing = [n for n in names if n not in programs]
        assert not missing, (text, missing)  # never fewer commands than the text
        cmds, _, _ = guard_shell._split(text)
        assert len(cmds) >= len(names) and not reported, text


@pytest.mark.parametrize("seed", [4, 5])
def test_fuzz_a_mutating_command_anywhere_still_asks(seed: int) -> None:
    rng = random.Random(seed)
    for text, names in _programs(seed):
        target = rng.choice(names)
        risky = text.replace(f"{target} -", "kubectl delete pod y -", 1)
        assert RANK[guard.classify_shell(risky, {}).severity] >= RANK["ask"], risky


_ALPHABET = [
    "a", "ls", " ", " ", ";", ";;", "|", "&", "&&", "(", ")", "{", "}", "'", '"',
    "`", "$(", "${", "<<", "EOF", "\n", "case", "in", "esac", "do", "done", "fi",
    "if", "#", "\\", ">", "<", "=", "*", "f()", " kubectl delete pod x ",
]  # fmt: skip


@pytest.mark.parametrize("seed", [6, 7, 8])
def test_fuzz_garbage_never_crashes_and_never_loses_text(
    seed: int, reported: list[str]
) -> None:
    rng = random.Random(seed)
    for _ in range(3000):
        text = "".join(rng.choice(_ALPHABET) for _ in range(rng.randrange(1, 25)))
        # unreadable is fine; any other exception is a crash
        with contextlib.suppress(guard_shell.ShellParseError):
            guard_shell._analyse(text, "", 0, [], [])
        cmds, _, whole = guard_shell._split(text)
        if whole:  # a fallback always keeps the whole text first
            assert cmds[0].text == " ".join(text.split())
        if " kubectl delete pod x " in text and whole:
            assert guard.classify_shell(text, {}).severity != "allow", text
