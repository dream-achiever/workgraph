# SPDX-License-Identifier: Apache-2.0
"""One sync: fetch what is new from each site, then rewrite the report."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from workgraph import featurelog
from workgraph.agents.career.coding import cadence, explain, report
from workgraph.agents.career.coding import store as cstore
from workgraph.agents.career.coding.atcoder import AtCoder
from workgraph.agents.career.coding.codeforces import Codeforces
from workgraph.agents.career.coding.leetcode import HOST, LeetCode
from workgraph.agents.career.coding.mistakes import FAIL
from workgraph.agents.career.coding.net import (
    Client,
    SiteError,
    Transport,
    urllib_transport,
)
from workgraph.agents.career.store import now_iso
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

Log = Callable[[str], None]
CookieFn = Callable[[str, str], dict[str, str]]


class NeedsYou(RuntimeError):
    """A step only the developer can do (sign in, allow the Keychain)."""


def browser_cookies(paths: HubPaths, log: Log) -> CookieFn:
    cookies = feature_hooks.load("study.cookies")

    def get(host: str, profile: str) -> dict[str, str]:
        return cast(
            "dict[str, str]", cookies.for_host(paths.home, host, profile, log=log)
        )

    return get


@dataclass
class Result:
    synced: bool
    reason: str
    mode: str
    new: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    report: Path | None = None


def run(
    paths: HubPaths,
    cfg: cstore.CodingConfig,
    *,
    scheduled: bool = False,
    force: bool = False,
    log: Log = lambda m: None,
    transport: Transport = urllib_transport,
    cookie_fn: CookieFn | None = None,
    pace_s: float = 1.0,
    now: int | None = None,
) -> Result:
    now = int(now or time.time())
    state = cstore.load_state(paths)
    client = Client(transport, pace_s=pace_s)
    decision = cadence.decide(state, cfg, now)
    if scheduled and not force and not decision.due and decision.mode == "monthly":
        decision = cadence.decide(state, cfg, now, _probe(client, cfg, state, log))
    if scheduled and not force and not decision.due:
        return Result(False, decision.reason, decision.mode)
    res = Result(True, "forced" if force else decision.reason, decision.mode)
    cookie_fn = cookie_fn or browser_cookies(paths, log)
    if cfg.leetcode:
        try:
            res.new["leetcode"] = _leetcode(paths, cfg, client, cookie_fn, state, log)
        except SiteError as exc:
            res.errors.append(str(exc))
    if cfg.codeforces_handle:
        try:
            res.new["codeforces"] = _codeforces(paths, cfg, client, state)
        except SiteError as exc:
            res.errors.append(str(exc))
    if cfg.atcoder_user:
        try:
            res.new["atcoder"] = _atcoder(paths, cfg, client)
        except SiteError as exc:
            res.errors.append(str(exc))
    if len(res.errors) == len(cfg.enabled_sites()) and res.errors:
        state["last_error"] = res.errors[0]
        cstore.save_state(paths, state)
        if any("sign in" in e or "Keychain" in e for e in res.errors):
            raise NeedsYou(res.errors[0])
        raise SiteError("; ".join(res.errors))
    latest = _latest_ts(paths)
    state.update(
        {
            "last_sync_ts": now,
            "last_sync": now_iso(),
            "latest_ts": latest,
            "mode": cadence.mode_for(latest, now, cfg),
            "last_error": "; ".join(res.errors),
            "requests": client.requests,
        }
    )
    res.mode = state["mode"]
    cstore.save_state(paths, state)
    res.report = report.write(paths, cfg, now)
    return res


def _probe(
    client: Client, cfg: cstore.CodingConfig, state: dict[str, Any], log: Log
) -> int:
    """Newest public submission time on any site; 0 when unknown."""
    best = 0
    user = str(state.get("leetcode_user") or "")
    try:
        if cfg.leetcode and user:
            best = max(best, LeetCode(client).latest_public(user))
        if cfg.codeforces_handle:
            best = max(best, Codeforces(client, cfg.codeforces_handle).latest_public())
        if cfg.atcoder_user:
            ac = AtCoder(client, cfg.atcoder_user)
            best = max(best, ac.latest_public(int(state.get("latest_ts") or 0)))
    except SiteError as exc:
        log(f"coding: activity check failed ({exc}); trying again tomorrow")
    return best


@featurelog.feature("leetcode")
def _leetcode(
    paths: HubPaths,
    cfg: cstore.CodingConfig,
    client: Client,
    cookie_fn: CookieFn,
    state: dict[str, Any],
    log: Log,
) -> int:
    jar = cookie_fn(HOST, cfg.profile)
    if not jar.get("LEETCODE_SESSION"):
        raise SiteError(
            "leetcode: no sign-in cookie found. Sign in to leetcode.com in your "
            "browser (profile: " + (cfg.profile or "any") + ") and allow the "
            "Keychain prompt (Always Allow for the monthly job), then sync"
        )
    lc = LeetCode(client, jar)
    user, premium = lc.whoami()
    state["leetcode_user"] = user
    doc = cstore.load(paths, "leetcode", "submissions")
    items: dict[str, Any] = doc.get("items") or {}
    new = lc.submissions(set(items), log)
    for s in new:
        items[s["id"]] = {**s, "site": "leetcode"}
    cstore.save(paths, "leetcode", "submissions", {"items": items})
    log(f"leetcode: {len(new)} new submissions ({len(items)} in total)")
    cstore.save(paths, "leetcode", "catalog", {"items": lc.catalog(log)})
    details = cstore.load(paths, "leetcode", "details")
    got: dict[str, Any] = details.get("items") or {}
    for sid in _failures_to_explain(items, got)[: cfg.details_per_sync]:
        try:
            got[sid] = lc.details(sid)
        except SiteError as exc:
            log(f"leetcode: details of {sid} skipped ({exc})")
            break
    cstore.save(paths, "leetcode", "details", {"items": got})
    _code_pairs(paths, cfg, lc, items, log)
    prof = {"username": user, "premium": premium, **lc.contest(user)}
    cstore.save(paths, "leetcode", "profile", prof)
    return len(new)


def _failures_to_explain(items: dict[str, Any], have: dict[str, Any]) -> list[str]:
    """The newest failure of each problem first, then older ones, newest first."""
    fails = sorted(
        (s for s in items.values() if s["status"] in FAIL), key=lambda s: -int(s["ts"])
    )
    seen: set[str] = set()
    first: list[str] = []
    rest: list[str] = []
    for s in fails:
        if s["id"] in have:
            seen.add(s["slug"])
            continue
        (rest if s["slug"] in seen else first).append(s["id"])
        seen.add(s["slug"])
    return first + rest


def _code_pairs(
    paths: HubPaths,
    cfg: cstore.CodingConfig,
    lc: LeetCode,
    items: dict[str, Any],
    log: Log,
) -> None:
    """Your failed and accepted code for the problems a note can explain."""
    doc = cstore.load(paths, "leetcode", "code")
    code: dict[str, Any] = doc.get("items") or {}
    statements: dict[str, str] = doc.get("statements") or {}
    budget = cfg.code_per_sync
    for pair in explain.pairs(list(items.values()), set(cstore.load_notes(paths))):
        if budget <= 0:
            break
        for s in (pair.failed, pair.accepted):
            if s["id"] in code or budget <= 0:
                continue
            try:
                got = lc.code(s["id"])
            except SiteError as exc:
                log(f"leetcode: code of {s['id']} skipped ({exc})")
                budget = 0
                break
            budget -= 1
            statements.setdefault(s["slug"], got.pop("statement", ""))
            code[s["id"]] = got
    cstore.save(paths, "leetcode", "code", {"items": code, "statements": statements})


@featurelog.feature("atcoder")
def _atcoder(paths: HubPaths, cfg: cstore.CodingConfig, client: Client) -> int:
    ac = AtCoder(client, cfg.atcoder_user)
    doc = cstore.load(paths, "atcoder", "submissions")
    items: dict[str, Any] = doc.get("items") or {}
    since = max((int(s.get("ts") or 0) for s in items.values()), default=0)
    new = ac.submissions(set(items), since)
    for s in new:
        items[s["id"]] = {**s, "site": "atcoder"}
    cstore.save(paths, "atcoder", "submissions", {"items": items})
    catalog: dict[str, Any] = (
        cstore.load(paths, "atcoder", "catalog").get("items") or {}
    )
    missing = {s["slug"] for s in items.values()} - set(catalog)
    if missing:
        catalog.update(ac.catalog(missing))
        for s in items.values():
            s["title"] = (catalog.get(s["slug"]) or {}).get("title") or s["title"]
        cstore.save(paths, "atcoder", "submissions", {"items": items})
        cstore.save(paths, "atcoder", "catalog", {"items": catalog})
    cstore.save(paths, "atcoder", "profile", {"user": cfg.atcoder_user})
    return len(new)


@featurelog.feature("codeforces")
def _codeforces(
    paths: HubPaths, cfg: cstore.CodingConfig, client: Client, state: dict[str, Any]
) -> int:
    cf = Codeforces(client, cfg.codeforces_handle)
    doc = cstore.load(paths, "codeforces", "submissions")
    items: dict[str, Any] = doc.get("items") or {}
    new, catalog = cf.submissions(set(items))
    for s in new:
        items[s["id"]] = {**s, "site": "codeforces"}
    cstore.save(paths, "codeforces", "submissions", {"items": items})
    cstore.save(paths, "codeforces", "catalog", {"items": catalog})
    cstore.save(
        paths, "codeforces", "profile", {"handle": cfg.codeforces_handle, **cf.rating()}
    )
    return len(new)


def _latest_ts(paths: HubPaths) -> int:
    best = 0
    for site in cstore.SITES:
        items = cstore.load(paths, site, "submissions").get("items") or {}
        best = max([best, *(int(s.get("ts") or 0) for s in items.values())])
    return best
