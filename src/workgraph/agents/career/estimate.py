# SPDX-License-Identifier: Apache-2.0
"""Back-of-envelope numbers for system design rounds (ADR-0081).

``career estimate --dau N --reads-per-user R --writes-per-user W --payload-kb K``
prints average and peak QPS, bandwidth, storage per day and over the
retention with replication, and a rough server count, each with its formula.
``career estimate check "text"`` pulls figures such as ``10k QPS`` or
``5 TB`` out of an answer and flags the ones more than ``TOLERANCE`` times
away from every computed figure of the same kind. Everything here is
deterministic: decimal units (1 KB = 1000 bytes), a day of 86,400 seconds.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

DAY_SECONDS = 86_400
TOLERANCE = 3.0
# goal pages of your website index shown after the numbers (study.index_source)
READ_TOPICS = ("Back-of-the-envelope estimation", "Capacity planning")
_UNITS = ("B", "KB", "MB", "GB", "TB", "PB", "EB")
_MULT = {
    "": 1.0,
    "k": 1e3,
    "thousand": 1e3,
    "m": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
}
_BYTES = {"kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "pb": 1e15}
_BITS = {"k": 1e3, "m": 1e6, "g": 1e9}
_N = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_COUNT = _N + r"\s*(k|thousand|mn|million|m|bn|billion|b)?\b\s*"
_PER_SEC = r"(?:/|per)\s*s(?:ec(?:ond)?)?"
_QPS = re.compile(_COUNT + rf"(?:qps|rps|tps|req(?:uest)?s?\s*{_PER_SEC})", re.I)
_SIZE = re.compile(_N + rf"\s*(pb|tb|gb|mb|kb)\b(\s*(?:{_PER_SEC}|ps\b))?", re.I)
_BITRATE = re.compile(_N + r"\s*(g|m|k)bps\b", re.I)
_NODES = re.compile(_COUNT + r"(?:servers?|nodes?|machines?|instances?|hosts?)\b", re.I)


@dataclass(frozen=True)
class Inputs:
    dau: float
    reads_per_user: float
    writes_per_user: float
    payload_kb: float
    retention_days: int = 365
    replication: int = 3
    peak: float = 3.0
    node_qps: float = 5000.0

    def validate(self) -> None:
        if self.dau <= 0 or self.payload_kb <= 0:
            raise ValueError("--dau and --payload-kb must be above 0")
        if min(self.reads_per_user, self.writes_per_user) < 0:
            raise ValueError("reads and writes per user cannot be negative")
        if self.retention_days < 1 or self.replication < 1 or self.peak < 1:
            raise ValueError("retention, replication and peak must be at least 1")
        if self.node_qps <= 0:
            raise ValueError("--node-qps must be above 0")


@dataclass(frozen=True)
class Figure:
    key: str
    label: str
    value: float
    kind: str  # qps | bandwidth (bytes/s) | storage (bytes) | servers
    formula: str


def parse_count(raw: str) -> float:
    """``"100M"``, ``"2.5k"``, ``"1,000,000"``, ``"3e6"`` or ``"30L"`` (lakh)
    as a number."""
    mult = {**_MULT, "l": 1e5, "lakh": 1e5, "cr": 1e7, "crore": 1e7}
    m = re.fullmatch(r"\s*([\d.,]+(?:[eE][+-]?\d+)?)\s*([a-zA-Z]*)\s*", str(raw))
    unit = (m.group(2) if m else "").lower()
    if not m or unit not in mult:
        raise ValueError(f"{raw!r} is not a number (try 100M, 2.5k, 3e6, 30L)")
    try:
        return float(m.group(1).replace(",", "")) * mult[unit]
    except ValueError:
        raise ValueError(f"{raw!r} is not a number") from None


def human(value: float) -> str:
    """``12345`` -> ``12.3k``; plain counts with k, M, B suffixes."""
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= div:
            return f"{value / div:.3g}{suf}"
    return f"{value:.3g}"


def human_bytes(value: float) -> str:
    """Decimal bytes: ``1.5e12`` -> ``1.5 TB``."""
    i = 0
    while abs(value) >= 1000 and i < len(_UNITS) - 1:
        value /= 1000
        i += 1
    return f"{value:.3g} {_UNITS[i]}"


def show(f: Figure) -> str:
    if f.kind == "qps":
        return f"{human(f.value)} QPS"
    if f.kind == "bandwidth":
        return f"{human_bytes(f.value)}/s"
    if f.kind == "storage":
        return human_bytes(f.value)
    return f"{int(f.value)}"


def compute(i: Inputs) -> list[Figure]:
    """Every figure with the formula that gave it."""
    i.validate()
    kb = i.payload_kb * 1000
    rq = i.dau * i.reads_per_user / DAY_SECONDS
    wq = i.dau * i.writes_per_user / DAY_SECONDS
    day = i.dau * i.writes_per_user * kb
    peak_all = (rq + wq) * i.peak
    dau, pk, size = human(i.dau), f"{i.peak:g}", f"{i.payload_kb:g} KB"
    reads, writes = f"{i.reads_per_user:g}", f"{i.writes_per_user:g}"
    rows = [
        (
            "read_qps",
            "Read QPS (avg)",
            rq,
            "qps",
            f"{dau} DAU x {reads} reads / 86,400 s",
        ),
        (
            "read_qps_peak",
            "Read QPS (peak)",
            rq * i.peak,
            "qps",
            f"avg read QPS x {pk}",
        ),
        (
            "write_qps",
            "Write QPS (avg)",
            wq,
            "qps",
            f"{dau} DAU x {writes} writes / 86,400 s",
        ),
        (
            "write_qps_peak",
            "Write QPS (peak)",
            wq * i.peak,
            "qps",
            f"avg write QPS x {pk}",
        ),
        ("ingress", "Ingress (avg)", wq * kb, "bandwidth", f"avg write QPS x {size}"),
        ("egress", "Egress (avg)", rq * kb, "bandwidth", f"avg read QPS x {size}"),
        (
            "egress_peak",
            "Egress (peak)",
            rq * kb * i.peak,
            "bandwidth",
            f"avg egress x {pk}",
        ),
        (
            "storage_day",
            "Storage per day",
            day,
            "storage",
            f"{dau} DAU x {writes} writes x {size}",
        ),
        (
            "storage_total",
            f"Storage, {i.retention_days} days x{i.replication}",
            day * i.retention_days * i.replication,
            "storage",
            f"per day x {i.retention_days} days x {i.replication} replicas",
        ),
        (
            "servers",
            "Servers (peak QPS)",
            float(max(1, math.ceil(peak_all / i.node_qps))),
            "servers",
            f"ceil(peak read+write QPS / {human(i.node_qps)} QPS per node)",
        ),
    ]
    return [Figure(*r) for r in rows]


def report(figures: list[Figure]) -> list[str]:
    width = max(len(f.label) for f in figures)
    return [f"{f.label:<{width}}  {show(f):>12}   = {f.formula}" for f in figures]


# ------------------------------------------------------------------ check


def _num(raw: str) -> float:
    return float(raw.replace(",", ""))


def _found(m: re.Match[str], value: float, kind: str) -> tuple[int, dict[str, Any]]:
    return m.start(), {"text": m.group(0).strip(), "value": value, "kind": kind}


def claims(text: str) -> list[dict[str, Any]]:
    """Figures stated in ``text`` as ``{text, value, kind}``, in written order."""
    found: list[tuple[int, dict[str, Any]]] = []
    for m in _QPS.finditer(text):
        v = _num(m.group(1)) * _MULT[(m.group(2) or "").lower()]
        found.append(_found(m, v, "qps"))
    for m in _SIZE.finditer(text):
        v = _num(m.group(1)) * _BYTES[m.group(2).lower()]
        found.append(_found(m, v, "bandwidth" if m.group(3) else "storage"))
    for m in _BITRATE.finditer(text):
        v = _num(m.group(1)) * _BITS[m.group(2).lower()] / 8
        found.append(_found(m, v, "bandwidth"))
    for m in _NODES.finditer(text):
        v = _num(m.group(1)) * _MULT[(m.group(2) or "").lower()]
        found.append(_found(m, v, "servers"))
    return [c for _, c in sorted(found, key=lambda x: x[0])]


def check(
    text: str, figures: list[Figure], tolerance: float = TOLERANCE
) -> list[dict[str, Any]]:
    """Each stated figure against the nearest computed one of its kind.

    ``ok`` is False when even the nearest is more than ``tolerance`` times
    away; a figure of a kind nothing was computed for is ``ok=None``.
    """
    out = []
    for c in claims(text):
        same = [f for f in figures if f.kind == c["kind"] and f.value > 0]
        if not same or c["value"] <= 0:
            out.append({**c, "ok": None, "nearest": None, "ratio": None})
            continue
        near = min(same, key=lambda f: abs(math.log(c["value"] / f.value)))
        ratio = max(c["value"], near.value) / min(c["value"], near.value)
        out.append(
            {
                **c,
                "ok": ratio <= tolerance,
                "nearest": near.key,
                "expected": show(near),
                "ratio": round(ratio, 1),
            }
        )
    return out


_DAU = re.compile(
    _COUNT + r"(?:dau\b|daily (?:active )?users|users (?:a|per) day|active users)",
    re.I,
)
_PER_USER = re.compile(
    _N + r"\s*(reads?|views?|requests?|lookups?|redirects?|fetch(?:es)?|writes?|"
    r"posts?|uploads?|messages?|orders?)\s*(?:per|a|/)\s*(?:user|dau)",
    re.I,
)
_WRITE_WORDS = ("write", "post", "upload", "message", "order")
_PAYLOAD = re.compile(_N + r"\s*(kb|mb|bytes?)\s*(?:per|each|an?|/)\s*"
                      r"(?:item|record|request|object|message|row|entry|post)",
                      re.I)  # fmt: skip


def from_text(text: str) -> Inputs | None:
    """The estimate inputs a candidate stated (daily users and per-user
    reads or writes; payload when given), or None. Lets a design mock check
    the candidate's own arithmetic against what they assumed."""
    m = _DAU.search(text)
    if not m:
        return None
    dau = _num(m.group(1)) * _MULT[(m.group(2) or "").lower()]
    reads = writes = 0.0
    for p in _PER_USER.finditer(text):
        n = _num(p.group(1))
        if p.group(2).lower().startswith(_WRITE_WORDS):
            writes += n
        else:
            reads += n
    if dau <= 0 or reads + writes <= 0:
        return None
    payload_kb = 1.0
    if pm := _PAYLOAD.search(text):
        unit = pm.group(2).lower()
        payload_kb = (
            _num(pm.group(1))
            * (1000 if unit == "mb" else 1)
            / (1000 if unit.startswith("byte") else 1)
        )
    return Inputs(dau, reads, writes, max(payload_kb, 0.001))


def self_check(text: str) -> list[str]:
    """Lines for a mock: the candidate's QPS/storage figures checked against
    their own stated users and rates; empty when nothing to check."""
    inputs = from_text(text)
    if inputs is None:
        return []
    figures = compute(inputs)
    sized = bool(_PAYLOAD.search(text))
    out = []
    for c in check(text, figures):
        if c["ok"] is None or (c["kind"] in ("storage", "bandwidth") and not sized):
            continue
        mark = "ok " if c["ok"] else "OFF"
        out.append(
            f"  {mark} {c['text']:18} expected about {c['expected']} "
            f"({c['ratio']}x away)"
        )
    if out:
        out.insert(
            0,
            f"Your estimates against your own assumptions ({human(inputs.dau)} daily "
            f"users, {inputs.reads_per_user:g} reads and {inputs.writes_per_user:g} "
            "writes each):",
        )
    return out
