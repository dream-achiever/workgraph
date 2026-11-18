# SPDX-License-Identifier: Apache-2.0
"""Run one simple task on a local model and check the answer (ADR-0061).

Claude, Cursor, Codex or any agent hands over work that does not need a
frontier model (summaries, labels, commit messages, field extraction, plain
rewrites, first drafts) with ``workgraph agents delegate KIND`` or the MCP tool
``workgraph_delegate``. The answer always comes back:

- labelled ``local-draft`` with the model name, so nobody mistakes it for
  checked work;
- checked with ``verify-text`` against the input and any ``--sources``: ids,
  paths, versions and numbers the model invented are marked ``⚠``;
- without leaving the machine (the runtime is on 127.0.0.1).

``~/.agents/models/usage.jsonl`` records kind, model, seconds, tokens and the
unverified count, never the text, so the developer can see what delegation
saves.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.localmodels.manage import inventory
from workgraph.agents.localmodels.router import KINDS, route
from workgraph.agents.localmodels.runtime import Runtime

MAX_INPUT_CHARS = 60_000  # ~15k tokens: past this, the caller should split
NUM_CTX = 32_768
LABEL = "local-draft"

_RULES = (
    "Use only facts in the user's text. Never invent ids, numbers, paths, names or "
    "versions; where a needed fact is missing, write 'unknown' in its place. Answer "
    "in plain English with no preamble, and never comment on these rules."
)
SYSTEM = {
    "summarise": "Summarise the text in at most 7 short bullet points.",
    "classify": "Answer with exactly one label from the list given, and nothing else.",
    "commit-msg": (
        "Write a Conventional Commits message for the diff: a subject line of at most "
        "72 characters that starts with a type (feat:, fix:, docs:, test:, "
        "refactor: or "
        "chore:), a blank line, then up to 5 short bullet points on what changed."
    ),
    "extract": (
        "Extract the requested fields as one JSON object. Use null for a field the "
        "text does not state. Output JSON only."
    ),
    "rewrite": "Rewrite the text in short, plain sentences. Keep every fact; add none.",
    "explain": (
        "Explain what the code or log does and the likely cause of any error, briefly."
    ),
    "draft": "Write a first draft for the request. Mark guesses with [check].",
}


@dataclass
class Result:
    kind: str
    model: str | None
    text: str
    seconds: float = 0.0
    tokens: int = 0
    unverified: list[str] = field(default_factory=list)
    label: str = LABEL
    reason: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    def render(self) -> str:
        if self.model is None:
            return (
                f"no local model for {self.kind}: {self.reason}. "
                "Do this task yourself.\n"
            )
        head = f"_{LABEL} by `{self.model}` ({self.seconds} s); check before use_\n\n"
        return head + self.text


def _user(
    kind: str, text: str, labels: list[str], fields: list[str], instruction: str
) -> str:
    parts = []
    if instruction:
        parts.append(f"Request: {instruction}")
    if kind == "classify":
        if not labels:
            raise ValueError("classify needs --labels")
        parts.append("Labels: " + ", ".join(labels))
    if kind == "extract":
        if not fields:
            raise ValueError("extract needs --fields")
        parts.append("Fields: " + ", ".join(fields))
    parts.append("Text:\n" + text)
    return "\n\n".join(parts)


def _clean(kind: str, out: str, labels: list[str]) -> str:
    if kind == "classify":
        hit = next((lb for lb in labels if lb.lower() in out.lower()), None)
        return hit if hit is not None else f"unknown (model said: {out[:80]})"
    if kind == "extract":
        start, end = out.find("{"), out.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.dumps(json.loads(out[start : end + 1]), indent=2)
            except ValueError:
                pass
    return out


def run(
    paths: HubPaths,
    kind: str,
    text: str,
    *,
    sources: str = "",
    labels: list[str] | None = None,
    fields: list[str] | None = None,
    instruction: str = "",
    model: str | None = None,
    timeout: float = 180,
    rt: Runtime | None = None,
    power: policy.Power | None = None,
) -> Result:
    from workgraph.agents.verify_text import mark, unverified

    spec = KINDS.get(kind)
    if spec is None or kind not in SYSTEM:
        delegable = ", ".join(k for k in SYSTEM)
        raise ValueError(f"kind {kind!r} cannot be delegated; use one of: {delegable}")
    if not text.strip():
        raise ValueError("nothing to work on: give --input or --text")
    if len(text) > MAX_INPUT_CHARS:
        raise ValueError(f"input is over {MAX_INPUT_CHARS} characters; split it first")
    if rt is None:
        from workgraph.agents.localmodels.backend import make_runtime

        rt = make_runtime(paths)
    settings = policy.load_settings(paths)
    models = inventory(rt)
    if model is None:
        chosen = route(kind, models, settings, power or policy.power_state())
        if chosen.model is None:
            return Result(kind, None, "", reason=chosen.reason)
        model = chosen.model
    elif model not in {m.name for m in models}:
        raise ValueError(
            f"{model} is not installed (see `workgraph agents models list`)"
        )
    labels, fields = labels or [], fields or []
    answer = rt.chat(
        model,
        f"{SYSTEM[kind]}\n{_RULES}",
        _user(kind, text, labels, fields, instruction),
        max_tokens=spec.max_tokens,
        num_ctx=NUM_CTX,
        timeout=timeout,
    )
    out = _clean(kind, answer["text"], labels)
    grounds = "\n".join((text, sources, instruction, " ".join(labels + fields)))
    bad = unverified(out, grounds, home=str(paths.home))
    result = Result(
        kind,
        model,
        mark(out, bad) if kind not in ("classify", "extract") else out,
        seconds=answer["seconds"],
        tokens=answer["tokens"],
        unverified=[t.text for t in bad],
    )
    _usage(paths, result)
    return result


def _usage(paths: HubPaths, r: Result) -> None:
    path = paths.agents_dir / "models" / "usage.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "kind": r.kind,
            "model": r.model,
            "seconds": r.seconds,
            "tokens": r.tokens,
            "unverified": len(r.unverified),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass  # usage stats never fail a delegation
