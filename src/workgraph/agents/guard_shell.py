# SPDX-License-Identifier: Apache-2.0

"""Shell parsing for the guard: a small lexer, command splitting through wrappers,
subshells and scripts, and the analysed commands a shell line runs.

Split out of :mod:`workgraph.agents.guard` (ADR-0105), which imports these
names back, so its old names keep working."""

from __future__ import annotations

import re
from dataclasses import dataclass

from workgraph.agents.guard_lexer import _ARRAY_RE as _ARRAY_RE
from workgraph.agents.guard_lexer import _CLOSERS as _CLOSERS
from workgraph.agents.guard_lexer import _FUNC_NAME_RE as _FUNC_NAME_RE
from workgraph.agents.guard_lexer import _KEYWORDS as _KEYWORDS
from workgraph.agents.guard_lexer import _OPENERS as _OPENERS
from workgraph.agents.guard_lexer import _REDIR_RE as _REDIR_RE
from workgraph.agents.guard_lexer import _SUB as _SUB
from workgraph.agents.guard_lexer import _WORD_END as _WORD_END
from workgraph.agents.guard_lexer import ShellParseError as ShellParseError
from workgraph.agents.guard_lexer import _expansions as _expansions
from workgraph.agents.guard_lexer import _Lexer as _Lexer
from workgraph.agents.guard_lexer import _Seg as _Seg

_MAX_DEPTH = 8


_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")


_NEEDS_QUOTE_RE = re.compile(r"[\s;&|<>()'\"\\#`]")


_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})


# A function or array definition: a whole word, not ``r.text()`` or ``a=(`` in
# JavaScript or Python quoted as an argument (``$B js "fetch(u).then(r=>r.text())"``
# made every ``$B`` an unexpanded function word, 2026-12-25). A quote may
# precede it: ``bash -c 'f() { ...; }; f x'`` still counts.
_DEFINES_RE = re.compile(
    r"(?:^|(?<=[\s;&|('\"]))(?:[A-Za-z_][\w.:-]*\(\)|[A-Za-z_]\w*\+?=\()"
)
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
class _Cmd:
    """A command that will run: its words with data removed, and its text."""

    words: list[str]
    text: str
    context: str = ""  # wrappers and outer commands (sudo, ssh host, bash -c)
    unresolved: bool = False  # function/array text left a ``$`` word unexpanded
    dynamic_program: bool = False  # ...and that word is the command word itself
    # Whole-text fallback only: the text with interpreter code that cannot
    # start a process taken out. Program rules match this (see inert_code).
    program_text: str | None = None

    def runs_any(self, programs: frozenset[str]) -> bool:
        return any(_base(w) in programs for w in self.words)

    def programs_view(self) -> _Cmd:
        """The command as program rules see it: inert code taken out."""
        if self.program_text is None:
            return self
        return _Cmd(self.program_text.split(), self.program_text, self.context)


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
    text: str,
    context: str,
    depth: int,
    out: list[_Cmd],
    assigns: list[str],
    whole: list[bool] | None = None,
) -> None:
    """Append the commands ``text`` runs to ``out``; ``whole`` gets True when a
    part needs the whole-text floor (see :attr:`_Lexer.whole`)."""
    if depth > _MAX_DEPTH:
        raise ShellParseError("nested too deep")

    def again(script: str, ctx: str) -> None:
        _analyse(script, ctx.strip(), depth + 1, out, assigns, whole)

    carry: list[str] = []  # data piped from the previous stage
    feed: list[str] = []  # output of a compound command piped on as a whole
    lexer = _Lexer(text)
    segs = lexer.parse()
    if lexer.whole and whole is not None:
        whole.append(True)
    for seg in segs:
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
        if seg.feeds:
            feed += output
        if seg.piped:
            carry, feed = (feed if seg.feeds else output), []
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


# _UNMODELLED_RE's shapes, judged on the commands that run (data removed)
# instead of the raw text: "python" in a heredoc written to a file, an echo
# argument or a commit message no longer sends a line to whole-text matching.
_SUB_IN_PARAM_RE = re.compile(r"\$\{[^}]*(?:\$\(|`)")
_INTERPRETER_WORD_RE = re.compile(
    r"python[0-9.]*|node|perl|ruby|awk|gawk|mawk|osascript|make|php|lua|deno"
    r"|bun|npx|xargs",
    re.I,
)


# Programs the shell rules are about (guard_rules.SHELL_RULES programs, kept in
# step by a test). A variable set to one of them (``K="kubectl --context x"``)
# hides it behind ``$K``: such a line is matched as whole text.
_RULE_PROGRAMS = frozenset(
    [
        "rm",
        "git",
        "psql",
        "mysql",
        "mongo",
        "mongosh",
        "redis-cli",
        "sqlcmd",
        "kubectl",
        "helm",
        "oc",
        "aws",
        "az",
        "gcloud",
        "terraform",
        "curl",
        "docker",
        "gh",
        "mvn",
        "npm",
        "pnpm",
        "twine",
        "yarn",
    ]
)


