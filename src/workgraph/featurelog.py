# SPDX-License-Identifier: Apache-2.0
"""The feature log: one JSON line per feature run, nested (ADR-0098).

Every ``workgraph`` command is a feature span on its own (``__main__.main``),
a scheduled job's command nests under the job (the runner sets
:data:`FEATURE_ENV`), and code marks its own sub-features::

    from workgraph import featurelog

    with featurelog.span("crawl", site=host):
        ...
    featurelog.problem("fetch", "HTTP 429 from host", site=host)  # handled

Each line is ``start``, ``end`` (outcome ``ok``/``fail``/``later``/
``review``/``stopped``) or ``problem`` (a failure the code caught and went
on), with the feature ``path`` (``study-sites/agents.study.sites/crawl``),
the error type, message, the workgraph ``file:line`` it came from and a
fingerprint ``fp`` that stays the same across runs. A child process
inherits the path through the environment, so a pack writer started by the
study tick logs under it. A ``start`` without an ``end`` is where a run
hung or was killed.

Logging never breaks a feature: every write error is swallowed. Lines go to
``~/.agents/logs/features/YYYY-MM-DD.jsonl`` (``WORKGRAPH_FEATURELOG_DIR``
moves them; ``WORKGRAPH_FEATURELOG=0`` turns the log off), are kept
:data:`KEEP_DAYS` days, and past :data:`MAX_DAY_BYTES` a day keeps only
failures. Messages are cut to :data:`MSG_CHARS` and secrets are masked.
The daily health check reads them (``agents/health/feature_events.py``).
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import functools
import hashlib
import json
import os
import re
import secrets
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, TypeVar

FEATURE_ENV = "WORKGRAPH_FEATURE"  # parent path, inherited by child processes
RUN_ENV = "WORKGRAPH_FEATURE_RUN"  # one id for a run across processes
JOB_ENV = "WORKGRAPH_FEATURE_JOB"  # the scheduled job the run belongs to
DIR_ENV = "WORKGRAPH_FEATURELOG_DIR"
OFF_ENV = "WORKGRAPH_FEATURELOG"
KEEP_DAYS = 30
MAX_DAY_BYTES = 20_000_000
MSG_CHARS = 300
CTX_CHARS = 120
# exit codes that are not failures: 75 "run me again later" (office queue),
# 3 "a human must review" (schedule HUMAN_REVIEW_EXIT)
LATER_EXIT = 75
REVIEW_EXIT = 3

_PATH: contextvars.ContextVar[str] = contextvars.ContextVar("fl_path", default="")
_SPAN: contextvars.ContextVar[str] = contextvars.ContextVar("fl_span", default="")
_pruned = False

_SECRET = re.compile(
    r"(?i)\b(token|password|passwd|secret|api[_-]?key|authorization|cookie)"
    r"(\s*[=:]\s*|\s+)(?:bearer\s+)?\S+"
)
_BEARER = re.compile(r"(?i)\bbearer\s+\S+")
_LONG = re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}")


def enabled() -> bool:
    return os.environ.get(OFF_ENV, "1").strip() != "0"


def log_dir() -> Path:
    override = os.environ.get(DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    from workgraph.agents.context import HubPaths

    return HubPaths.default().agents_dir / "logs" / "features"


def redact(text: str) -> str:
    """``text`` with tokens, passwords and long keys masked."""
    t = _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    t = _BEARER.sub("Bearer ***", t)
    return _LONG.sub("***", t)


def _clip(value: object, n: int) -> str:
    s = redact(str(value)).replace("\n", " ⏎ ")
    return s if len(s) <= n else s[: n - 1] + "…"


def fingerprint(path: str, kind: str, msg: str) -> str:
    """Same failure, same id, across runs: numbers, quotes, URLs and hex ids
    are taken out of the message first (``health.issues.normalise``)."""
    from workgraph.agents.health.issues import normalise

    key = f"{_generic(path)}|{kind}|{normalise(msg)}"
    return hashlib.sha1(key.encode()).hexdigest()[:8]


def _generic(path: str) -> str:
    """The path without the job prefix: one fingerprint whether the feature
    ran from a job or by hand."""
    job = os.environ.get(JOB_ENV, "")
    return path[len(job) + 1 :] if job and path.startswith(job + "/") else path


SELF = Path(__file__).resolve()
PACKAGE = SELF.parent  # .../workgraph (src or site-packages)
_MARK = "__featurelog__"  # set on an exception once a span has logged it


def where(tb: TracebackType | None) -> tuple[str, str]:
    """(innermost workgraph ``file:line``, innermost ``file:line`` overall)."""
    mine = last = ""
    for frame in traceback.extract_tb(tb):
        if Path(frame.filename).resolve() == SELF:
            continue  # the span's own frames
        here = f"{_short(frame.filename)}:{frame.lineno}"
        last = here
        if _ours(frame.filename):
            mine = here
    return mine, last


def _ours(filename: str) -> bool:
    try:
        return Path(filename).resolve().is_relative_to(PACKAGE)
    except (OSError, ValueError):
        return False


def _short(filename: str) -> str:
    """``workgraph/agents/x.py`` for workgraph's code, else ``dir/file.py``."""
    if _ours(filename):
        return Path(filename).resolve().relative_to(PACKAGE.parent).as_posix()
    parts = filename.replace("\\", "/").rsplit("/", 2)
    return "/".join(parts[-2:])


