# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (regex rule tables read better unwrapped)
"""Shell parsing for the guard: a small lexer, command splitting through wrappers,
subshells and scripts, and the analysed commands a shell line runs.

Split out of :mod:`workgraph.agents.guard` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


class ShellParseError(ValueError):
    """The command is not plain enough to split; callers fall back to whole text."""


_SUB = "$(...)"  # placeholder for a substitution inside a word (its body is split separately)


_MAX_DEPTH = 8


_REDIR_RE = re.compile(r"<<<|<<-|<<|<>|<&|>>|>&|>\||<|>")


_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")


_NEEDS_QUOTE_RE = re.compile(r"[\s;&|<>()'\"\\#`]")


_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})


_KEYWORDS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"}
)


# ``name()`` before a function body; ``name=`` / ``name+=`` before an array list
_FUNC_NAME_RE = re.compile(r"[A-Za-z_][\w.:-]*\Z")
_ARRAY_RE = re.compile(r"[A-Za-z_]\w*\+?=\Z")
_DEFINES_RE = re.compile(r"[A-Za-z_][\w.:-]*\(\)|[A-Za-z_]\w*\+?=\(")
_FUNC_DEF_RE = re.compile(r"(?:^|(?<=[\s;&|(]))([A-Za-z_][\w.:-]*)\(\)")
_ARRAY_DEF_RE = re.compile(r"(?:^|(?<=[\s;&|(]))([A-Za-z_]\w*)\+?=\(")
# "$@", "$*", "$1", "${12}", "${@:1}", "${1:-x}", "${1#x}" ...; an array read:
# $a, ${a}, ${a[@]}, ${a[@]:1}, ${a[*]/x/y}, ${!a[@]}
_POSITIONAL_RE = re.compile(
    r"\$(?:[@*1-9]|\{!?(?:[@*]|[1-9]\d*)(?:[^\w}].*)?\})\Z", re.S
)
_ARRAY_REF_RE = re.compile(
    r"\$(?:([A-Za-z_]\w*)|\{!?([A-Za-z_]\w*)(?:\[[^]]*\])?(?:[^\w}\[].*)?\})\Z", re.S
)
# only a whole-list read is spliced exactly: $@, $*, ${@}, ${*}, ${a[@]}, ${a[*]}
_EXACT_REF_RE = re.compile(r"\$(?:[@*]|\{[@*]\}|\{[A-Za-z_]\w*\[[@*]\]\})\Z")
# words that can move or reset the positional parameters (shift, set a b,
# set -- a, eval, source): with any of them no positional read is exact
_MOVES_ARGS = frozenset({"shift", "set", "eval", "source", "."})


_ECHO = frozenset({"echo", "printf"})


_GREP_VALUE_OPTS = {
    "grep": {"-A", "-B", "-C", "-m", "-f", "-d", "-D"},
    "rg": {
        "-A",
        "-B",
        "-C",
        "-m",
        "-g",
        "-t",
        "-T",
        "-j",
        "-M",
        "-E",
        "-f",
        "--glob",
        "--iglob",
        "--type",
        "--type-not",
        "--max-count",
        "--context",
        "--after-context",
        "--before-context",
        "--threads",
        "--max-columns",
        "--encoding",
        "--file",
        "--sort",
        "--sortr",
    },
    "ag": {"-A", "-B", "-C", "-m", "-G", "-g", "--ignore"},
}


_MESSAGE_OPTS = frozenset(
    {
        "-m",
        "--message",
        "--body",
        "--title",
        "--description",
        "--notes",
        "--grep",
        "-S",
        "-G",
    }
)


# Programs whose stdin is text and whose output is that text: data passes through.
_DATA_PROGRAMS = frozenset(
    {
        "cat",
        "tee",
        "echo",
        "printf",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ag",
        "ack",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
        "less",
        "more",
        "jq",
        "yq",
        "cut",
        "tr",
        "base64",
        "sed",
        "column",
        "fold",
        "nl",
        "diff",
        "pbcopy",
        "xxd",
        "true",
        ":",
        "fmt",
        "rev",
        "tac",
        "paste",
        "shasum",
        "md5",
        "read",
    }
)


# Wrappers that run the next word as the program: {name: options that take a value}.
_WRAPPERS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "-R", "-T"}
    ),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "-C", "-P"}),
    "nohup": frozenset(),
    "time": frozenset(),
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset({"-a"}),
    "nice": frozenset({"-n"}),
    "caffeinate": frozenset({"-t", "-w"}),
    "unbuffer": frozenset(),
    "stdbuf": frozenset(),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "gtimeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "xargs": frozenset({"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "-J", "-R"}),
}


_WRAPPER_POSITIONALS = {"timeout": 1, "gtimeout": 1}  # the duration


_SSH_VALUE_OPTS = frozenset(
    {
        "-p",
        "-i",
        "-l",
        "-o",
        "-F",
        "-J",
        "-L",
        "-R",
        "-D",
        "-b",
        "-c",
        "-E",
        "-e",
        "-I",
        "-m",
        "-O",
        "-Q",
        "-S",
        "-W",
        "-w",
        "-B",
    }
)


_SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})


@dataclass
class _Seg:
    """One simple command as the lexer saw it."""

    words: list[str] = field(default_factory=list)
    redirs: list[tuple[str, str]] = field(default_factory=list)
    stdin: list[str] = field(default_factory=list)  # heredoc bodies and here-strings
    subs: list[str] = field(default_factory=list)  # $(...), `...`, <(...) bodies
    piped: bool = False  # stdout goes to the next segment

    def empty(self) -> bool:
        return not (self.words or self.redirs or self.stdin or self.subs)


class _Lexer:
    """A small POSIX-shell lexer: quotes, escapes, operators, substitutions, heredocs."""

    def __init__(self, text: str, start: int = 0) -> None:
        self.s = text
        self.i = start

    def parse(self, in_sub: bool = False) -> list[_Seg]:
        s, n = self.s, len(self.s)
        segs: list[_Seg] = []
        cur = _Seg()
        word: list[str] = []
        started = quoted = False
        target: str | None = None  # redirection operator waiting for its word
        pending: list[tuple[str, bool, bool, _Seg]] = (
            []
        )  # delimiter, strip tabs, quoted, owner
        depth = 0

        def finish_word() -> None:
            nonlocal word, started, quoted, target
            if not started:
                return
            text = "".join(word)
            if target is None:
                cur.words.append(text)
            elif target in ("<<", "<<-"):
                pending.append((text, target == "<<-", quoted, cur))
            elif target == "<<<":
                cur.stdin.append(text)
            else:
                cur.redirs.append((target, text))
            word, started, quoted, target = [], False, False, None

        def end_seg(piped: bool = False) -> None:
            nonlocal cur
            finish_word()
            if target is not None:
                raise ShellParseError("redirection without a target")
            if cur.empty():
                if piped:
                    raise ShellParseError("empty pipeline stage")
                return
            cur.piped = piped
            segs.append(cur)
            cur = _Seg()

        while self.i < n:
            c = s[self.i]
            nxt = s[self.i + 1] if self.i + 1 < n else ""
            if c == "\\":
                if nxt != "\n":
                    word.append(nxt)
                    started = True
                self.i += 2
            elif c == "$" and nxt == "'":  # $'...': backslash escapes inside
                word.append(self._ansi_c())
                started = quoted = True
            elif c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ShellParseError("unterminated single quote")
                word.append(s[self.i + 1 : j])
                started = quoted = True
                self.i = j + 1
            elif c == '"':
                self.i += 1
                word.append(self._dquote(cur.subs))
                started = quoted = True
            elif c == "`":
                cur.subs.append(self._backtick())
                word.append(_SUB)
                started = True
            elif c == "$" and nxt == "(":
                cur.subs.append(self._paren(self.i + 2))
                word.append(_SUB)
                started = True
            elif c == "$" and nxt == "{":
                j = s.find("}", self.i)
                if j < 0:
                    raise ShellParseError("unterminated ${")
                word.append(s[self.i : j + 1])
                started = True
                self.i = j + 1
            elif c in "<>" and nxt == "(":  # process substitution
                cur.subs.append(self._paren(self.i + 2))
                word.append(_SUB)
                started = True
            elif c == "#" and not started:
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif c in " \t\r":
                finish_word()
                self.i += 1
            elif c == "\n":
                end_seg()
                self.i += 1
                if pending:
                    self._heredocs(pending)
                    pending.clear()
            elif c == ";":
                if nxt == ";":
                    raise ShellParseError("case statement")
                end_seg()
                self.i += 1
            elif c == "&":
                if nxt == ">":
                    finish_word()
                    if target is not None:
                        raise ShellParseError("double redirection")
                    target = "&>>" if s.startswith("&>>", self.i) else "&>"
                    self.i += len(target)
                else:
                    end_seg()
                    self.i += 2 if nxt == "&" else 1
            elif c == "|":
                end_seg(piped=nxt != "|")
                self.i += 2 if nxt in "|&" and nxt else 1
            elif c == "(":
                text = "".join(word)
                if started and not quoted and nxt == ")" and _FUNC_NAME_RE.match(text):
                    # ``name() { body; }``: the body's commands are read as
                    # commands; the name is not one (zsh ``W() {...}``)
                    word, started = [], False
                    self.i += 2
                    continue
                if started and not (not quoted and _ARRAY_RE.match(text)):
                    raise ShellParseError("function or array syntax")
                # ``name=(a b)``: the assignment stays a word; the list is read
                # like a subshell, so a command kept in an array is still checked
                end_seg()
                depth += 1
                self.i += 1
            elif c == ")":
                end_seg()
                self.i += 1
                if depth:
                    depth -= 1
                elif in_sub:
                    if pending:
                        raise ShellParseError("heredoc not closed")
                    return segs
                else:
                    raise ShellParseError("unbalanced )")
            elif c in "<>":
                if started and not quoted and word and "".join(word).isdigit():
                    word, started = [], False  # a file-descriptor prefix: 2>
                else:
                    finish_word()
                if target is not None:
                    raise ShellParseError("double redirection")
                match = _REDIR_RE.match(s, self.i)
                assert match is not None
                target = match.group(0)
                self.i = match.end()
            else:
                word.append(c)
                started = True
                self.i += 1
        end_seg()
        if in_sub or depth or pending:
            raise ShellParseError("unterminated substitution, subshell or heredoc")
        return segs

    def _dquote(self, subs: list[str]) -> str:
        s, n = self.s, len(self.s)
        out: list[str] = []
        while self.i < n:
            c = s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\" and self.i + 1 < n and s[self.i + 1] in '$`"\\\n':
                if s[self.i + 1] != "\n":
                    out.append(s[self.i + 1])
                self.i += 2
            elif c == "`":
                subs.append(self._backtick())
                out.append(_SUB)
            elif s.startswith("$(", self.i):
                subs.append(self._paren(self.i + 2))
                out.append(_SUB)
            else:
                out.append(c)
                self.i += 1
        raise ShellParseError("unterminated double quote")

    def _ansi_c(self) -> str:
        """``$'...'`` from its ``$``: the text, a backslash keeps the next character."""
        s, j, out = self.s, self.i + 2, []
        while j < len(s):
            if s[j] == "\\" and j + 1 < len(s):
                out.append(s[j : j + 2])
                j += 2
            elif s[j] == "'":
                self.i = j + 1
                return "".join(out)
            else:
                out.append(s[j])
                j += 1
        raise ShellParseError("unterminated $' quote")

    def _backtick(self) -> str:
        s, j, out = self.s, self.i + 1, []
        while j < len(s):
            if s[j] == "\\" and j + 1 < len(s):
                out.append(s[j + 1] if s[j + 1] in "`\\$" else s[j : j + 2])
                j += 2
            elif s[j] == "`":
                self.i = j + 1
                return "".join(out)
            else:
                out.append(s[j])
                j += 1
        raise ShellParseError("unterminated backtick")

    def _paren(self, start: int) -> str:
        inner = _Lexer(self.s, start)
        inner.parse(in_sub=True)
        self.i = inner.i
        return self.s[start : inner.i - 1]

    def _heredocs(self, pending: list[tuple[str, bool, bool, _Seg]]) -> None:
        s, n = self.s, len(self.s)
        for delim, strip, quoted, owner in pending:
            lines: list[str] = []
            while True:
                if self.i >= n:
                    raise ShellParseError("heredoc not closed")
                j = s.find("\n", self.i)
                end = n if j < 0 else j
                line = s[self.i : end]
                self.i = n if j < 0 else j + 1
                if strip:
                    line = line.lstrip("\t")
                if line == delim:
                    break
                lines.append(line)
            body = "\n".join(lines)
            owner.stdin.append(body)
            if not quoted:  # <<EOF (unquoted) still runs $(...) and `...`
                owner.subs.extend(_expansions(body))


def _expansions(text: str) -> list[str]:
    """Bodies of ``$(...)`` and backtick substitutions in expanding text."""
    lx, out = _Lexer(text), []
    while lx.i < len(text):
        if text[lx.i] == "\\":
            lx.i += 2
        elif text[lx.i] == "`":
            out.append(lx._backtick())
        elif text.startswith("$(", lx.i):
            out.append(lx._paren(lx.i + 2))
        else:
            lx.i += 1
    return out


@dataclass
class _Cmd:
    """A command that will run: its words with data removed, and its text."""

    words: list[str]
    text: str
    context: str = ""  # wrappers and outer commands (sudo, ssh host, bash -c)
    unresolved: bool = False  # function/array text left a ``$`` word unexpanded
    dynamic_program: bool = False  # ...and that word is the command word itself

    def runs_any(self, programs: frozenset[str]) -> bool:
        return any(_base(w) in programs for w in self.words)


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1].lower()


def _q(word: str) -> str:
    if not word or _NEEDS_QUOTE_RE.search(word):
        return "'" + word.replace("'", "'\\''") + "'"
    return word


def _join(words: list[str]) -> str:
    return " ".join(_q(w) for w in words)


def _unwrap(words: list[str], assigns: list[str]) -> tuple[list[str], list[str]]:
    wrapper: list[str] = []
    while words and _base(words[0]) in _WRAPPERS:
        name = _base(words[0])
        opts = _WRAPPERS[name]
        wrapper.append(words.pop(0))
        while words:
            w = words[0]
            if w == "--":
                wrapper.append(words.pop(0))
                break
            if name == "env" and _ASSIGN_RE.match(w):
                assigns.append(words.pop(0))
                wrapper.append(assigns[-1])
            elif name == "env" and w in ("-S", "--split-string") and len(words) > 1:
                wrapper.append(words.pop(0))
                words[:1] = words[0].split()
            elif w.startswith("-") and len(w) > 1:
                wrapper.append(words.pop(0))
                if w in opts and words:
                    wrapper.append(words.pop(0))
            else:
                break
        for _ in range(_WRAPPER_POSITIONALS.get(name, 0)):
            if words:
                wrapper.append(words.pop(0))
        while words and _ASSIGN_RE.match(words[0]):
            assigns.append(words.pop(0))
    return wrapper, words


def _shell_script(words: list[str]) -> str | None:
    """The script of ``bash [-opts] -c SCRIPT``, or None when there is no -c."""
    i = 1
    while i < len(words):
        w = words[i]
        if w in _SHELL_VALUE_OPTS:
            i += 2
            continue
        if w.startswith("-") and not w.startswith("--") and "c" in w[1:]:
            return words[i + 1] if i + 1 < len(words) else None
        if not (w.startswith("-") or w.startswith("+")):
            return None  # a script file
        i += 1
    return None


def _ssh_remote(words: list[str]) -> tuple[int, str]:
    """``(index after host, remote command)`` for ``ssh [opts] host [cmd...]``."""
    i = 1
    while i < len(words):
        w = words[i]
        if w.startswith("-") and len(w) > 1:
            i += 2 if w in _SSH_VALUE_OPTS else 1
            continue
        return i + 1, " ".join(words[i + 1 :])
    return len(words), ""


def _drop_grep_pattern(words: list[str], value_opts: set[str]) -> list[str]:
    out, have_e, dropped, i = [words[0]], False, False, 1
    while i < len(words):
        w = words[i]
        if w in ("-e", "--regexp"):
            have_e, i = True, i + 2
        elif w.startswith("--regexp=") or (w.startswith("-e") and len(w) > 2):
            have_e, i = True, i + 1
        elif w.startswith("-") and len(w) > 1 and w != "--":
            out.append(w)
            if w in value_opts and i + 1 < len(words):
                out.append(words[i + 1])
                i += 1
            i += 1
        elif w == "--":
            i += 1
        elif not have_e and not dropped:
            dropped, i = True, i + 1
        else:
            out.append(w)
            i += 1
    return out


def _drop_messages(words: list[str]) -> list[str]:
    if len(words) > 1 and words[1] == "grep":  # git grep PATTERN
        return words[:1] + _drop_grep_pattern(words[1:], _GREP_VALUE_OPTS["grep"])
    out, i = [], 0
    git = _base(words[0]) == "git"
    while i < len(words):
        w = words[i]
        if w in _MESSAGE_OPTS:
            i += 2
        elif w.startswith("--") and w.split("=", 1)[0] in _MESSAGE_OPTS:
            i += 1
        elif git and re.fullmatch(r"-[a-zA-Z]+m", w):  # git commit -am MSG
            out.append(w[:-1])
            i += 2
        else:
            out.append(w)
            i += 1
    return out


def _analyse(
    text: str, context: str, depth: int, out: list[_Cmd], assigns: list[str]
) -> None:
    if depth > _MAX_DEPTH:
        raise ShellParseError("nested too deep")

    def again(script: str, ctx: str) -> None:
        _analyse(script, ctx.strip(), depth + 1, out, assigns)

    carry: list[str] = []  # data piped from the previous stage
    for seg in _Lexer(text).parse():
        for sub in seg.subs:
            again(sub, context)
        stdin, carry = carry + seg.stdin, []
        words = list(seg.words)
        while words and (words[0] in _KEYWORDS or _ASSIGN_RE.match(words[0])):
            word = words.pop(0)
            if word not in _KEYWORDS:
                assigns.append(word)
        wrapper, words = _unwrap(words, assigns)
        ctx = " ".join([context, *wrapper]).strip()
        prog = _base(words[0]) if words else ""
        shown, output, runs_stdin = list(words), [], False
        if prog in _SHELLS:
            script = _shell_script(words)
            if script is None:
                runs_stdin = True
            else:
                again(script, f"{ctx} {prog}")
                shown = words[: words.index(script)]
        elif prog == "eval":
            again(" ".join(words[1:]), f"{ctx} eval")
            shown = words[:1]
        elif prog == "ssh":
            cut, remote = _ssh_remote(words)
            if remote:
                again(remote, f"{ctx} {_join(words[:cut])}")
            shown, runs_stdin = words[:cut], True
        elif prog == "watch":
            i = 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in ("-n", "--interval") else 1
            again(" ".join(words[i:]), f"{ctx} watch")
            shown = words[:i]
        elif prog == "find":
            for i, w in enumerate(words):
                if w in ("-exec", "-execdir", "-ok", "-okdir"):
                    j = i + 1
                    while j < len(words) and words[j] not in (";", "+"):
                        j += 1
                    again(_join(words[i + 1 : j]), f"{ctx} find")
        elif prog in _ECHO:
            output, shown = [" ".join(words[1:])], words[:1]
        elif prog in _GREP_VALUE_OPTS:
            shown = _drop_grep_pattern(words, _GREP_VALUE_OPTS[prog])
        elif prog in ("git", "gh", "glab"):
            shown = _drop_messages(words)
        extra: list[str] = []
        if runs_stdin:
            for body in stdin:
                again(body, f"{ctx} {prog}")
        elif not words or prog in _DATA_PROGRAMS:
            output = stdin + output
        else:
            extra = stdin  # SQL into psql, a manifest into kubectl apply -f -
        if seg.piped:
            carry = output
        if words or seg.redirs:
            parts = [_join(shown), *extra]
            parts += [f"{op} {_q(dest)}" for op, dest in seg.redirs]
            out.append(_Cmd(shown, " ".join(p for p in parts if p), ctx))


# Shapes the splitter does not model. Splitting may only remove matches on text
# that is provably data; when a command could run code the splitter cannot see,
# the guard matches the whole text, exactly as before B1.
_UNMODELLED_RE = re.compile(
    # ${...} with a command substitution inside it
    r"\$\{[^}]*(?:\$\(|`)"
    # interpreters and indirect executors: they may run any text they are given
    r"|(?:^|[\s;&|(`'\"])(?:\S*/)?(?:python[0-9.]*|node|perl|ruby|awk|gawk|mawk"
    r"|osascript|make|php|lua|deno|bun|npx|source|xargs)(?=[\s;&|)'\"]|$)"
    # ". file" (source)
    r"|(?:^|[;&|(]\s*)\.\s+\S",
    re.I,
)


# A file written and then run on the same line (write-then-execute).
_WRITES_RE = re.compile(r"(?:^|[^<>&0-9])>{1,2}\s*\S|\btee\b|<<", re.I)


_RUNS_FILE_RE = re.compile(
    r"\bchmod\s+[^;&|]*\+?x\b|(?:^|[\s;&|(])\./\S"
    r"|(?:^|[\s;&|(])(?:\S*/)?(?:ba|z|da|k)?sh\s+(?!-)[^\s;&|]+",
    re.I,
)


def _unmodelled(command: str) -> bool:
    if _UNMODELLED_RE.search(command):
        return True
    return bool(_WRITES_RE.search(command) and _RUNS_FILE_RE.search(command))


def _expanded(command: str, cmds: list[_Cmd]) -> list[_Cmd]:
    """Commands with function arguments and array items put back in.

    Whole-text matching needs the program and its verb side by side; a function
    (``f() { prog "$@"; }; f verb``) or an array (``a=(verb); prog "${a[@]}"``)
    keeps them apart. Each ``"$@"``/``"$1"`` word gets the arguments of every
    call of a defined function, and each array read gets all the array's items
    (a slice keeps them all). Extra commands only: nothing is lowered.
    """
    funcs = set(_FUNC_DEF_RE.findall(command))
    arrays: dict[str, list[str]] = {}
    for m in _ARRAY_DEF_RE.finditer(command):
        try:
            segs = _Lexer(command, m.end()).parse(in_sub=True)
        except ShellParseError:
            continue
        arrays.setdefault(m.group(1), []).extend(w for s in segs for w in s.words)
    calls = [c.words[1:] for c in cmds if c.words and c.words[0] in funcs]
    shifts = any(_base(w) in _MOVES_ARGS for c in cmds for w in c.words)
    out: list[_Cmd] = []
    for cmd in cmds:
        words: list[str] = []
        for w in cmd.words:
            ref = _ARRAY_REF_RE.match(w)
            name = (ref.group(1) or ref.group(2)) if ref else ""
            words.extend(arrays.get(name, [w]))
        # ${1#x}, $2, ${a[@]/x/y}, $a after shift... the splice is only a guess
        inexact = [_inexact(w, shifts) for w in cmd.words]
        variants = [words] if words != cmd.words or _unresolved(words) else []
        if any(_POSITIONAL_RE.match(w) for w in words) and calls:
            first = next(i for i, w in enumerate(words) if _POSITIONAL_RE.match(w))
            rest = [w for w in words[first:] if not _POSITIONAL_RE.match(w)]
            variants = [words[:first] + args + rest for args in calls]
        for new in variants:  # a word still expanded: the guard asks (fail closed)
            program = bool(cmd.words) and (inexact[0] or _unresolved(new[:1]))
            unresolved = any(inexact) or _unresolved(new)
            out.append(_Cmd(new, _join(new), cmd.context, unresolved, program))
    return out


def _inexact(word: str, shifts: bool) -> bool:
    """A positional, array or variable read the splice may not get right."""
    if _POSITIONAL_RE.match(word):
        return shifts or not _EXACT_REF_RE.match(word)
    return bool(_ARRAY_REF_RE.match(word)) and not _EXACT_REF_RE.match(word)


def _unresolved(words: list[str]) -> bool:
    """A word still holds a ``$`` expansion (a ``$(...)`` body is split apart)."""
    return any("$" in w.replace(_SUB, "") for w in words)


def _split(command: str) -> tuple[list[_Cmd], list[str], bool]:
    """``(commands, variable assignments, fell back to whole text)``."""
    out: list[_Cmd] = []
    assigns: list[str] = []
    if _unmodelled(command):
        text = " ".join(command.split())
        return [_Cmd(text.split(), text)], [], True
    try:
        _analyse(command, "", 0, out, assigns)
        if _DEFINES_RE.search(command) and any(
            "$" in w or "`" in w for c in out for w in c.words
        ):
            # a function or array can run a command its text only names as
            # data (``f() { "$@"; }; f prog args``): match the whole text, as
            # before these shapes were parsed
            text = " ".join(command.split())
            return [_Cmd(text.split(), text), *_expanded(command, out)], [], True
        return out, assigns, False
    except Exception:  # unreadable shell: match the whole text, as before B1
        from workgraph import report  # lazy: the guard's hot path stays light

        report.exception("guard", "_split", handled=report.Handled.HOOK_MUST_NOT_BLOCK)
        text = " ".join(command.split())
        return [_Cmd(text.split(), text)], [], True
