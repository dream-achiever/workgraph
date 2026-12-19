# SPDX-License-Identifier: Apache-2.0
"""Ollama vs llama.cpp on the same model file, on this Mac (ADR-0101).

"Should I replace Ollama with llama.cpp?" needs numbers from the developer's
own Mac and models, not a blog post. For every Ollama model stored as a plain
GGUF file, the bench runs the *same file* through both runtimes with the same
prompt, context size and token limit:

- Ollama through its ``/api/chat`` (the model is unloaded before and after);
- a private ``llama-server`` on a free loopback port, started for that model
  and stopped after it (``/v1/chat/completions``, prompt cache off).

Each run measures generation speed (tokens/s), prompt speed (tokens/s), cold
load seconds and peak resident memory of the runtime's process. Every run
starts with a different nonce so neither runtime answers from a prompt cache.
Models Ollama stores in its own format (no GGUF blob, e.g. ``nvfp4``) are
listed as skipped with that reason: llama.cpp cannot load them.

Results append to ``~/.agents/models/runtime-bench/runs.jsonl``; the report
``YYYY-MM-DD.md`` (and ``latest.md``) holds today's table and a verdict over
the last ``VERDICT_DAYS`` days. Model work: the scheduled job uses the model
hours (``--models``); the bench also checks the hours before every model and
stops early, with a partial report, when they close.

Settings: ``"runtime_bench"`` in ``~/.agents/models.json`` (all optional):
``models`` (list), ``runs``, ``max_tokens``, ``ctx``, ``llamacpp_args``
(extra ``llama-server`` flags, e.g. to match ``OLLAMA_FLASH_ATTENTION`` /
``OLLAMA_KV_CACHE_TYPE``: ``["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"]``).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import socket
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.localmodels.runtime import (
    ModelRuntimeError,
    loopback_url,
    require_local_model,
    runtime_url,
)
from workgraph.state import append_text, write_text_atomic

RUNS = 3
MAX_TOKENS = 256
CTX = 8192
MAX_SHARE_OF_RAM = 0.6  # a model larger than this share of RAM is skipped
VERDICT_DAYS = 10
MIN_DAYS = 5  # fewer office days of data: "not enough data yet"
CLEAR_WIN = 1.20  # llama.cpp must be this much faster (or leaner) to matter
START_TIMEOUT_S = 300
CALL_TIMEOUT_S = 600
SAMPLE_EVERY_S = 0.5
BREW_CANDIDATES = ("/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server")
GGUF_MAGIC = b"GGUF"

# long enough to measure prompt speed, asks for a long answer to measure
# generation speed; the nonce goes first so no prompt cache can answer it
PASSAGE = (
    "A hash map stores key-value pairs in an array of buckets. A hash function "
    "turns each key into a bucket index; colliding keys share a bucket through "
    "chaining or open addressing. When the load factor grows past a threshold "
    "the table is resized and every entry is rehashed. "
) * 12
PROMPT = (
    "Run {nonce}. Read this passage:\n\n{passage}\n\nNow explain, in about 400 "
    "words, how a hash map works, why resizing keeps lookups fast on average, "
    "and when a balanced tree is the better choice."
)


@dataclass
class Settings:
    models: list[str] = field(default_factory=list)
    runs: int = RUNS
    max_tokens: int = MAX_TOKENS
    ctx: int = CTX
    llamacpp_args: list[str] = field(default_factory=list)


def load_settings(paths: HubPaths) -> Settings:
    f = paths.agents_dir / "models.json"
    try:
        raw = json.loads(f.read_text()).get("runtime_bench") or {}
    except (OSError, ValueError, AttributeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    s = Settings()
    if isinstance(raw.get("models"), list):
        s.models = [str(m) for m in raw["models"]]
    for key in ("runs", "max_tokens", "ctx"):
        v = raw.get(key)
        if isinstance(v, int) and v > 0:
            setattr(s, key, v)
    if isinstance(raw.get("llamacpp_args"), list):
        s.llamacpp_args = [str(a) for a in raw["llamacpp_args"]]
    return s


def out_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "models" / "runtime-bench"


# ---- which models -----------------------------------------------------------


def blob_path(modelfile: str) -> str:
    """The weights file of an Ollama model: the first ``FROM /abs/path`` line."""
    for line in modelfile.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].upper() == "FROM" and parts[1].startswith("/"):
            return parts[1].strip()
    return ""


def is_gguf(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == GGUF_MAGIC
    except OSError:
        return False


@dataclass
class Candidate:
    name: str
    blob: str = ""
    gb: float = 0.0
    skip: str = ""  # why it is not benched; "" = benched


def candidates(
    tags: list[dict[str, Any]],
    show: Callable[[str], dict[str, Any]],
    settings: Settings,
    ram_bytes: int,
    gguf: Callable[[str], bool] = is_gguf,
) -> list[Candidate]:
    """Every installed model, each either benchable or with the reason not."""
    wanted = set(settings.models)
    out: list[Candidate] = []
    for t in tags:
        name = str(t.get("name") or t.get("model") or "")
        if not name or (wanted and name not in wanted):
            continue
        c = Candidate(name=name, gb=round(int(t.get("size") or 0) / 1e9, 1))
        out.append(c)
        try:
            require_local_model(name)
        except ModelRuntimeError:
            c.skip = "cloud model (not on this Mac)"
            continue
        try:
            info = show(name)
        except ModelRuntimeError as exc:
            c.skip = f"Ollama could not describe it ({exc})"
            continue
        caps = info.get("capabilities")
        if isinstance(caps, list) and caps and "completion" not in caps:
            c.skip = "not a chat model (" + ", ".join(map(str, caps)) + ")"
            continue
        blob = blob_path(str(info.get("modelfile") or ""))
        if not blob or not gguf(blob):
            quant = (info.get("details") or {}).get("quantization_level") or "?"
            c.skip = (
                f"stored in Ollama's own format ({quant}), not GGUF: "
                "llama.cpp cannot load it; a GGUF copy must be downloaded"
            )
            continue
        if ram_bytes and int(t.get("size") or 0) > ram_bytes * MAX_SHARE_OF_RAM:
            c.skip = f"larger than {int(MAX_SHARE_OF_RAM * 100)}% of RAM"
            continue
        c.blob = blob
    return out


# ---- one measurement --------------------------------------------------------


@dataclass
class Run:
    runtime: str  # "ollama" | "llamacpp"
    model: str
    gen_tokens: int = 0
    gen_tps: float = 0.0
    prompt_tokens: int = 0
    prompt_tps: float = 0.0
    load_s: float = 0.0  # cold load; only the first run of a model
    wall_s: float = 0.0
    peak_rss_mb: float = 0.0
    error: str = ""


def _rate(n: int, seconds: float) -> float:
    return round(n / seconds, 1) if seconds > 0 else 0.0


def from_ollama(model: str, r: dict[str, Any], wall_s: float) -> Run:
    """A run from an Ollama ``/api/chat`` reply (durations are nanoseconds)."""
    ns = 1e9
    gen_n = int(r.get("eval_count") or 0)
    pr_n = int(r.get("prompt_eval_count") or 0)
    return Run(
        runtime="ollama",
        model=model,
        gen_tokens=gen_n,
        gen_tps=_rate(gen_n, (r.get("eval_duration") or 0) / ns),
        prompt_tokens=pr_n,
        prompt_tps=_rate(pr_n, (r.get("prompt_eval_duration") or 0) / ns),
        load_s=round((r.get("load_duration") or 0) / ns, 2),
        wall_s=round(wall_s, 2),
    )


def from_llamacpp(model: str, r: dict[str, Any], wall_s: float) -> Run:
    """A run from a ``llama-server`` reply (its ``timings`` block, ms)."""
    t = r.get("timings") or {}
    gen_n = int(
        t.get("predicted_n") or (r.get("usage") or {}).get("completion_tokens") or 0
    )
    pr_n = int(t.get("prompt_n") or (r.get("usage") or {}).get("prompt_tokens") or 0)
    return Run(
        runtime="llamacpp",
        model=model,
        gen_tokens=gen_n,
        gen_tps=_rate(gen_n, (t.get("predicted_ms") or 0) / 1000),
        prompt_tokens=pr_n,
        prompt_tps=_rate(pr_n, (t.get("prompt_ms") or 0) / 1000),
        wall_s=round(wall_s, 2),
    )


# ---- memory ------------------------------------------------------------------

Ps = Callable[[], list[tuple[int, int, int, str]]]  # pid, ppid, rss KB, command


def ps_rows() -> list[tuple[int, int, int, str]]:
    out = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,rss=,command="],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    ).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            rows.append((int(parts[0]), int(parts[1]), int(parts[2] or 0), parts[3]))
    return rows


def ollama_runner_kb(rows: list[tuple[int, int, int, str]]) -> int:
    """Resident KB of the processes ``ollama serve`` started (model runners)."""
    serve = {
        p
        for p, _, _, cmd in rows
        if cmd.split()[:1] and "ollama" in cmd and " serve" in cmd
    }
    return sum(rss for _, ppid, rss, _ in rows if ppid in serve)


def pid_kb(rows: list[tuple[int, int, int, str]], pid: int) -> int:
    return sum(rss for p, _, rss, _ in rows if p == pid)


@contextmanager
def peak_rss(measure: Callable[[], int]) -> Generator[list[int]]:
    """Sample ``measure()`` (KB) in the background; ``box[0]`` is the peak."""
    box = [0]
    stop = threading.Event()

    def loop() -> None:
        while True:
            with suppress(Exception):  # sampling must never break a run
                box[0] = max(box[0], measure())
            if stop.wait(SAMPLE_EVERY_S):
                return

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    try:
        yield box
    finally:
        stop.set()
        th.join(timeout=5)
        with suppress(Exception):
            box[0] = max(box[0], measure())


# ---- HTTP --------------------------------------------------------------------


def post(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read(300).decode(errors="replace")
        raise ModelRuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModelRuntimeError(f"{url}: {exc}") from exc
    return dict(json.loads(body)) if body.strip() else {}


def get_ok(url: str, timeout: float = 2) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return bool(resp.status == 200)
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _get_json(url: str, timeout: float = 10) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return dict(json.loads(resp.read() or b"{}"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise ModelRuntimeError(f"Ollama not reachable at {url}: {exc}") from exc


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def llama_server() -> str:
    found = shutil.which("llama-server")
    if found:
        return found
    return next((p for p in BREW_CANDIDATES if os.path.exists(p)), "")


# ---- the two runtimes ---------------------------------------------------------


def prompt(nonce: str) -> str:
    return PROMPT.format(nonce=nonce, passage=PASSAGE)


@dataclass
class Bench:
    """Everything that touches the outside world is a field, for tests."""

    paths: HubPaths
    settings: Settings
    ollama_url: str = field(default_factory=runtime_url)
    server: str = field(default_factory=llama_server)
    post: Callable[[str, dict[str, Any], float], dict[str, Any]] = post
    get_ok: Callable[[str], bool] = get_ok
    get_json: Callable[[str], dict[str, Any]] = _get_json
    ps: Ps = ps_rows
    spawn: Callable[[list[str]], Any] = lambda argv: subprocess.Popen(
        argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep

    def unload_ollama(self, model: str) -> None:
        # already unloaded or Ollama down: the next call says which
        with suppress(ModelRuntimeError):
            self.post(
                f"{self.ollama_url}/api/generate",
                {"model": model, "keep_alive": 0},
                60,
            )

    def ollama_runs(self, model: str) -> list[Run]:
        s = self.settings
        runs: list[Run] = []
        self.unload_ollama(model)
        with peak_rss(lambda: ollama_runner_kb(self.ps())) as peak:
            for i in range(s.runs):
                payload = {
                    "model": model,
                    "stream": False,
                    "think": False,
                    "messages": [
                        {"role": "user", "content": prompt(f"o{i}-{time.time_ns()}")}
                    ],
                    "options": {
                        "num_predict": s.max_tokens,
                        "num_ctx": s.ctx,
                        "temperature": 0,
                        "seed": 7,
                    },
                }
                t0 = self.clock()
                try:
                    r = self.post(
                        f"{self.ollama_url}/api/chat", payload, CALL_TIMEOUT_S
                    )
                except ModelRuntimeError as exc:
                    if "think" in str(exc).lower():  # model without a thinking switch
                        payload.pop("think")
                        r = self.post(
                            f"{self.ollama_url}/api/chat", payload, CALL_TIMEOUT_S
                        )
                    else:
                        raise
                run = from_ollama(model, r, self.clock() - t0)
                if i:
                    run.load_s = 0.0
                runs.append(run)
        for run in runs:
            run.peak_rss_mb = round(peak[0] / 1024, 1)
        self.unload_ollama(model)
        return runs

    def llamacpp_runs(self, model: str, blob: str) -> list[Run]:
        s = self.settings
        if not self.server:
            raise ModelRuntimeError(
                "llama-server not found: install llama.cpp (`brew install llama.cpp`)"
            )
        port = free_port()
        base = loopback_url(f"http://127.0.0.1:{port}")
        argv = [
            self.server, "-m", blob, "--host", "127.0.0.1", "--port", str(port),
            "-c", str(s.ctx), "-ngl", "all", "-np", "1", "--jinja", "--no-webui",
            *s.llamacpp_args,
        ]  # fmt: skip
        t0 = self.clock()
        proc = self.spawn(argv)
        runs: list[Run] = []
        try:
            with peak_rss(lambda: pid_kb(self.ps(), int(proc.pid))) as peak:
                while not self.get_ok(f"{base}/health"):
                    if proc.poll() is not None:
                        raise ModelRuntimeError(
                            f"llama-server exited ({proc.returncode}) loading {model}"
                        )
                    if self.clock() - t0 > START_TIMEOUT_S:
                        raise ModelRuntimeError(
                            f"llama-server did not load {model} in time"
                        )
                    self.sleep(0.25)
                load_s = round(self.clock() - t0, 2)
                for i in range(s.runs):
                    payload = {
                        "messages": [
                            {
                                "role": "user",
                                "content": prompt(f"l{i}-{time.time_ns()}"),
                            }
                        ],
                        "max_tokens": s.max_tokens,
                        "temperature": 0,
                        "seed": 7,
                        "cache_prompt": False,
                        "chat_template_kwargs": {"enable_thinking": False},
                    }
                    t1 = self.clock()
                    r = self.post(
                        f"{base}/v1/chat/completions", payload, CALL_TIMEOUT_S
                    )
                    run = from_llamacpp(model, r, self.clock() - t1)
                    run.load_s = load_s if i == 0 else 0.0
                    runs.append(run)
            for run in runs:
                run.peak_rss_mb = round(peak[0] / 1024, 1)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        return runs


# ---- summary, verdict and report ----------------------------------------------


def _median(xs: list[float]) -> float:
    xs = [x for x in xs if x > 0]
    return round(statistics.median(xs), 1) if xs else 0.0


def summarise(runs: list[Run]) -> dict[str, dict[str, dict[str, float]]]:
    """model -> runtime -> medians (gen/prompt tokens/s, load s, peak MB)."""
    out: dict[str, dict[str, dict[str, float]]] = {}
    for r in runs:
        if r.error:
            continue
        out.setdefault(r.model, {}).setdefault(r.runtime, {})
    for model, by_rt in out.items():
        for rt in by_rt:
            rs = [
                r for r in runs if r.model == model and r.runtime == rt and not r.error
            ]
            by_rt[rt] = {
                "gen_tps": _median([r.gen_tps for r in rs]),
                "prompt_tps": _median([r.prompt_tps for r in rs]),
                "load_s": _median([r.load_s for r in rs]),
                "peak_mb": _median([r.peak_rss_mb for r in rs]),
            }
    return out


def ratio(a: float, b: float) -> float:
    return round(a / b, 2) if a > 0 and b > 0 else 0.0


def verdict(
    history: list[dict[str, Any]], days: int = VERDICT_DAYS
) -> tuple[str, list[str]]:
    """(headline, per-model lines) over the last ``days`` days with results.

    llama.cpp "wins" a model when its median generation speed is at least
    ``CLEAR_WIN`` times Ollama's, or its peak memory at most 1/CLEAR_WIN of it.
    """
    dates = sorted({h["date"] for h in history if h.get("summary")})[-days:]
    if not dates:
        return "No results yet.", []
    per: dict[str, dict[str, list[float]]] = {}
    for h in history:
        if h.get("date") not in dates:
            continue
        for model, by_rt in (h.get("summary") or {}).items():
            o, lc = by_rt.get("ollama") or {}, by_rt.get("llamacpp") or {}
            g = ratio(lc.get("gen_tps", 0), o.get("gen_tps", 0))
            m = ratio(o.get("peak_mb", 0), lc.get("peak_mb", 0))
            if g:
                d = per.setdefault(model, {"gen": [], "mem": []})
                d["gen"].append(g)
                if m:
                    d["mem"].append(m)
    lines, wins = [], 0
    for model in sorted(per):
        g = _median(per[model]["gen"])
        m = _median(per[model]["mem"])
        win = g >= CLEAR_WIN or m >= CLEAR_WIN
        wins += win
        lines.append(
            f"- `{model}`: llama.cpp generates at {g}x Ollama's speed"
            + (f", Ollama uses {m}x llama.cpp's memory" if m else "")
            + f" ({len(per[model]['gen'])} day(s)) - "
            + ("clear win for llama.cpp" if win else "no clear difference")
        )
    if len(dates) < MIN_DAYS:
        head = f"Not enough data yet ({len(dates)} of {MIN_DAYS} office days)."
    elif per and wins == len(per):
        head = (
            f"llama.cpp is clearly better (>= {CLEAR_WIN}x speed or memory) on every "
            "benched model: switching is worth considering."
        )
    elif wins:
        head = (
            f"llama.cpp clearly wins on {wins} of {len(per)} model(s): "
            "mixed; keep Ollama."
        )
    else:
        head = "No clear win for llama.cpp on any model: keep Ollama."
    return head, lines


def read_history(paths: HubPaths) -> list[dict[str, Any]]:
    f = out_dir(paths) / "runs.jsonl"
    rows = []
    try:
        for line in f.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return rows


def render(day: dict[str, Any], history: list[dict[str, Any]]) -> str:
    head, lines = verdict(history)
    s = day["settings"]
    out = [
        f"# Ollama vs llama.cpp - {day['date']}",
        "",
        f"**Verdict (last {VERDICT_DAYS} days with results):** {head}",
        "",
        *lines,
        "",
        "## Today",
        "",
        f"- Ran {day['started']} to {day['finished']}; {day['power']}.",
        f"- Ollama {day['versions'].get('ollama', '?')}, "
        f"llama-server {day['versions'].get('llamacpp', '?')}.",
        f"- Same GGUF file in both; {s['runs']} runs per runtime, {s['max_tokens']} "
        f"tokens max, context {s['ctx']}, temperature 0, no prompt cache.",
        f"- Extra llama-server flags: `{' '.join(s['llamacpp_args']) or 'none'}`.",
    ]
    if day.get("stopped"):
        out.append(f"- Stopped early: {day['stopped']}.")
    if day.get("busy"):
        out.append(
            f"- Already loaded in Ollama at the start: {', '.join(day['busy'])}."
        )
    out += [
        "",
        "| Model | Runtime | Generate tok/s | Prompt tok/s | Cold load s "
        "| Peak memory MB |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for model, by_rt in sorted((day.get("summary") or {}).items()):
        for rt in ("ollama", "llamacpp"):
            v = by_rt.get(rt)
            if v:
                out.append(
                    f"| `{model}` | {rt} | {v['gen_tps']} | {v['prompt_tps']} | "
                    f"{v['load_s']} | {v['peak_mb']} |"
                )
    errs = [r for r in day.get("runs") or [] if r.get("error")]
    skipped = day.get("skipped") or {}
    if errs or skipped:
        out += ["", "## Not measured", ""]
        out += [f"- `{r['model']}` on {r['runtime']}: {r['error']}" for r in errs]
        out += [f"- `{m}`: {why}" for m, why in sorted(skipped.items())]
    out += [
        "",
        "Peak memory is the resident size of the runtime's process (Ollama's model "
        "runner, or llama-server), sampled every half second; on Apple silicon it "
        "includes the model weights it has touched.",
        "",
    ]
    return "\n".join(out)


def _ollama_version(b: Bench) -> str:
    try:
        return str(b.get_json(f"{b.ollama_url}/api/version").get("version") or "?")
    except ModelRuntimeError:
        return "?"


def _version(argv: list[str]) -> str:
    try:
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=20, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return "?"
    text = (out.stdout + out.stderr).strip().splitlines()
    return text[0][:80] if text else "?"


def run(
    paths: HubPaths,
    bench: Bench | None = None,
    closed: Callable[[], str] | None = None,
    now: Callable[[], dt.datetime] = dt.datetime.now,
    ram_bytes: int | None = None,
    power: str | None = None,
    versions: dict[str, str] | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Bench every candidate model, append the day to the ledger, write the
    report; returns the day record (``report`` = the report path)."""
    from workgraph.agents.localmodels import hours, policy

    settings = load_settings(paths)
    b = bench or Bench(paths, settings)
    settings = b.settings
    closed = closed or (
        lambda: hours.closed_reason(paths) if hours.gated(paths) else ""
    )
    why = closed()
    if why:
        raise ModelRuntimeError(f"not run: {why}")
    if ram_bytes is None:
        ram_bytes = policy.ram_total()
    if power is None:
        p = policy.power_state()
        power = "on AC power" if p.ac else f"on battery {p.battery}%"
        if p.low_power:
            power += ", Low Power Mode"
    if versions is None:
        versions = {
            "ollama": _ollama_version(b),
            "llamacpp": _version([b.server or "llama-server", "--version"]),
        }
    started = now()
    day: dict[str, Any] = {
        "v": 1,
        "date": started.date().isoformat(),
        "started": started.strftime("%H:%M"),
        "settings": asdict(settings),
        "power": power,
        "versions": versions,
        "runs": [],
        "skipped": {},
    }
    tags = list(b.get_json(f"{b.ollama_url}/api/tags").get("models") or [])
    try:
        loaded = b.get_json(f"{b.ollama_url}/api/ps").get("models") or []
        day["busy"] = [str(m.get("name")) for m in loaded if m.get("name")]
    except ModelRuntimeError:
        day["busy"] = []
    cands = candidates(
        tags,
        lambda n: b.post(f"{b.ollama_url}/api/show", {"model": n}, 30),
        settings,
        ram_bytes,
    )
    runs: list[Run] = []
    for c in cands:
        if c.skip:
            day["skipped"][c.name] = c.skip
            continue
        why = closed()
        if why:
            day["stopped"] = why
            break
        log(f"bench {c.name} ({c.gb} GB): Ollama...")
        try:
            runs += b.ollama_runs(c.name)
        except ModelRuntimeError as exc:
            runs.append(Run("ollama", c.name, error=str(exc)[:200]))
        log(f"bench {c.name}: llama.cpp...")
        try:
            runs += b.llamacpp_runs(c.name, c.blob)
        except ModelRuntimeError as exc:
            runs.append(Run("llamacpp", c.name, error=str(exc)[:200]))
    day["runs"] = [asdict(r) for r in runs]
    day["summary"] = summarise(runs)
    day["finished"] = now().strftime("%H:%M")
    d = out_dir(paths)
    d.mkdir(parents=True, exist_ok=True)
    append_text(d / "runs.jsonl", json.dumps(day) + "\n")
    text = render(day, read_history(paths))
    report = d / f"{day['date']}.md"
    write_text_atomic(report, text)
    write_text_atomic(d / "latest.md", text)
    day["report"] = str(report)
    return day