def _prune(folder: Path, today: dt.date) -> None:
    global _pruned
    if _pruned:
        return
    _pruned = True
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for f in folder.glob("????-??-??.jsonl"):
        if f.stem < cutoff:
            try:
                f.unlink()
            except OSError:
                continue


def write(event: dict[str, Any]) -> None:
    """Append one event; never raises."""
    if not enabled():
        return
    try:
        now = dt.datetime.now()
        folder = log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        _prune(folder, now.date())
        path = folder / f"{now.date().isoformat()}.jsonl"
        quiet = event.get("ev") == "start" or event.get("outcome") == "ok"
        if quiet and path.is_file() and path.stat().st_size > MAX_DAY_BYTES:
            return  # a runaway loop: keep the failures only
        row = {"v": 1, "at": now.isoformat(timespec="milliseconds"), **event}
        line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:  # the log must never break a feature
        return


def current_path() -> str:
    return _PATH.get() or os.environ.get(FEATURE_ENV, "")


def _ctx(ctx: dict[str, object]) -> dict[str, str]:
    return {str(k)[:40]: _clip(v, CTX_CHARS) for k, v in list(ctx.items())[:12]}


def _outcome(code: object) -> str:
    if code is None or code is True or (type(code) is int and code == 0):
        return "ok"  # not `in (0, True)`: 1 == True would count exit 1 as ok
    if code == LATER_EXIT:
        return "later"
    if code == REVIEW_EXIT:
        return "review"
    return f"exit:{code}" if isinstance(code, int) else "fail"


