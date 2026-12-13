# SPDX-License-Identifier: Apache-2.0
"""A goal tree for the website index (ADR-0077 §39.4).

A wide goal ("an offer from a product company: DSA, system design, AI
engineering, FDE, CS fundamentals, engineering blogs...") is a *plan* with
*tracks*. Each track is a preset or free text with a weight, a level and
page-role targets per topic (``siteindex_presets``). Stored as one row of
``goals.json`` with ``tracks``; every track is crawled, scored and measured
as its own goal named ``<plan>/<track>``, so everything that works per goal
(scores, coverage, why, marks) works per track. A row without ``tracks`` is
a plain goal, read exactly as before.

Tracks come from the plan's text (presets and preset groups it names, e.g.
"interview preparation" = DSA + system design + LLD + behavioural) or from a
job description (``from_jd``: the presets whose signal words it uses most,
weighted by how often).
"""

from __future__ import annotations

import re
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_goal as gm
from workgraph.agents.study import siteindex_presets as presets
from workgraph.agents.study import siteindex_terms as terms

# 16, not 12: a wide offer goal (SWE, AI, agentic AI, inference, FDE, high
# scale, case studies, CS, blogs, STAR...) names 14 areas; every track is
# scored by fixed rules, so more tracks cost little; 18 since languages
# (Python, Java, Go, Rust, SQL) became an area of its own
MAX_TRACKS = 18
JD_MIN_HITS = 2  # a preset needs this many signal hits in a job description
# a goal piece made only of these words names no area, so it is never
# reported as "matches no track" ("My goal", "Senior ... roles")
_FILLER = frozenset(
    [
        "my",
        "goal",
        "target",
        "aim",
        "want",
        "role",
        "senior",
        "staff",
        "principal",
        "lead",
        "junior",
        "mid",
        "level",
        "secure",
        "get",
        "land",
        "prep",
        "upskill",
        "learn",
        "study",
        "practic",
        "improv",
        "topic",
        "tool",  # a "Tools:" heading names no area; the tools after it do
        "main",  # "Main role:", "Backup:", "Stretch:" headings name no area
        "backup",
        "stretch",
        "area",
        "remot",
        "top",
        "compani",
    ]
)
_PIECES = re.compile(r"[\n,;:()\[\]•*]+|\s-\s|\.\s")


def _groups_in(text: str) -> list[str]:
    raw = " " + " ".join(terms.words(text)) + " "
    low = " " + text.lower() + " "
    out: list[str] = []
    for phrase, names in presets.GROUPS.items():
        w = " ".join(terms.words(phrase))
        if f" {w}" in raw or f" {phrase}" in low:
            out += [n for n in names if n not in out]
    return out


def named_in(text: str) -> list[str]:
    """Every preset the text names (directly, by alias or group), in order."""
    names: list[str] = []
    for n in gm.presets_in(text) + _groups_in(text):
        if n not in names:
            names.append(n)
    return names


def tracks_from_text(text: str) -> list[dict[str, Any]]:
    """One track per preset the text names, at most ``MAX_TRACKS``.

    Over the cap, the lowest-weight presets are left out (``left_out``), not
    the last-named ones: a long goal names its areas in any order, and a
    cut by position dropped an area the person asked for (behavioural, for
    "prod incidents in STAR format") while keeping one only implied (career,
    from the word "offer")."""
    names = named_in(text)
    keep = set(
        sorted(names, key=lambda n: -presets.meta(n)["weight"])[:MAX_TRACKS]
    )  # sorted() is stable: equal weights keep the text's order
    return [
        {"preset": n, "weight": presets.meta(n)["weight"]} for n in names if n in keep
    ]


def left_out(text: str) -> list[str]:
    """Presets the text names that ``tracks_from_text`` leaves out (the cap)."""
    kept = {t["preset"] for t in tracks_from_text(text)}
    return [n for n in named_in(text) if n not in kept]


def unmatched(text: str) -> list[str]:
    """Pieces of the goal (split on lines, commas, brackets...) that name no
    preset, so no track covers them. Without this, an area with no preset
    ("Inference Engineering" before it had one) was dropped silently."""
    out: list[str] = []
    for piece in _PIECES.split(text):
        p = " ".join(piece.split()).strip(" .&/-")
        ws = [w for w in terms.words(p) if w not in _FILLER]
        if not ws or named_in(p) or p in out:
            continue
        out.append(p)
    return out


