# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (moved verbatim from guard_shell.py, which has the same header)
"""The guard's shell lexer: quotes, escapes, operators, substitutions, heredocs,
``case`` and compound commands, cut into simple commands (:class:`_Seg`).

Split out of :mod:`workgraph.agents.guard_shell` (ADR-0105, file size), which
imports these names back, so its old names keep working."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# zsh glob flags that end a word (``*.log(N)``, ``*(.om[1,3])``). Few on purpose:
# ``e`` and ``+`` run a command, and with NO_BARE_GLOB_QUAL ``/bin/(rm)`` is the
# path /bin/rm, so no other letters. Anything else falls back to the whole text.
_GLOB_FLAGS_RE = re.compile(
    r"\([ND./]+(?:[oO][nLmac])?(?:\[[0-9,-]+\])?\)(?=[\s;&|)<>]|$)"
)


class ShellParseError(ValueError):
    """The command is not plain enough to split; callers fall back to whole text."""


_SUB = "$(...)"  # placeholder for a substitution inside a word (its body is split separately)


_REDIR_RE = re.compile(r"<<<|<<-|<<|<>|<&|>>|>&|>\||<|>")


_KEYWORDS = frozenset(
    {"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"}
)
# Compound commands: what a pipe after the closer carries is the output of every
# command since the opener (``{ echo X; } | bash`` runs X).
_OPENERS = frozenset({"{", "if", "for", "while", "until", "select"})
_CLOSERS = frozenset({"}", "fi", "done"})
_WORD_END = frozenset(" \t\r\n;&|()<>")


# ``name()`` before a function body; ``name=`` / ``name+=`` before an array list
_FUNC_NAME_RE = re.compile(r"[A-Za-z_][\w.:-]*\Z")
_ARRAY_RE = re.compile(r"[A-Za-z_]\w*\+?=\Z")


@dataclass
class _Seg:
    """One simple command as the lexer saw it."""

    words: list[str] = field(default_factory=list)
    redirs: list[tuple[str, str]] = field(default_factory=list)
    stdin: list[str] = field(default_factory=list)  # heredoc bodies and here-strings
    subs: list[str] = field(default_factory=list)  # $(...), `...`, <(...) bodies
    piped: bool = False  # stdout goes to the next segment
    feeds: bool = False  # inside a compound command whose output is piped on

    def empty(self) -> bool:
        return not (self.words or self.redirs or self.stdin or self.subs)


class _Lexer:
    """A small POSIX-shell lexer: quotes, escapes, operators, substitutions, heredocs."""

    def __init__(self, text: str, start: int = 0) -> None:
        self.s = text
        self.i = start
        # a shape the guard read as whole text before it was parsed (a case,
        # a piped subshell): rules keep matching the whole text as a floor
        self.whole = False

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
        # where each open compound command starts in segs, and is it a ( subshell
        opens: list[tuple[int, bool]] = []
        after: tuple[int, bool] | None = None  # the compound that just closed
        cases: list[str] = []  # per open case: subject, in, pattern or body

        def finish_word() -> None:
            nonlocal word, started, quoted, target, after
            if not started:
                return
            text = "".join(word)
            if target is None:
                top = cases[-1] if cases else ""
                head = not quoted and all(w in _KEYWORDS for w in cur.words)
                if top == "subject":  # case WORD in: the word is data
                    cases[-1] = "in"
                elif top == "in":
                    if quoted or text != "in":
                        raise ShellParseError("case without in")
                    cases[-1] = "pattern"
                elif head and text == "case":
                    cases.append("subject")
                    opens.append((len(segs), False))
                    self.whole = True
                elif head and text == "esac" and top == "body":
                    cases.pop()
                    after = opens.pop() if opens else None
                else:
                    cur.words.append(text)
                    after = None
                    if head and text in _OPENERS:
                        opens.append((len(segs), False))
                    elif head and text in _CLOSERS and opens:
                        after = opens.pop()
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
            if cases and cases[-1] == "pattern" and c not in " \t\r\n#":
                # ``pat|pat)`` is data; ``esac`` here closes the case
                if self._case_pattern(cur.subs):
                    cases.pop()
                    after = opens.pop() if opens else None
                else:
                    cases[-1] = "body"
                continue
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
                after = None
                self.i += 1
                if pending:
                    self._heredocs(pending)
                    pending.clear()
            elif c == ";":
                if cases and cases[-1] == "body" and nxt and nxt in ";&|":
                    end_seg()  # ;; ;& ;;& ;| end a case branch
                    self.i += 3 if s.startswith(";;&", self.i) else 2
                    cases[-1], after = "pattern", None
                    continue
                if nxt == ";":
                    raise ShellParseError("case statement")
                end_seg()
                after = None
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
                    after = None
                    self.i += 2 if nxt == "&" else 1
            elif c == "|":
                finish_word()
                step = 2 if nxt in "|&" and nxt else 1
                if (
                    nxt != "|"
                    and after is not None
                    and target is None
                    and all(w in _KEYWORDS for w in cur.words)
                ):
                    # ``( a; b ) | c``, ``{ ...; } | c``, ``done | c``: the
                    # output of every command in the compound goes to c
                    for g in segs[after[0] :]:
                        g.feeds = True
                    self.whole = self.whole or after[1]
                    after = None
                    if cur.empty() and len(segs) > 0 and segs[-1].feeds:
                        segs[-1].piped = True
                        self.i += step
                        continue
                    cur.feeds = True
                end_seg(piped=nxt != "|")
                after = None
                self.i += step
            elif c == "(":
                text = "".join(word)
                if started and not quoted and nxt == ")" and _FUNC_NAME_RE.match(text):
                    # ``name() { body; }``: the body's commands are read as
                    # commands; the name is not one (zsh ``W() {...}``)
                    word, started = [], False
                    self.i += 2
                    continue
                array = _ARRAY_RE.match(text)  # ``a=(N)``: a list, never flags
                flags = _GLOB_FLAGS_RE.match(s, self.i)
                # an argument only: a program's name, ``=(cmd)`` and a list fall
                # back. The flags only filter matches, so the rules get the word
                # without them (``rm -rf ~/.ssh(/)`` names ~/.ssh)
                if started and flags and cur.words and text != "=" and not array:
                    self.i = flags.end()
                    continue
                if started and not (not quoted and array):
                    raise ShellParseError("function or array syntax")
                # ``name=(a b)``: the assignment stays a word; the list is read
                # like a subshell, so a command kept in an array is still checked
                end_seg()
                depth += 1
                opens.append((len(segs), True))
                self.i += 1
            elif c == ")":
                end_seg()
                self.i += 1
                if depth:
                    depth -= 1
                    after = opens.pop() if opens else None
                elif in_sub:
                    if pending or cases:
                        raise ShellParseError("heredoc or case not closed")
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
        if cases:
            raise ShellParseError("case without esac")
        return segs

    def _case_pattern(self, subs: list[str]) -> bool:
        """Skip one ``(pat|pat)`` of a case; True when the word is ``esac``.

        A pattern is data, but a ``$(...)`` or backtick in it runs: its body
        goes to ``subs``, to be checked like any substitution."""
        s, n, i = self.s, len(self.s), self.i
        if s.startswith("esac", i) and (i + 4 >= n or s[i + 4] in _WORD_END):
            self.i = i + 4
            return True
        if s[i] == "(":
            i += 1
        depth = 0
        while i < n:
            c = s[i]
            if c == "\\":
                i += 2
            elif c == "'":
                j = s.find("'", i + 1)
                if j < 0:
                    raise ShellParseError("unterminated single quote")
                i = j + 1
            elif c == "\n":
                raise ShellParseError("case pattern not closed")
            elif c == "`" or s.startswith("$(", i) or c == '"':
                self.i = i
                if c == "`":
                    subs.append(self._backtick())
                elif c == "$":
                    subs.append(self._paren(i + 2))
                else:
                    self.i += 1
                    self._dquote(subs)
                i = self.i
            elif c == "(":
                depth += 1
                i += 1
            elif c == ")":
                i += 1
                if not depth:
                    self.i = i
                    return False
                depth -= 1
            else:
                i += 1
        raise ShellParseError("case pattern not closed")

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