class Span:
    """One feature run; ``exit(code)`` records a command's exit code."""

    def __init__(self, name: str, ctx: dict[str, object]) -> None:
        parent = current_path()
        self.parent = _SPAN.get()  # read before this span becomes the current one
        self.name = name
        self.path = f"{parent}/{name}" if parent else name
        self.id = secrets.token_hex(4)
        self.ctx = dict(ctx)
        self.code: object = None
        self.problems = 0
        self._t0 = time.monotonic()
        self._tokens: list[
            tuple[contextvars.ContextVar[str], contextvars.Token[str]]
        ] = []
        self._env: dict[str, str | None] = {}

    def exit(self, code: int) -> int:
        self.code = code
        return code

    def note(self, **ctx: object) -> None:
        """Facts learned while running (counts, ids) for the end line."""
        self.ctx.update(ctx)

    def _base(self, ev: str) -> dict[str, Any]:
        return {
            "ev": ev,
            "path": self.path,
            "span": self.id,
            "parent": self.parent,
            "run": os.environ.get(RUN_ENV, ""),
            "job": os.environ.get(JOB_ENV, ""),
            "pid": os.getpid(),
        }

    def __enter__(self) -> Span:
        if not os.environ.get(RUN_ENV):
            os.environ[RUN_ENV] = self.id  # the root span names the run
        self._tokens = [(_PATH, _PATH.set(self.path)), (_SPAN, _SPAN.set(self.id))]
        self._env = {FEATURE_ENV: os.environ.get(FEATURE_ENV)}
        os.environ[FEATURE_ENV] = self.path  # child processes nest under it
        write(self._base("start") | ({"ctx": _ctx(self.ctx)} if self.ctx else {}))
        return self

    def __exit__(
        self,
        et: type[BaseException] | None,
        ev: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        row: dict[str, Any] = self._base("end")
        row["secs"] = round(time.monotonic() - self._t0, 3)
        if et is None:
            row["outcome"] = _outcome(self.code)
        elif issubclass(et, SystemExit):
            row["outcome"] = _outcome(getattr(ev, "code", None))
        elif issubclass(et, KeyboardInterrupt):
            row["outcome"] = "stopped"
        else:
            row["outcome"] = "fail"
            inner = getattr(ev, _MARK, None)
            if isinstance(inner, dict):  # logged by a sub-feature already
                row |= inner | {"inner": inner.get("at_path", "")}
                row.pop("at_path", None)
            else:
                err = _error(self.path, et.__name__, str(ev), tb)
                row |= err
                with contextlib.suppress(AttributeError, TypeError):
                    setattr(ev, _MARK, err | {"at_path": self.path})
        outcome = str(row["outcome"])
        if outcome.startswith("exit:") and self.code is not None:
            row["kind"] = outcome
            row["fp"] = fingerprint(self.path, outcome, "")
        if self.ctx:
            row["ctx"] = _ctx(self.ctx)
        if self.problems:
            row["problems"] = self.problems
        write(row)
        for var, tok in reversed(self._tokens):
            with contextlib.suppress(ValueError):  # exited in another context
                var.reset(tok)
        old = self._env.get(FEATURE_ENV)
        if old is None:
            os.environ.pop(FEATURE_ENV, None)
        else:
            os.environ[FEATURE_ENV] = old
        if os.environ.get(RUN_ENV) == self.id:
            os.environ.pop(RUN_ENV, None)


def _error(path: str, kind: str, msg: str, tb: TracebackType | None) -> dict[str, Any]:
    mine, last = where(tb)
    out: dict[str, Any] = {
        "kind": kind,
        "msg": _clip(msg, MSG_CHARS),
        "fp": fingerprint(path, kind, msg),
    }
    if mine:
        out["where"] = mine
    if last and last != mine:
        out["origin"] = last
    return out


@contextmanager
def span(name: str, **ctx: object) -> Iterator[Span]:
    """Run a (sub-)feature; its outcome, time and error go to the log."""
    s = Span(_clip(name, 80), ctx)
    with s:
        yield s


F = TypeVar("F", bound=Callable[..., Any])


def feature(name: str) -> Callable[[F], F]:
    """Decorator form of :func:`span`."""

    def wrap(fn: F) -> F:
        @functools.wraps(fn)
        def inner(*a: Any, **k: Any) -> Any:
            with span(name):
                return fn(*a, **k)

        return inner  # type: ignore[return-value]

    return wrap


def problem(
    kind: str, msg: str = "", *, exc: BaseException | None = None, **ctx: object
) -> None:
    """A failure the feature caught and went on from (a site that failed,
    a source that answered an error). ``exc`` adds its type and location."""
    path = current_path() or "unknown"
    k = type(exc).__name__ if exc is not None and not kind else kind
    text = msg or (str(exc) if exc is not None else "")
    row: dict[str, Any] = {
        "ev": "problem",
        "path": path,
        "parent": _SPAN.get(),
        "run": os.environ.get(RUN_ENV, ""),
        "job": os.environ.get(JOB_ENV, ""),
        "pid": os.getpid(),
    }
    row |= _error(path, k, text, exc.__traceback__ if exc is not None else None)
    if exc is not None and kind:
        row["error"] = type(exc).__name__
    if ctx:
        row["ctx"] = _ctx(ctx)
    write(row)


def command_words(parser: Any, argv: Sequence[str]) -> list[str]:
    """The sub-command names at the front of ``argv`` (``agents study
    tick``), read from the argparse tree, so values never become names."""
    words: list[str] = []
    node = parser
    for tok in argv:
        if tok.startswith("-"):
            break
        sub = next(
            (a for a in getattr(node, "_actions", []) if getattr(a, "choices", None)
             and type(a).__name__ == "_SubParsersAction"),
            None,
        )  # fmt: skip
        if sub is None or tok not in sub.choices:
            break
        words.append(tok)
        node = sub.choices[tok]
    return words


def command(parser: Any, argv: Sequence[str]) -> Span:
    """The span of one ``workgraph`` command."""
    words = command_words(parser, argv) or ["workgraph"]
    s = Span(".".join(words), {})
    if not os.environ.get(RUN_ENV):  # the run's first command: what was typed,
        s.ctx["argv"] = " ".join(["workgraph", *argv])[:200]  # to run it again
    return s
