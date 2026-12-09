# SPDX-License-Identifier: Apache-2.0
"""Pick an installed local model for a task kind by what it can do (ADR-0061).

Capabilities come from the runtime itself (``/api/show``: ``completion``,
``tools``, ``thinking``, ``vision``, ``insert`` for fill-in-the-middle,
``embedding``), so a newly pulled model is routed without a catalog edit.

Rules, in order: a pin in ``models.json`` wins if that model is installed and
allowed; otherwise the candidates are installed models that have the kind's
capabilities, a licence the developer allows and a size within the budget.
``small`` kinds take the smallest instruction model of at least 3B parameters
(else the smallest); ``large`` kinds take the largest, except on battery or in
Low Power Mode, where ``battery: small`` (default) takes the smallest instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.localmodels.policy import Power, Settings, licence_of
from workgraph.agents.localmodels.runtime import is_cloud_tag

MIN_INSTRUCT_PARAMS = 3e9


@dataclass(frozen=True, slots=True)
class Kind:
    name: str
    needs: frozenset[str]
    size: str  # small | large
    max_tokens: int
    purpose: str
    delegable: bool = True


KINDS: dict[str, Kind] = {
    k.name: k
    for k in (
        Kind(
            "summarise",
            frozenset({"chat"}),
            "small",
            512,
            "Summarise text in short bullet points",
        ),
        Kind(
            "classify",
            frozenset({"chat"}),
            "small",
            64,
            "Pick one label from --labels for the text",
        ),
        Kind(
            "commit-msg",
            frozenset({"chat"}),
            "small",
            200,
            "Write a commit message from a diff",
        ),
        Kind(
            "extract",
            frozenset({"chat"}),
            "small",
            800,
            "Pull fields out of text as JSON",
        ),
        Kind(
            "rewrite",
            frozenset({"chat"}),
            "small",
            1024,
            "Rewrite text in plain, short English",
        ),
        Kind(
            "explain",
            frozenset({"chat"}),
            "large",
            800,
            "Explain code or a log in plain words",
        ),
        Kind(
            "draft",
            frozenset({"chat"}),
            "large",
            1500,
            "First draft of a doc, reply or test idea",
        ),
        Kind(
            "embed", frozenset({"embedding"}), "small", 0, "Vectors for semantic search"
        ),
        Kind(
            "autocomplete",
            frozenset({"insert"}),
            "small",
            0,
            "Fill-in-the-middle in an editor",
            delegable=False,
        ),
        Kind(
            "vision",
            frozenset({"chat", "vision"}),
            "large",
            800,
            "Describe a screenshot",
            delegable=False,
        ),
    )
}


@dataclass
class Model:
    name: str
    size: int
    params: int
    capabilities: set[str]
    licence: str
    digest: str = ""
    family: str = ""
    context: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def gb(self) -> float:
        return round(self.size / 1e9, 1)


# yes/no checkers with a fixed prompt format (grounding, safety): they answer
# "Yes"/"No" to their own template, so they are never routed as chat models
CHECKERS = ("bespoke-minicheck", "granite3-guardian")
# every Granite Guardian generation (granite3-guardian, granite4.1-guardian, ...)
_GUARDIAN = re.compile(r"^granite\d+(?:\.\d+)?-guardian\b")


def is_checker(name: str) -> bool:
    base = name.split("/")[-1].lower()
    return base.startswith(CHECKERS) or _GUARDIAN.match(base) is not None


def model_from(tag: dict[str, Any], show: dict[str, Any]) -> Model:
    info = show.get("model_info") or {}
    caps = {str(c) for c in show.get("capabilities") or []}
    name = str(tag.get("name") or tag.get("model"))
    base = "base" in name.lower().replace(":", "-").split("-")
    fim_only = "insert" in caps and not caps & {"tools", "thinking"}
    if "completion" in caps and not base and not fim_only and not is_checker(name):
        caps.add("chat")  # an instruction model, not a base/FIM model
    ctx = next((int(v) for k, v in info.items() if k.endswith(".context_length")), 0)
    return Model(
        name=name,
        size=int(tag.get("size") or 0),
        params=int(info.get("general.parameter_count") or 0),
        capabilities=caps,
        licence=licence_of(show),
        digest=str(tag.get("digest") or ""),
        family=str((show.get("details") or {}).get("family") or ""),
        context=ctx,
    )


@dataclass(frozen=True, slots=True)
class Route:
    kind: str
    model: str | None
    reason: str


def _allowed(m: Model, s: Settings) -> str:
    if is_cloud_tag(m.name):
        return "a cloud tag runs on a remote service, not on this machine"
    if not s.licence_ok(m.licence):
        return f"licence {m.licence} not accepted"
    if m.gb > s.max_model_gb:
        return f"{m.gb} GB is over the {s.max_model_gb} GB budget"
    return ""


def route(
    kind_name: str, models: list[Model], settings: Settings, power: Power
) -> Route:
    kind = KINDS.get(kind_name)
    if kind is None:
        raise ValueError(f"unknown kind {kind_name!r}; kinds: {', '.join(KINDS)}")
    if kind_name in settings.disabled_kinds:
        return Route(kind_name, None, "disabled in models.json")
    if power.constrained and settings.battery == "off":
        return Route(
            kind_name, None, "on battery or Low Power Mode (models.json battery=off)"
        )
    by_name = {m.name: m for m in models}
    pin = settings.routes.get(kind_name)
    if pin:
        m = by_name.get(pin)
        why = "not installed" if m is None else _allowed(m, settings)
        if m is not None and not why and kind.needs <= m.capabilities:
            return Route(kind_name, m.name, "pinned in models.json")
        missing = "" if m is None else ", ".join(sorted(kind.needs - m.capabilities))
        pin_note = f"pin {pin} skipped ({why or 'lacks ' + missing}); "
    else:
        pin_note = ""
    fits = [
        m for m in models if kind.needs <= m.capabilities and not _allowed(m, settings)
    ]
    if not fits:
        need = " + ".join(sorted(kind.needs))
        blocked = [m for m in models if kind.needs <= m.capabilities]
        why = ""
        if blocked:  # capable but not allowed: say what blocks the first one
            m = min(blocked, key=lambda m: (m.size, m.name))
            more = f", +{len(blocked) - 1} more" if len(blocked) > 1 else ""
            why = f" ({m.name}: {_allowed(m, settings)}{more})"
            if m.licence == "unknown":
                why += "; state its licence in models.json licences"
        return Route(
            kind_name, None, f"{pin_note}no allowed installed model has {need}{why}"
        )
    smallest = kind.size == "small" or (
        power.constrained and settings.battery == "small"
    )
    if smallest:
        pool = [m for m in fits if m.params >= MIN_INSTRUCT_PARAMS] or fits
        pick = min(pool, key=lambda m: (m.size, m.name))
        why = "smallest fit" + (" (battery)" if kind.size == "large" else "")
    else:
        pick = max(fits, key=lambda m: (m.size, m.name))
        why = "largest fit within the budget"
    size = f"{pick.gb} GB" if pick.size else "size unknown"
    return Route(kind_name, pick.name, f"{pin_note}{why}: {size}, {pick.licence}")
