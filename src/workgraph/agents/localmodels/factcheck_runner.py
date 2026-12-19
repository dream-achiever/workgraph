# SPDX-License-Identifier: Apache-2.0
"""Run a fact check against the real runtime and keep a log (ADR-0095).

The checker talks to Ollama **behind** the proxy (``upstream``), so its own
judge and embedding calls are never checked again (no loop). Settings are the
optional ``factcheck`` object in ``~/.agents/models.json``::

    "factcheck": {
      "judges": ["granite3.3:8b", "qwen3.5:9b"],  # tried in order
      "inline_clients": ["ollama/"],              # User-Agent prefixes
      "background": true,                         # check other clients' answers
      "guide": true                               # careful-answer prompt (inline)
    }

Every check lands in ``~/Library/Logs/workgraph/factcheck.jsonl`` (one JSON
object a line, rotated at ``LOG_BYTES``).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import factcheck
from workgraph.agents.localmodels.runtime import Ollama, loopback_url
from workgraph.state import append_text

UPSTREAM = "http://127.0.0.1:11435"
LISTEN_PORT = 11434
LOG_BYTES = 5 * 1024 * 1024
_LOG_LOCK = threading.Lock()


def upstream_url() -> str:
    return loopback_url(
        os.environ.get("WORKGRAPH_FACTCHECK_UPSTREAM") or UPSTREAM, 11435
    )


@dataclass(frozen=True, slots=True)
class Settings:
    judges: list[str] = field(default_factory=list)
    inline_clients: list[str] = field(default_factory=lambda: ["ollama/"])
    background: bool = True
    guide: bool = True


def load_settings(paths: HubPaths) -> Settings:
    """The ``factcheck`` object of models.json; defaults when absent or bad."""
    try:
        raw = json.loads((paths.agents_dir / "models.json").read_text())
        fc = raw.get("factcheck") if isinstance(raw, dict) else None
    except (OSError, ValueError):
        fc = None
    if not isinstance(fc, dict):
        return Settings()
    d = Settings()

    def strs(key: str, default: list[str]) -> list[str]:
        v = fc.get(key)
        return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else default

    return Settings(
        judges=strs("judges", d.judges),
        inline_clients=strs("inline_clients", d.inline_clients),
        background=bool(fc.get("background", d.background)),
        guide=bool(fc.get("guide", d.guide)),
    )


def log_path(paths: HubPaths) -> Path:
    return paths.home / "Library" / "Logs" / "workgraph" / "factcheck.jsonl"


def write_log(paths: HubPaths, entry: dict[str, Any]) -> None:
    path = log_path(paths)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with _LOG_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file() and path.stat().st_size > LOG_BYTES:
                path.replace(path.with_suffix(".jsonl.1"))
            append_text(path, line)
        except OSError:
            pass  # a log we cannot write never breaks an answer


def read_log(paths: HubPaths, n: int) -> list[dict[str, Any]]:
    try:
        lines = log_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for raw in lines[-n:]:
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


class _Chat:
    """``study.llm.Chat`` over the upstream runtime, with structured JSON."""

    def __init__(self, rt: Ollama) -> None:
        self.rt = rt

    def __call__(self, model: str, system: str, user: str, max_tokens: int) -> str:
        return self.json(model, system, user, max_tokens, None)

    def json(
        self,
        model: str,
        system: str,
        user: str,
        max_tokens: int,
        schema: dict[str, Any] | None,
    ) -> str:
        r = self.rt.chat(
            model,
            system,
            user,
            max_tokens=max_tokens,
            num_ctx=factcheck.JUDGE_CTX,
            timeout=factcheck.JUDGE_TIMEOUT,
            fmt=schema,
        )
        return str(r["text"])


def _embedder(rt: Ollama, installed: list[dict[str, Any]]) -> Any:
    names = [str(m.get("name") or m.get("model") or "") for m in installed]
    model = next((n for n in names if "embed" in n.lower()), "")
    if not model:
        return None
    return lambda texts: [list(v) for v in rt.embed(model, texts, timeout=120)]


def run(
    paths: HubPaths,
    req: factcheck.Request,
    client: str,
    settings: Settings | None = None,
    rt: Ollama | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Check one answer (or say why not) and log it. Never raises."""
    settings = settings or load_settings(paths)
    started = clock.local()
    report: dict[str, Any]
    why = factcheck.may_check(paths, now)
    if why:
        report = {"status": "skipped", "why": why, "model": req.model}
    else:
        try:
            rt = rt or Ollama(url=upstream_url())
            installed = rt.installed()
            judge = factcheck.pick_judge(installed, req.model, settings.judges)
            if not judge:
                report = {
                    "status": "skipped",
                    "model": req.model,
                    "why": "no judge model of another family installed "
                    "(e.g. `ollama pull granite3.3:8b`)",
                }
            else:
                passages = factcheck.evidence(
                    paths, req.question, _embedder(rt, installed)
                )
                report = factcheck.check(req, _Chat(rt), judge, passages)
        except Exception as exc:  # runtime down, refused, bad reply
            _report.exception("models", "run", exc, expected=_report.MODEL_ERRORS)
            report = {
                "status": "failed",
                "model": req.model,
                "why": f"{type(exc).__name__}: {str(exc)[:160]}",
            }
    report["seconds"] = round((clock.local() - started).total_seconds(), 1)
    write_log(
        paths,
        {
            "at": started.isoformat(timespec="seconds"),
            "client": client[:60],
            "question": req.question[:300],
            **report,
        },
    )
    return report
