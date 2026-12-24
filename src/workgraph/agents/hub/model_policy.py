# SPDX-License-Identifier: Apache-2.0
"""What may be installed and used: licence, size budget, power (ADR-0061).

Settings live in ``~/.agents/models.json`` (all optional)::

    {"max_model_gb": 8,                       # default: a third of RAM
     "accept_licences": ["llama-community"],  # non-free licences you accept
     "routes": {"summarise": "qwen3.5:4b"},   # pin a model to a task kind
     "disabled_kinds": ["draft"],             # never delegate these
     "battery": "small",                      # small | normal | off
     "runtime": "ollama",                     # ollama | lmstudio | llamacpp
     "url": "http://127.0.0.1:1234",          # default: the runtime's own port
     "licences": {"qwen3-4b": "apache-2.0"}}  # LM Studio/llama.cpp report none
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

FREE_LICENCES = ("apache-2.0", "mit", "bsd")
_LICENCE_TEXT = (
    ("apache-2.0", re.compile(r"Apache License[\s,]*Version 2\.0", re.I)),
    (
        "mit",
        re.compile(
            r"\bMIT License\b|Permission is hereby granted, free of charge", re.I
        ),
    ),
    (
        "bsd",
        re.compile(
            r"\bBSD\b.{0,40}License|Redistribution and use in source and binary",
            re.I | re.S,
        ),
    ),
    ("llama-community", re.compile(r"LLAMA [\d.]+ COMMUNITY LICENSE", re.I)),
    ("gemma", re.compile(r"Gemma Terms of Use", re.I)),
)


def classify_licence(text: str, declared: str = "") -> str:
    """A short licence id from a model card field or licence text, else ``unknown``."""
    declared = declared.strip().lower()
    if declared:
        return "bsd" if declared.startswith("bsd") else declared
    for lid, rx in _LICENCE_TEXT:
        if rx.search(text or ""):
            return lid
    return "unknown"


def licence_of(show: dict[str, Any]) -> str:
    info = show.get("model_info") or {}
    return classify_licence(
        str(show.get("license") or ""), str(info.get("general.license") or "")
    )


@dataclass
class Settings:
    max_model_gb: float
    accept_licences: list[str] = field(default_factory=list)
    routes: dict[str, str] = field(default_factory=dict)
    disabled_kinds: list[str] = field(default_factory=list)
    battery: str = "small"
    runtime: str = "ollama"
    url: str = ""
    licences: dict[str, str] = field(default_factory=dict)
    memory: dict[str, Any] = field(default_factory=dict)  # localmodels.memory

    def licence_ok(self, licence: str) -> bool:
        return licence in FREE_LICENCES or licence in self.accept_licences


def settings_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "models.json"


def load_settings(paths: HubPaths, ram_bytes: int | None = None) -> Settings:
    path = settings_path(paths)
    data: dict[str, Any] = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError(f"{path} must be a JSON object")
    ram = ram_bytes if ram_bytes is not None else ram_total()
    default_gb = round(ram / 3 / 1e9, 1) if ram else 8.0
    battery = str(data.get("battery", "small"))
    if battery not in ("small", "normal", "off"):
        raise ValueError("models.json battery must be small, normal or off")
    return Settings(
        max_model_gb=float(data.get("max_model_gb") or default_gb),
        accept_licences=[str(x).lower() for x in data.get("accept_licences") or []],
        routes={str(k): str(v) for k, v in (data.get("routes") or {}).items()},
        disabled_kinds=[str(x) for x in data.get("disabled_kinds") or []],
        battery=battery,
        runtime=str(data.get("runtime") or "ollama"),
        url=str(data.get("url") or ""),
        licences={
            str(k): str(v).lower() for k, v in (data.get("licences") or {}).items()
        },
        memory=data["memory"] if isinstance(data.get("memory"), dict) else {},
    )


# ---- machine facts (macOS; neutral values elsewhere) ---------------------------
def _out(argv: list[str]) -> str:
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def ram_total() -> int:
    if sys.platform != "darwin":
        return 0
    raw = _out(["/usr/sbin/sysctl", "-n", "hw.memsize"]).strip()
    return int(raw) if raw.isdigit() else 0


@dataclass(frozen=True, slots=True)
class Power:
    ac: bool
    low_power: bool
    battery: str

    @property
    def constrained(self) -> bool:
        return not self.ac or self.low_power


def parse_power(batt: str, pm: str) -> Power:
    pct = re.search(r"(\d+)%", batt)
    return Power(
        ac="AC Power" in batt or "Battery Power" not in batt,
        low_power=bool(re.search(r"lowpowermode\s+1", pm)),
        battery=pct.group(1) if pct else "?",
    )


# ---- memory (ADR-0112): read here, below both the schedule and localmodels
DEFAULT_HEADROOM_GB = 2.0
_VM_LINE = re.compile(r"^Pages (free|inactive|speculative):\s+(\d+)\.", re.M)
_PAGE = re.compile(r"page size of (\d+) bytes")


@dataclass
class MemorySettings:
    headroom_gb: float = DEFAULT_HEADROOM_GB
    smaller: dict[str, str] = field(default_factory=dict)


def memory_settings(paths: HubPaths) -> MemorySettings:
    """``memory`` in models.json; a missing or broken file gives the defaults."""
    try:
        raw = load_settings(paths, ram_bytes=0).memory
    except (OSError, ValueError):
        raw = {}
    try:
        headroom = float(raw.get("headroom_gb", DEFAULT_HEADROOM_GB))
    except (TypeError, ValueError):
        headroom = DEFAULT_HEADROOM_GB
    smaller = raw.get("smaller")
    smaller = smaller if isinstance(smaller, dict) else {}
    return MemorySettings(
        headroom_gb=max(0.0, headroom),
        smaller={str(k): str(v) for k, v in smaller.items() if v},
    )


def parse_vm_stat(text: str) -> int | None:
    """Bytes the kernel can hand out now: free + inactive + speculative pages."""
    page = _PAGE.search(text)
    pages = {k: int(v) for k, v in _VM_LINE.findall(text)}
    if not page or "free" not in pages:
        return None
    return sum(pages.values()) * int(page.group(1))


def free_bytes() -> int | None:
    """Memory available to a new model now (macOS ``vm_stat``); ``None`` when
    unknown (another system, or vm_stat failed): the gate then lets it run."""
    try:
        out = subprocess.run(
            ["/usr/bin/vm_stat"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_vm_stat(out)


def power_state() -> Power:
    if sys.platform != "darwin":
        return Power(True, False, "?")
    return parse_power(
        _out(["/usr/bin/pmset", "-g", "batt"]), _out(["/usr/bin/pmset", "-g"])
    )


def free_disk(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def models_dir() -> Path:
    import os

    return Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