def _names_program(word: str) -> bool:
    """An assigned value names an interpreter or a rule's program."""
    value = word.split("=", 1)[1] if "=" in word else word
    return any(
        _INTERPRETER_WORD_RE.fullmatch(_base(p)) or _base(p) in _RULE_PROGRAMS
        for p in value.split()
    )


def _unmodelled_after(cmds: list[_Cmd], assigns: list[str]) -> bool:
    """A parsed command runs code the splitter cannot see: an interpreter or
    an indirect executor among its words or wrappers, ``source``/``.`` as the
    program, a variable set to an interpreter or a rule's program, or a file
    it may have written run as a program."""
    if any(_names_program(a) for a in assigns):
        return True
    for cmd in cmds:
        words = [*cmd.context.split(), *cmd.words]
        if any(_INTERPRETER_WORD_RE.fullmatch(_base(w)) for w in words):
            return True
        if cmd.words and cmd.words[0] in ("source", "."):
            return True
        declares = cmd.words and cmd.words[0] in ("export", "local", "declare")
        if declares and any(_names_program(w) for w in cmd.words[1:] if "=" in w):
            return True
    texts = " ; ".join(c.text for c in cmds)
    return bool(_WRITES_RE.search(texts) and _RUNS_FILE_RE.search(texts))


# Anything in interpreter code that can start a process, load code by name or
# run text as code. Generous on purpose: a match keeps the code in view.
_SPAWN_RE = re.compile(
    r"subprocess|\bos\s*\.\s*(?:system|popen|exec|spawn|posix_spawn|fork)"
    r"|\bfrom\s+os\s+import\b|\bpty\b|pexpect|plumbum|\bsh\s*\.|ctypes|cffi"
    r"|create_subprocess|child_process|\bexecSync|\bspawnSync|\bexecFile"
    r"|\b(?:system|exec|eval|popen|Popen)\s*\(|\b(?:require|import)\("
    # an attribute that spawns, called or not (f = o.system; f(...)), any os
    # alias, and every way to reach a name by string
    r"|\.\s*(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork\w*)\b"
    r"|\bimport\s+[^\n;]*\bos\s+as\b|\bgetattr\b|\bvars\s*\(|__dict__"
    r"|\bsys\s*\.\s*modules\b|__builtins__|\bglobals\s*\(|\blocals\s*\("
    r"|__import__|importlib|runpy|\bshell\s*=",
)
# {interpreter: options that give the code inline}; the code may also come on
# stdin (a heredoc) when no script or module is named.
_INLINE_CODE: dict[str, frozenset[str]] = {
    "python": frozenset({"-c"}),
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "perl": frozenset({"-e", "-E"}),
    "ruby": frozenset({"-e"}),
}
_PY_FLAGS_RE = re.compile(r"-[bBdEhiIOqsSuvVxPR]+$")
_INTERP_RE = re.compile(r"(python)[0-9.]*|(node|perl|ruby)")
# A line that runs a file or sources one: written code may run, keep it all.
_RUNS_ANY_FILE_RE = re.compile(
    _RUNS_FILE_RE.pattern + r"|(?:^|[\s;&|(])(?:source|\.)\s+\S|\bxargs\b|\beval\b",
    re.I,
)


def _spawns(lang: str, code: str) -> bool:
    """Whether the code may start a process. Only Python is judged, by an
    allow-list over its syntax tree (guard_pycode); the regex is a cheap first
    look. Perl, Ruby and Node have too many ways (backticks, pipes in open,
    dynamic require), so their code always stays in view."""
    if lang != "python" or _SPAWN_RE.search(code):
        return True
    from workgraph.agents.guard_pycode import may_spawn  # lazy: hook hot path

    return may_spawn(code)


def _interpreter_code(
    words: list[str], stdin: list[str]
) -> tuple[str, list[str]] | None:
    """``(language, code)`` an interpreter command runs, or None when it may
    run more (a script file, a module, an unknown option)."""
    m = _INTERP_RE.fullmatch(_base(words[0])) if words else None
    if m is None:
        return None
    lang = m.group(1) or m.group(2)
    inline, i = _INLINE_CODE[lang], 1
    while i < len(words):
        w = words[i]
        if w in inline:
            return (lang, [words[i + 1]]) if i + 1 < len(words) else None
        if w == "-":
            break
        if lang == "python" and w in ("-W", "-X"):
            i += 2
            continue
        if lang == "python" and _PY_FLAGS_RE.match(w):
            i += 1
            continue
        return None  # a script, a module (-m) or an option not known here
    return lang, list(stdin)


