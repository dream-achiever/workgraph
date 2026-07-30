# Investigation 028 — exception-handling audit (all broad-catch sites, source-verified)

| Field | Value |
|-------|-------|
| Status | **Audit complete.** 21 `except Exception` sites (11 files) + 1 `except OSError: pass` all classified **Correct as-is** — each matches an established isolation-boundary or cleanup-then-reraise pattern, every one logs or re-raises (no silently discarded exception). **One genuine gap found by tracing outward, not among the known 21**: three `EventBus.publish()` call sites in `DiscoveryService.reconcile()` and one in `Scheduler.tick()` have no exception boundary anywhere in their call path up to the process entrypoint — asymmetric with the sibling `_on_git_event()` method in the same class, which wraps the identical call. Currently latent (no shipped subscriber triggers it), not hypothetical (the call chain and its absence of any `except` is real, read from source) |
| Date | 2026-07-30 |
| Scope | Classify every broad exception-catch site in `src/`; hunt for genuine gaps (uncaught failure-prone operations) by tracing call chains, not just re-listing the known 21. No code changes to exception-handling logic — classification only, fix scoped to a follow-up prompt |
| Related | [ADR-0002](../architecture/adr/0002-plugin-model.md) (isolation-boundary precedent), [RISKS.md](../architecture/RISKS.md) R1 (plugin-crash isolation, same pattern family), new **R26** (this investigation's finding) |
| Method | Re-ran the baseline greps against current source (not trusted from the prompt); read every one of the 21 sites plus the 1 `pass` site in full surrounding context; traced `EventBus.publish()`/`bus.subscribe()` call graphs end-to-end (not limited to the 21 known sites) to find operations with no exception boundary anywhere in their call path, confirming reachability (or non-reachability) from `src/workgraph/__main__.py`'s process entrypoint |
| Next free ID at start | Investigation 028; RISKS.md next free ID R26 (confirmed: R25 is the highest existing row) |

## Step 1 — Re-enumeration (baseline re-confirmed)

```
$ grep -rn "except:" src/          → 0 matches (bare except, confirmed absent)
$ grep -rln "except Exception" src/  → 11 files, matches the prompt's list exactly
$ grep -rn "except Exception" src/   → 21 matches, matches the prompt's count exactly
```

No bare `except:` anywhere. No second `except ... pass` site beyond `plugins/sync_state.py:86-87` — confirmed by grepping every `except` clause in the tree (not just `except Exception`) for a following bare `pass`; only that one match.

**Discarded-exception-variable check** (a distinct, worse pattern than a broad type alone — binding `as exc` and never using it): none found. Every one of the 21 sites either (a) calls `logger.exception(...)` — which captures the full traceback via `sys.exc_info()` regardless of whether `exc` is separately bound — or (b) explicitly interpolates `exc` into an error message/result payload, or (c) re-raises after cleanup (`raise` with no argument, full exception unchanged). `events/__init__.py:62` is the one nuanced case: `except Exception as exc: errors.append(exc)` has no log call *at that line*, but `exc` is not discarded — it is collected into `errors` and surfaces via a re-raised `HandlerError(event, errors)` two lines later (see its own row below).

## Step 2 — Classification (all 22 sites)

| File:line | Exception type(s) caught | Logged? | Scope | Matches ADR-0002 precedent? | Verdict |
|---|---|---|---|---|---|
| `ipc.py:174` | `Exception as exc` | `logger.exception` + `exc` in response payload | One IPC handler call | Yes | **Correct as-is** (reference site) |
| `watch.py:161` | `Exception` | `logger.exception` | One shutdown step (IPC stop) | Yes — best-effort-cleanup variant | **Correct as-is** |
| `watch.py:166` | `Exception` | `logger.exception` | One shutdown step (discovery stop) | Yes | **Correct as-is** |
| `watch.py:170` | `Exception` | `logger.exception` | One shutdown step (worker pool shutdown) | Yes | **Correct as-is** |
| `watch.py:174` | `Exception` | `logger.exception` | One shutdown step (database close) | Yes | **Correct as-is** |
| `watch.py:179` | `Exception` | `logger.exception` | One shutdown step (lock release) | Yes | **Correct as-is** |
| `watch.py:367` | `Exception` | Not logged, but **re-raised** (`lock.release(); raise`) | `prepare_watch_app` failure path | N/A — full re-raise, zero masking risk | **Correct as-is** |
| `graph/correlate.py:180` | `Exception as exc` | `logger.exception` + `exc` in `errors[]` | One repo's manifest parse | Yes | **Correct as-is** (reference) |
| `graph/correlate.py:221` | `Exception as exc` | `logger.exception` + `exc` in `errors[]` | One repo's config-reference parse | Yes | **Correct as-is** (reference) |
| `graph/correlate.py:253` | `Exception as exc` | `logger.exception` + `exc` in `errors[]` | One repo's datasource parse | Yes | **Correct as-is** |
| `graph/change_coupling.py:187` | `Exception as exc` | `logger.exception` + `exc` in `errors[]` | One repo's git history | Yes | **Correct as-is** |
| `graph/contracts.py:32` | `Exception as exc` | `logger.exception` + `exc` in `errors[]` | One repo's OpenAPI extract | Yes | **Correct as-is** |
| `graph/contracts.py:59` | `Exception as exc` (sibling to a narrower `FileNotFoundError` branch immediately above it) | `logger.exception` + `exc` in `errors[]` | One repo's CodeGraph call-site discovery | Yes | **Correct as-is** — already demonstrates the "narrow what's narrowable, catch-all for the genuine unknown" pattern the audit was looking for elsewhere |
| `discovery/service.py:169` | `Exception` | `logger.exception` | One FS-event side effect (event publish) | Yes — protects against **unknown subscriber code**, a stronger case than a known plugin | **Correct as-is** |
| `discovery/service.py:177` | `Exception` | `logger.exception` | One FS-event side effect (scheduler signal) | Yes | **Correct as-is** |
| `discovery/watcher.py:120` | `Exception` | `logger.exception` | One FS callback dispatch inside a third-party `watchdog.Observer` thread | Yes — arguably the single most-justified site in the tree: an uncaught exception here would kill watchdog's own background thread, not just fail one unit of work | **Correct as-is** |
| `discovery/watcher.py:199` | `Exception` | `logger.debug(..., exc_info=True)` | One `Observer.unschedule` cleanup call | Yes | **Correct as-is** — logged (full traceback captured via `exc_info=True`), not discarded; the `debug` level (vs. `.exception`/`.error` elsewhere) reads as a deliberate choice for a routine, largely-expected no-op (unwatching an already-gone watch), not a masking risk. Worth a human editorial call on severity, not a functional gap |
| `db/__init__.py:480` | `Exception` | Not logged, but **re-raised** (`ROLLBACK`; `raise`) | One DB transaction (`_dequeue`-style claim) | N/A — full re-raise, mirrors the broader `except BaseException` at `db/__init__.py:321`'s `transaction()` context manager (same file, same pattern, deliberately broader there to also roll back on `KeyboardInterrupt`) | **Correct as-is** |
| `workers/__init__.py:123` | `Exception as exc` (sibling to a narrower `RepoSyncError` branch immediately above it) | `logger.exception` + `str(exc)` passed to `mark_failed` | One job execution | Yes | **Correct as-is** — same "narrow what you can, catch-all for the rest" shape as `contracts.py:59` |
| `jobs/__init__.py:102` | `Exception as exc` | `logger.exception` + `exc` in result payload | One plugin invocation | Yes | **Correct as-is** (reference) |
| `events/__init__.py:62` | `Exception as exc` | Not logged at the catch site; `exc` collected into `errors[]` and re-raised as `HandlerError(event, errors)` two lines later | One subscriber's handler call, isolating it from other subscribers of the same event | Yes — isolates subscriber-to-subscriber the same way ADR-0002 isolates plugin-to-plugin | **Correct as-is** for the isolation itself; **see R26 below** — the `HandlerError` this produces is not caught by every `publish()` call site, which is where the genuine gap actually is (not at this line) |
| `plugins/sync_state.py:86-87` | `OSError` (already narrow — not part of the 21 `except Exception` count) | Not logged | Degraded-mode fallback within one identity-key computation (git fingerprint → plain path) | N/A — fallback, not isolation | **Correct as-is**, re-verified per the prompt's own pre-check: `fingerprint_git_dir` legitimately raises `OSError` on transient FS/permission issues reading `.git`, and falling back to a plain resolved path is a strictly-degraded-but-valid identity key, not a swallowed bug |

**No "Narrow the type" findings.** Every broad-catch site above is either (a) a per-unit-of-work isolation boundary matching ADR-0002's precedent, where treating an unexpected programming error the same as an expected I/O failure is *the deliberate point* — isolate whatever goes wrong, log it with a full traceback via `logger.exception` so it's still visible, and keep the surrounding batch/job/daemon alive — or (b) a best-effort-cleanup-then-reraise site (`watch.py:367`, `db/__init__.py:480`) where narrowing would be a regression: shutdown/rollback code needs to attempt its cleanup step regardless of what unexpected exception type a prior step raised, and re-raising afterward means nothing is actually masked. Checked each callee's realistic failure surface (socket close, worker-pool shutdown, file-lock release, sqlite close) before concluding this — none of them has a narrow, well-known failure set that a broader catch is incorrectly papering over.

**No "Add logging" findings.** Every site logs (directly or via full-traceback capture) or re-raises; nothing silently disappears.

## Step 3 — Genuine gap, found by tracing outward (not among the 21)

Per the brief: "the real gap is what's *not* caught anywhere." Traced every `EventBus.publish()` call site and every `bus.subscribe()` call site in the tree (`grep -rn "\.publish(\|\.subscribe("`), then walked each `publish()` call's outer call chain up to the process entrypoint.

**Finding**: `DiscoveryService.reconcile()` (`discovery/service.py:108,118,133`) calls `self._publish(...)` **three times, all unwrapped** — for `EVENT_REPO_RELOCATED`, `EVENT_REPO_DISCOVERED`, and `EVENT_REPO_MISSING`. This is the *same* `self._publish(...)` helper that `_on_git_event()` (same class, same file, lines 164-182) deliberately wraps in `try/except Exception: logger.exception(...)` — twice, once per call. The asymmetry is real and source-confirmed, not inferred: two methods on the same class, calling the identical helper, one isolated and one not.

Traced the full blast radius if a `reconcile()`-published event's subscriber ever raises:

```
EventBus.publish() (events/__init__.py:53-65)
  → aggregates all per-handler exceptions into errors[]
  → raises HandlerError(event, errors) if errors is non-empty (a RuntimeError subclass)
       ↑ uncaught by reconcile() (discovery/service.py:88-143, no try/except)
       ↑ uncaught by DiscoveryService.start() (line 46: self.reconcile(), no try/except)
         — OR —
       ↑ uncaught by DiscoveryService.poll() (line 85: self.reconcile(), no try/except)
       ↑ uncaught by WatchApp.run()'s main loop (watch.py:100-103: self.discovery.poll(),
         no try/except — only an outer try/finally that runs shutdown() then re-raises)
       ↑ uncaught by WatchApp._startup() (watch.py:226: self.discovery.start())
       ↑ uncaught by _cmd_watch (__main__.py:894/902-904: app.run() / app.run_once())
       ↑ uncaught by main() (__main__.py:435-436)
       ↑ uncaught by `if __name__ == "__main__": sys.exit(main())` / the `workgraph`
         console-script entrypoint (pyproject.toml `workgraph = "workgraph.__main__:main"`)
```

**There is no exception boundary anywhere in this chain.** A single misbehaving subscriber to `repo.discovered`/`repo.missing`/`repo.relocated` would crash the entire `workgraph watch` process — the same process the LaunchAgent daemon runs — with an unhandled Python traceback. `KeepAlive: true` in the plist would restart it, but if the failure is deterministic (e.g., a subscriber that always raises on a specific repo's discovery), this becomes a genuine crash-loop, not a one-time blip.

**Currently latent, not currently exploitable**: confirmed via `grep -rn "\.subscribe("` that the *only* subscribers registered anywhere in shipped code are for `EVENT_PLUGIN_STARTED`/`EVENT_PLUGIN_FINISHED`/`EVENT_PLUGIN_SKIPPED` (`watch.py:284-286`, `_subscribe_visibility_logs`). Nothing subscribes to `EVENT_REPO_DISCOVERED`/`EVENT_REPO_MISSING`/`EVENT_REPO_RELOCATED` today, so `errors[]` can never actually be populated by these three specific `publish()` calls in the shipped codebase as it stands — `HandlerError` cannot be raised from this exact path today. This is a landmine for the *next* feature that subscribes to one of these three event types (a very plausible extension — the constants exist specifically to be subscribed to), not an active production risk right now.

**Secondary instance of the same shape, confirmed currently unreachable**: `Scheduler.tick()` (`scheduler/__init__.py:89`) also calls `self.bus.publish(...)` unwrapped, with the identical no-boundary call chain up to the process entrypoint (`tick()` ← `DiscoveryService.poll()` ← `WatchApp.run()`'s loop, same as above). Confirmed via `grep -rn "\.schedule("` that the only real `Scheduler.schedule()` call site (`discovery/service.py:48`, registering `"discovery.rescan"`) never passes `event_type`, and `ScheduleEntry.event_type` defaults to `None` — so `tick()`'s own guard (`if self.bus is not None and entry.event_type:`) never evaluates true in shipped behavior today. Fully dead in practice, but the same structural gap exists in a generic, reusable class that a future caller could trigger by passing `event_type=` to `schedule()`.

**Confirmed NOT a gap, for completeness**: `plugins/codegraph.py:289,304` and `plugins/graphify.py:394,409,426` also call `self.bus.publish(...)` unwrapped at their own call sites — but traced their callers (`CodeGraphPlugin.sync_repo`/etc., invoked via `PluginManager.invoke()`) up to `jobs/__init__.py:100-106`, which **does** wrap `self.plugins.invoke(...)` in `except Exception as exc: logger.exception(...)`. Any `HandlerError` these publish calls could produce is caught by that existing, correctly-scoped isolation boundary. Not a gap.

## Step 4 — One prioritized, concrete recommendation

**Smallest correct fix**: wrap `DiscoveryService.reconcile()`'s three `self._publish(...)` calls (`discovery/service.py:108,118,133`) in the exact same `try/except Exception: logger.exception(...)` pattern `_on_git_event()` already uses two methods below it in the same class — not a rewrite, not a new pattern, just applying the established convention consistently within one class. This is the one finding that matters; everything else audited clean.

Secondary, lower-priority: the identical treatment for `Scheduler.tick()`'s `self.bus.publish(...)` call (`scheduler/__init__.py:89`) would close the structurally-identical gap in that generic class too, though it is currently unreachable via any shipped call site — worth doing in the same follow-up pass since it's the same one-line fix shape, not worth a separate investigation.

**Not recommending**: a blanket top-level exception boundary around `WatchApp.run()`'s main loop as a defense-in-depth backstop. That would be a bigger architectural change (a policy decision about what "the daemon should never die" means at the loop level, versus the current per-call-site isolation convention) and is explicitly out of scope for "smallest correct fix" — flagging it here only so the follow-up prompt can consciously choose to scope it in or out, not silently deciding either way.

**Everything else checks out.** All 21 known `except Exception` sites plus the 1 `except OSError: pass` site are **Correct as-is** — no narrowing, no logging additions needed. This is a clean audit with exactly one real, source-confirmed, currently-latent gap — the "no signal beyond one finding" outcome is itself the deliverable, not a reason to manufacture more.

## What this investigation could not determine

Per the brief's own constraint: whether the `discovery/watcher.py:199` `logger.debug` (vs. `.exception`/`.error`) severity choice has ever caused a real operator to miss a leaked watch resource in production requires knowing actual observed frequency of `Observer.unschedule` failures on a live system — this investigation has no access to that and does not guess at it. Classified as "Correct as-is" on the code's own merits (it does log, full traceback included) regardless.

## Explicit non-actions

- No exception-handling code changed this session — classification only, per constraint.
- No new try/except blocks added, no types narrowed.
- No `git commit`/push.

## Hit / miss

| Check | Result |
|-------|--------|
| Baseline (21 sites, 11 files, 0 bare except) re-confirmed against current source | **Hit** — exact match |
| `sync_state.py:86` re-verified, not re-litigated | **Hit** — still a legitimate `OSError` fallback |
| Discarded-exception-variable check run (not just type/count) | **Hit** — none found; `events/__init__.py:62` is the one nuanced non-immediate-log case, resolved by tracing where `exc` actually goes |
| Gap hunt traced outward from all 21 sites' modules, not limited to grep hits | **Hit** — found the `reconcile()`/`tick()` gap by tracing `EventBus.publish()`/`subscribe()` call graphs end-to-end, not by re-reading the known 21 |
| Verdict table has no manufactured findings | **Hit** — 21/21 known sites "Correct as-is"; the one real finding came from tracing, exactly as the brief asked |
| One prioritized, concrete fix (not a menu) | **Hit** — one primary fix (wrap `reconcile()`'s three calls), one secondary same-shape fix, one explicitly-deferred bigger question named but not decided |