def from_jd(text: str) -> list[dict[str, Any]]:
    """Tracks for a job description: presets by how often their signal
    words appear, weight 0.4..1.0 by share of the top preset's hits."""
    bag = terms.words(text)
    counts: dict[str, int] = {}
    for name in gm.PRESETS:
        sig = presets.meta(name)["signals"] or gm.PRESETS[name]["text"]
        hits = 0
        for ph in terms.phrases(sig):
            n = len(ph)
            hits += sum(
                1 for i in range(len(bag) - n + 1) if tuple(bag[i : i + n]) == ph
            )
        if hits >= JD_MIN_HITS:
            counts[name] = hits
    if not counts:
        return []
    top = max(counts.values())
    ranked = sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:MAX_TRACKS]
    return [
        {"preset": n, "weight": round(0.4 + 0.6 * c / top, 2), "hits": c}
        for n, c in ranked
    ]


def _track_name(t: dict[str, Any]) -> str:
    if t.get("preset"):
        return str(t["preset"])
    return "-".join(terms.words(str(t.get("text") or ""))[:3]) or "track"


def goals_of(row: dict[str, Any]) -> list[gm.Goal]:
    """The goals of one stored plan row (bad tracks are left out)."""
    plan = str(row.get("name") or "plan")
    level = str(row.get("level") or "")
    out: list[gm.Goal] = []
    for t in row.get("tracks") or []:
        if not isinstance(t, dict):
            continue
        preset = str(t.get("preset") or "")
        try:
            g = gm.from_text(
                f"{plan}/{_track_name(t)}",
                str(t.get("text") or ""),
                list(t.get("kinds") or []),
                str(t.get("level") or level),
                list(t.get("exclude") or row.get("exclude") or []),
                preset,
            )
        except ValueError:
            continue
        m = presets.meta(preset) if preset else {}
        g.plan = plan
        g.weight = max(0.1, min(1.0, float(t.get("weight") or m.get("weight") or 1)))
        if t.get("targets"):
            g.targets = {str(k): int(v) for k, v in dict(t["targets"]).items()}
        if t.get("half_life") is not None:
            g.half_life = int(t["half_life"] or 0)
        out.append(g)
    return out


def save(
    paths: HubPaths,
    name: str,
    text: str,
    tracks: list[dict[str, Any]],
    level: str = "",
) -> list[gm.Goal]:
    """Store a plan (replacing one of the same name); its goals."""
    if level not in gm.LEVELS:
        raise ValueError(f"level must be one of {', '.join(x for x in gm.LEVELS if x)}")
    if not tracks:
        raise ValueError(
            "no track: name what you want to learn (presets: "
            + ", ".join(gm.PRESETS)
            + ")"
        )
    for t in tracks:
        if t.get("preset") and t["preset"] not in gm.PRESETS:
            raise ValueError(f"unknown preset {t['preset']!r}")
    row = {
        "name": name,
        "text": text.strip(),
        "level": level,
        "tracks": [{k: v for k, v in t.items() if k != "hits"} for t in tracks],
    }
    goals = goals_of(row)
    if not goals:
        raise ValueError("no track could be built from that text")
    data = gm._read(gm.goals_path(paths))
    rows = [r for r in data.get("goals") or [] if r.get("name") != name]
    rows.append(row)
    gm._write(gm.goals_path(paths), {**data, "goals": rows})
    return goals


_TRACK = re.compile(r"^([a-z0-9-]+)(?::([0-9.]+))?$")


def parse_track(spec: str) -> dict[str, Any]:
    """``preset[:weight]`` from the command line."""
    m = _TRACK.match(spec.strip().lower())
    if not m or m.group(1) not in gm.PRESETS:
        raise ValueError(
            f"track {spec!r}: use PRESET[:WEIGHT] (presets: {', '.join(gm.PRESETS)})"
        )
    t: dict[str, Any] = {"preset": m.group(1)}
    t["weight"] = (
        float(m.group(2)) if m.group(2) else presets.meta(m.group(1))["weight"]
    )
    return t
