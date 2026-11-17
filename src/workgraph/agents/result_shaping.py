# SPDX-License-Identifier: Apache-2.0
"""Result shaping for oversized MCP tool results (plan v4 E15, ADR-0067).

Rules are data, in ``~/.agents/result-shaping.json``::

    {"servers": {
        "ci-server": {
            "get_pipeline": {"fields": ["jobs[].name", "jobs[].status"],
                             "max_items": 50, "max_bytes": 20000},
            "*": {"max_bytes": 60000}},
        "*": {"*": {"max_bytes": 200000}}}}

The relay (``mcp_proxy.Relay``) applies the rule of the called tool to its
result before the client sees it:

- ``fields``: an allow-list of JSON paths (``a.b``, ``items[].name``,
  ``[].id`` for a top-level list) kept from JSON text content and from
  ``structuredContent``; everything else is dropped.
- ``max_items``: every list longer than this is cut to this many items.
- ``max_bytes``: text content is cut to this many bytes in total.

When anything was cut, the full result is stored locally (mode 600, under
``~/.local/state/workgraph/mcp-results/``) and a note at the end of the
result says how to fetch more (``workgraph agents mcp result ID --path P``).
Each cut is logged to ``shaping.jsonl`` there; ``agents gate report`` lists
the tools cut most often so the rules can be tuned.

A server's results are shaped whenever it runs through the relay: production
servers (read-only proxy), ``gate: true`` servers, ``agents mcp wrap``, and
servers whose risk block says ``"shape": true``.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

RULE_KEYS = ("fields", "max_items", "max_bytes")


def rules_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "result-shaping.json"


def store_dir(paths: HubPaths) -> Path:
    return paths.home / ".local" / "state" / "workgraph" / "mcp-results"


def log_path(paths: HubPaths) -> Path:
    return store_dir(paths) / "shaping.jsonl"


def validate_rule(rule: Any) -> dict[str, Any]:
    if not isinstance(rule, dict):
        raise ValueError("a rule must be an object")
    unknown = set(rule) - set(RULE_KEYS)
    if unknown:
        raise ValueError(f"unknown rule keys: {', '.join(sorted(unknown))}")
    fields_ = rule.get("fields")
    if fields_ is not None and not (
        isinstance(fields_, list) and all(isinstance(f, str) and f for f in fields_)
    ):
        raise ValueError("fields must be a list of JSON paths")
    for key in ("max_items", "max_bytes"):
        value = rule.get(key)
        if value is not None and (not isinstance(value, int) or value < 1):
            raise ValueError(f"{key} must be a positive integer")
    return rule


def load_rules(paths: HubPaths, server: str) -> dict[str, dict[str, Any]]:
    """Tool -> rule for one server (server rules over ``*`` rules).

    A broken file is reported on stderr and ignored: results pass unshaped.
    """
    try:
        raw = json.loads(rules_path(paths).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        print(f"result shaping: {rules_path(paths)}: {exc}", file=sys.stderr)
        return {}
    servers = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(servers, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key in ("*", server):
        block = servers.get(key)
        if not isinstance(block, dict):
            continue
        for tool, rule in block.items():
            try:
                out[str(tool)] = validate_rule(rule)
            except ValueError as exc:
                print(f"result shaping: {key}.{tool}: {exc}", file=sys.stderr)
    return out


# ---- JSON paths ----------------------------------------------------------------------
def _parse(path: str) -> list[tuple[str, bool]]:
    segs = []
    for part in path.split("."):
        if part.endswith("[]"):
            segs.append((part[:-2], True))
        else:
            segs.append((part, False))
    return segs


def _pick(value: Any, segs: list[tuple[str, bool]]) -> tuple[bool, Any]:
    if not segs:
        return True, value
    key, is_list = segs[0]
    if key:
        if not isinstance(value, dict) or key not in value:
            return False, None
        child = value[key]
    else:
        child = value
    if not is_list:
        found, picked = _pick(child, segs[1:])
        return (True, {key: picked}) if found and key else (found, picked)
    if not isinstance(child, list):
        return False, None
    items = []
    for element in child:
        found, picked = _pick(element, segs[1:])
        items.append(picked if found else {})
    return True, ({key: items} if key else items)


def _merge(a: Any, b: Any) -> Any:
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = _merge(out[k], v) if k in out else v
        return out
    if isinstance(a, list) and isinstance(b, list):
        return (
            [_merge(x, y) for x, y in zip(a, b, strict=False)]
            + a[len(b) :]
            + b[len(a) :]
        )
    return b


def project(value: Any, paths_: list[str]) -> Any:
    """Keep only the given JSON paths of ``value``."""
    out: Any = None
    for path in paths_:
        found, picked = _pick(value, _parse(path))
        if found:
            out = picked if out is None else _merge(out, picked)
    return {} if out is None and isinstance(value, dict) else out


def cap_lists(value: Any, max_items: int) -> tuple[Any, int]:
    """Cut every list to ``max_items``; return the value and items dropped."""
    if isinstance(value, list):
        dropped = max(0, len(value) - max_items)
        kept, more = [], 0
        for item in value[:max_items]:
            new, n = cap_lists(item, max_items)
            kept.append(new)
            more += n
        return kept, dropped + more
    if isinstance(value, dict):
        out, total = {}, 0
        for k, v in value.items():
            out[k], n = cap_lists(v, max_items)
            total += n
        return out, total
    return value, 0


# ---- shaping -------------------------------------------------------------------------
@dataclass
class Shaped:
    changed: bool = False
    reasons: list[str] = field(default_factory=list)
    original_bytes: int = 0
    shaped_bytes: int = 0
    result_id: str = ""


def _size(obj: Any) -> int:
    return len(json.dumps(obj, separators=(",", ":")).encode())


def _shape_json(value: Any, rule: dict[str, Any], reasons: list[str]) -> Any:
    if rule.get("fields"):
        new = project(value, list(rule["fields"]))
        if new != value:
            reasons.append("fields")
        value = new
    if rule.get("max_items"):
        value, dropped = cap_lists(value, int(rule["max_items"]))
        if dropped:
            reasons.append(f"max_items={rule['max_items']} ({dropped} dropped)")
    return value


def shape_result(result: dict[str, Any], rule: dict[str, Any]) -> list[str]:
    """Shape ``result`` in place; return the reasons (empty: unchanged)."""
    reasons: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if not (isinstance(item, dict) and isinstance(item.get("text"), str)):
                continue
            if not (rule.get("fields") or rule.get("max_items")):
                break
            try:
                parsed = json.loads(item["text"])
            except ValueError:
                continue
            local: list[str] = []
            new = _shape_json(parsed, rule, local)
            if local:
                item["text"] = json.dumps(new, separators=(",", ":"))
                reasons += [r for r in local if r not in reasons]
    sc = result.get("structuredContent")
    if isinstance(sc, (dict, list)) and (rule.get("fields") or rule.get("max_items")):
        local = []
        new = _shape_json(sc, rule, local)
        if local:
            result["structuredContent"] = new
            reasons += [r for r in local if r not in reasons]
    cap = rule.get("max_bytes")
    if cap and isinstance(content, list):
        used, cut = 0, False
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                data = item["text"].encode()
                room = max(0, int(cap) - used)
                if len(data) > room:
                    item["text"] = data[:room].decode("utf-8", "ignore")
                    cut = True
                used += min(len(data), room)
        if cut:
            reasons.append(f"max_bytes={cap}")
    return reasons


@dataclass
class Shaper:
    """Per-relay shaping: rules for one server, the store and the log."""

    paths: HubPaths
    server: str
    rules: dict[str, dict[str, Any]]
    clock: Any = time.time

    @classmethod
    def load(cls, paths: HubPaths, server: str) -> Shaper | None:
        rules = load_rules(paths, server)
        return cls(paths, server, rules) if rules else None

    def rule_for(self, tool: str) -> dict[str, Any] | None:
        return self.rules.get(tool) or self.rules.get("*")

    def apply(self, tool: str, result: Any) -> Shaped:
        """Shape a tools/call result in place (never raises)."""
        rule = self.rule_for(tool)
        if rule is None or not isinstance(result, dict):
            return Shaped()
        try:
            original = json.loads(json.dumps(result))
            reasons = shape_result(result, rule)
            if not reasons:
                return Shaped()
            shaped = Shaped(True, reasons, _size(original))
            shaped.result_id = self._store(tool, original)
            note = (
                f"[workgraph proxy: result shaped ({'; '.join(reasons)}); "
                f"full result {shaped.original_bytes} bytes stored as "
                f"{shaped.result_id}. Fetch more: workgraph agents mcp result "
                f"{shaped.result_id} --path PATH --offset N]"
            )
            content = result.setdefault("content", [])
            if isinstance(content, list):
                content.append({"type": "text", "text": note})
            shaped.shaped_bytes = _size(result)
            self._log(tool, shaped)
            return shaped
        except (OSError, ValueError, TypeError) as exc:
            print(f"result shaping {self.server}.{tool}: {exc}", file=sys.stderr)
            return Shaped()

    def _store(self, tool: str, original: Any) -> str:
        rid = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock())) + (
            "-" + secrets.token_hex(4)
        )
        folder = store_dir(self.paths)
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        record = {"server": self.server, "tool": tool, "result": original}
        fd, tmp = tempfile.mkstemp(prefix=".r.", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        os.chmod(tmp, 0o600)
        os.replace(tmp, folder / f"{rid}.json")
        return rid

    def _log(self, tool: str, shaped: Shaped) -> None:
        line = {
            "ts": self.clock(),
            "server": self.server,
            "tool": tool,
            "id": shaped.result_id,
            "reasons": shaped.reasons,
            "original_bytes": shaped.original_bytes,
            "shaped_bytes": shaped.shaped_bytes,
        }
        path = log_path(self.paths)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")


# ---- report and fetch ----------------------------------------------------------------
def cut_counts(
    paths: HubPaths, since_s: float, now: float | None = None
) -> list[dict[str, Any]]:
    """Tools whose results were cut in the window, most often first."""
    now = time.time() if now is None else now
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        lines = log_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or now - float(rec.get("ts", 0)) > since_s:
            continue
        key = (str(rec.get("server", "?")), str(rec.get("tool", "?")))
        row = rows.setdefault(
            key, {"server": key[0], "tool": key[1], "cuts": 0, "bytes_saved": 0}
        )
        row["cuts"] += 1
        row["bytes_saved"] += max(
            0, int(rec.get("original_bytes", 0)) - int(rec.get("shaped_bytes", 0))
        )
    return sorted(rows.values(), key=lambda r: (-r["cuts"], -r["bytes_saved"]))


def load_stored(paths: HubPaths, rid: str) -> dict[str, Any]:
    if not rid or "/" in rid or rid.startswith("."):
        raise ValueError(f"bad result id {rid!r}")
    try:
        data = json.loads(
            (store_dir(paths) / f"{rid}.json").read_text(encoding="utf-8")
        )
    except FileNotFoundError as exc:
        raise ValueError(f"no stored result {rid!r}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"stored result {rid!r} is not an object")
    return data


def view(record: dict[str, Any], path: str = "") -> str:
    """The stored result, or one JSON path of its (parsed) text content."""
    result = record.get("result")
    if not path:
        return json.dumps(result, indent=2)
    values: list[Any] = []
    if isinstance(result, dict):
        if isinstance(result.get("structuredContent"), (dict, list)):
            values.append(result["structuredContent"])
        for item in result.get("content") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                try:
                    values.append(json.loads(item["text"]))
                except ValueError:
                    continue
    picked = [project(v, [path]) for v in values]
    picked = [p for p in picked if p not in (None, {}, [])]
    return json.dumps(picked[0] if len(picked) == 1 else picked, indent=2)


def cmd_result(args: Any, paths: HubPaths) -> int:
    if args.list or not args.id:
        rows = []
        folder = store_dir(paths)
        for file in (
            sorted(folder.glob("*.json"), reverse=True)[:20] if folder.is_dir() else []
        ):
            rows.append(file.stem)
        print("\n".join(rows) if rows else "no stored results")
        return 0
    try:
        text = view(load_stored(paths, args.id), args.path)
    except ValueError as exc:
        print(f"mcp result: {exc}", file=sys.stderr)
        return 1
    data = text.encode()
    start = max(0, int(args.offset))
    chunk = data[start : start + max(1, int(args.limit))]
    sys.stdout.write(chunk.decode("utf-8", "ignore"))
    if start + len(chunk) < len(data):
        end = start + len(chunk)
        sys.stdout.write(f"\n[{len(data) - end} more bytes: --offset {end}]")
    sys.stdout.write("\n")
    return 0