def _output_is_data(segs: list[_Seg], k: int) -> bool:
    """Segment ``k``'s output goes nowhere or only through text programs
    (``| tail -5``), never into a shell or another program that may run it."""
    while segs[k].piped:
        k += 1
        if k >= len(segs) or not segs[k].words:
            return False
        if _base(segs[k].words[0]) not in _DATA_PROGRAMS:
            return False
    return True


def inert_code(command: str) -> str | None:
    """``command`` with interpreter code that cannot start a process taken out,
    or None when nothing can be taken out safely.

    A Python heredoc that edits a Markdown file naming ``mysql`` or ``kubectl
    delete`` runs neither, so program rules (db-client, kube-mutate, git-push,
    ...) do not match it. Rules on text (sql-destructive) still see the whole
    command. Fails closed: code that can spawn, load code by name or expand
    ``$(...)``, code whose output is piped on, a line that runs or sources a
    file, or code that is not found verbatim keep everything in view."""
    try:
        segs = _Lexer(command).parse()
    except (ShellParseError, IndexError, ValueError):
        return None
    out, taken = command, False
    for k, seg in enumerate(segs):
        words = list(seg.words)
        while words and _ASSIGN_RE.match(words[0]):
            words.pop(0)
        _, words = _unwrap(words, [])
        found = _interpreter_code(words, seg.stdin)
        # seg.subs: an unquoted heredoc or a word expands $(...): the shell runs it
        if found is None or seg.subs or seg.feeds or not _output_is_data(segs, k):
            continue
        lang, bodies = found
        if any(_spawns(lang, b) for b in bodies):
            continue
        for body in bodies:
            if not body.strip():
                continue
            if out.count(body) != 1:
                return None
            out, taken = out.replace(body, " ", 1), True
    # What is left is shell: a line that runs or sources a file keeps it all.
    if not taken or _RUNS_ANY_FILE_RE.search(out):
        return None
    return " ".join(out.split())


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


def _split(command: str, mode: str = "shell") -> tuple[list[_Cmd], list[str], bool]:
    """``(commands, variable assignments, fell back to whole text)``.

    ``mode`` says what the text is. ``shell``: a command line; text that cannot
    be split is reported (a shape to teach the parser). ``literal``: a string
    from other code, maybe a command, often not; not reported. ``code``: a
    program in another language: never split, always the whole text."""
    out: list[_Cmd] = []
    assigns: list[str] = []

    def whole() -> tuple[list[_Cmd], list[str], bool]:
        text = " ".join(command.split())
        program = inert_code(command) if mode == "shell" else None
        cmds = [_Cmd(text.split(), text, program_text=program)]
        # K="kubectl --context prod"; $K delete pod x: also match the line with
        # the program put back in (extra matches only)
        named = [*assigns, *(w for c in out for w in c.words[1:] if "=" in w)]
        values = {
            a.split("=", 1)[0].rstrip("+"): a.split("=", 1)[1]
            for a in named
            if _ASSIGN_RE.match(a) and _names_program(a)
        }
        put_back = text
        for name, value in values.items():
            ref = re.compile(r"\$\{?" + re.escape(name) + r"\}?(?![\w])")
            put_back = ref.sub(value.replace("\\", "\\\\"), put_back)
        if put_back != text:
            cmds.append(_Cmd(put_back.split(), put_back))
        return cmds, [], True

    if mode == "code" or _SUB_IN_PARAM_RE.search(command):
        return whole()
    # Interpreter words were looked for in the raw text before 2026-12-25; now
    # in the commands that run, so "python" in data no longer falls back. A
    # line that fell back then and cannot be parsed now still falls back,
    # without a report.
    raw_unmodelled = _unmodelled(command)
    try:
        floor: list[bool] = []
        _analyse(command, "", 0, out, assigns, floor)
        if _unmodelled_after(out, assigns):
            return whole()
        defines = bool(_DEFINES_RE.search(command)) and any(
            "$" in w or "`" in w for c in out for w in c.words
        )
        if not (floor or defines):
            return out, assigns, False
        # A function or array can run a command its text only names as data
        # (``f() { "$@"; }; f prog args``); a case or a piped subshell fell back
        # before it was parsed. Either way the rules match the whole text, as
        # before these shapes were parsed; a case or piped subshell also keeps
        # its parsed pieces (piped data included), which only adds matches.
        text = " ".join(command.split())
        extra = (out if floor else []) + (_expanded(command, out) if defines else [])
        return [_Cmd(text.split(), text), *extra], [] if defines else assigns, True
    except Exception as exc:  # unreadable shell: match the whole text, as before B1
        if raw_unmodelled and isinstance(exc, ShellParseError):
            return whole()
        if mode == "shell" or not isinstance(exc, ShellParseError):
            from workgraph import report  # lazy: the guard's hot path stays light

            report.exception(
                "guard", "_split", handled=report.Handled.HOOK_MUST_NOT_BLOCK
            )
        text = " ".join(command.split())
        return [_Cmd(text.split(), text)], [], True
