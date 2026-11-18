# SPDX-License-Identifier: Apache-2.0
"""A short ranked summary of the facts, from a model on this machine only.

The runtime client only talks to 127.0.0.1 and the router never picks a
``*-cloud`` tag, so the facts never leave the laptop. Every id, path and number
the model writes that is not in the facts is marked (``verify_text``). Any
failure returns no summary and a reason; the facts are written regardless.
"""

from __future__ import annotations

from dataclasses import dataclass

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels import policy
from workgraph.agents.localmodels.runtime import ModelRuntimeError, Runtime

MAX_FACT_CHARS = 16_000
MAX_LINES = 12
SYSTEM = (
    "You brief one software developer on their pending work. Use ONLY the facts "
    f"given. Write at most {MAX_LINES} lines, ranked by impact: blocked work first, "
    "then the next steps to continue, then steps waiting for the developer, then "
    "housekeeping (uncommitted, unpushed). Each line starts with a verb, names the "
    "repo or 'hub', and ends with the fact type in square brackets exactly as the "
    "facts label it, e.g. [next-step] or [human-step]. Merge similar items into one "
    "line. Copy ids exactly; never invent ids, numbers, paths or commands."
)


def _trim(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[:MAX_LINES])


@dataclass
class Summary:
    text: str = ""
    model: str | None = None
    seconds: float = 0.0
    reason: str = ""


def summarise(
    paths: HubPaths,
    facts_text: str,
    *,
    sources: str = "",
    rt: Runtime | None = None,
    power: policy.Power | None = None,
    timeout: float = 240,
) -> Summary:
    from workgraph.agents.localmodels.manage import inventory
    from workgraph.agents.localmodels.router import route
    from workgraph.agents.verify_text import mark, unverified

    try:
        if rt is None:
            from workgraph.agents.localmodels.backend import make_runtime

            rt = make_runtime(paths)
        chosen = route(
            "summarise",
            inventory(rt),
            policy.load_settings(paths),
            power or policy.power_state(),
        )
        if chosen.model is None:
            return Summary(reason=f"no local model: {chosen.reason}")
        answer = rt.chat(
            chosen.model,
            SYSTEM,
            "Facts:\n" + facts_text[:MAX_FACT_CHARS],
            max_tokens=700,
            num_ctx=16_384,
            timeout=timeout,
        )
    except (ModelRuntimeError, OSError, ValueError) as exc:
        return Summary(reason=f"local model unavailable: {exc}")
    text = _trim(answer["text"])
    if not text:
        return Summary(model=chosen.model, reason="the model returned nothing")
    bad = unverified(text, sources or facts_text, home=str(paths.home))
    return Summary(mark(text, bad), chosen.model, float(answer["seconds"]))
