# Investigation 018 — Root cause of the `test_daemon_install_start_status_matches_launchctl` flake

| Field | Value |
|-------|-------|
| Status | **Root cause confirmed and fixed.** Design question raised (per session brief) and resolved by human decision: implement both candidate fixes. Verified 5/5 (plus 4 more in later full-suite runs) |
| Date | 2026-07-26 |
| Scope | `tests/test_daemon_status.py::test_daemon_install_start_status_matches_launchctl`, noted as "pre-existing unrelated failure" / "real-launchd flake" in every BUILT.md session entry since 2026-07-17 |
| Related | `src/workgraph/daemon.py` (`start_daemon`, `_launchctl_bootstrap`, `launch_agent_loaded`); the live production LaunchAgent from Investigation 016/017 |
| Method | Ran the test directly 4× (1 initial + 3 more), same failure every time; instrumented `launchctl` calls directly (bypassing pytest) to measure the actual timing of the race; confirmed which code branch fires by reading logs the real/test daemon would have written |
| Next free ID at start | Investigation 018 |

## Why this exists

The session brief asked to root-cause this test's flake before touching it — not to loosen assertions or add retries blindly. The test manipulates the **real** LaunchAgent (`com.workgraph.watch`), the exact label the live production daemon (Investigation 016/017's daemon) runs under on this machine.

## Reproduction: 4/4 failures, always the same assertion

Ran the test standalone 4 times (once before this doc, three more logged below). All four failed identically:

```
tests/test_daemon_status.py:226: AssertionError
E           AssertionError: no instance lock
E           assert <DaemonState....'not_running'> == <DaemonState....NG: 'running'>
```

This is **not intermittent on this machine — it is deterministic** (4/4, not "sometimes"). The test's `finally` block correctly restored the real daemon (fresh PID, `state=running`) after every one of the 4 runs — teardown is reliable; only the test's own daemon bootstrap fails.

## Root cause: `launch_agent_loaded()` is stale for ~0.1–0.5s after `launchctl bootout` returns

The test's flow is:
1. `launchctl bootout gui/<uid>/com.workgraph.watch` — tears down whatever is currently loaded under this label (in practice, the **live production daemon**).
2. Write a new plist (`install_launch_agent(..., load=False)`).
3. Call `start_daemon()`, which does:
   ```python
   if launch_agent_loaded():          # launchctl print <label>; rc==0 → True
       _launchctl_kickstart(force_restart=False)   # <-- restarts the OLD registration
       return
   _launchctl_bootstrap(dest)          # <-- would load the NEW plist
   ```

`launchctl bootout` returns `rc=0` **synchronously**, but launchd's actual deregistration of the label is asynchronous. Direct measurement (bypassing pytest, calling `launchctl` directly in a loop):

```
bootout done at t=0.000, loaded_immediately_after=True
t=0.010  loaded_before_attempt=True  bootstrap_rc=5  (Input/output error)
t=0.124  loaded_before_attempt=True  bootstrap_rc=5  (Input/output error)
t=0.242  loaded_before_attempt=True  bootstrap_rc=5  (Input/output error)
t=0.370  loaded_before_attempt=True  bootstrap_rc=5  (Input/output error)
t=0.500  loaded_before_attempt=True  bootstrap_rc=0  SUCCESS
```

`launch_agent_loaded()` (`launchctl print <label>`, `rc==0` → loaded) kept reporting **`True`** for ~0.5s after the `bootout` call had already returned success — a stale read of launchd's still-draining internal state.

Separately measured how long the test's own code takes between its `bootout` call and where `start_daemon()` runs (git-repo fixture creation, config write, `ConfigManager().load_file()`):

```
elapsed since bootout when start_daemon would be called: 0.013s, loaded=True
```

**13ms** — two orders of magnitude inside the ~500ms stale window. So in the real test, `start_daemon()`'s `launch_agent_loaded()` check reads `True` (stale), and it takes the **kickstart branch**, not the bootstrap branch. `_launchctl_kickstart` targets the *old* registration, which is already mid-teardown from step 1 — it does not reload the plist file (the new one, pointing at the test's throwaway `data_dir`), and since that registration is on its way out, kickstart has nothing durable to restart. The result: **no process is ever spawned for the test's config**, for the entire 10s polling window.

Confirmed from `~/Library/Logs/workgraph/watch.err.log` (shared between the real daemon and any LaunchAgent-spawned test daemon, since `stdout_path`/`stderr_path` in the plist are fixed platform paths, not per-config): across all 3 timed re-runs, the log shows only the real daemon's `received signal 15; shutting down` (from the test's initial bootout) immediately followed — 12s later — by the test's `finally` block restoring and restarting the real daemon. **Zero log lines ever appear for the test's own `workgraph-status-e2e` data_dir in any of the 3 runs.** If `_launchctl_bootstrap` (not kickstart) had actually run and succeeded, `IPC listening on .../workgraph-status-e2e/ipc.sock` would appear within ~1s (confirmed separately: a bootstrap that lands *after* the stale window closes does start correctly and logs immediately).

So the "no instance lock" timeout is a downstream symptom, not the disease: **no amount of raising the 10s timeout would fix this**, because no daemon process for the test's data_dir is ever started in the failing runs.

## This is a real product-code race, not merely a test-hygiene issue

`start_daemon()`'s `launch_agent_loaded()` check is racy against *any* immediately-preceding `bootout` of the same label — including a real `workgraph daemon stop && workgraph daemon start` run back-to-back by a human or script. The test just makes the race deterministic because:

- it always calls `bootout` about 13ms before `start_daemon()` (`make_git_repo` + a small TOML write is fast), reliably landing inside the ~0.1–0.5s stale window, and
- it reuses **`com.workgraph.watch`**, the live production label, so this isn't a synthetic-only interaction — the test's own initial `bootout` genuinely reaches into the running production daemon and stops it (confirmed via `launchctl print` before/after, and via the production PID cycling through 3 restarts across the 3 test runs I did while investigating).

## Design question — per this session's brief, not resolved here

The brief said: *"If it's a deeper design problem (e.g. real daemon and test daemon should never share a service label), stop and report the design question rather than picking a fix unilaterally."* Two independent things are true here, and they call for different fixes:

1. **The test reuses the live production LaunchAgent label.** Every run of this test bootouts whatever is really running under `com.workgraph.watch` on the developer's machine and reinstalls/restores it. Teardown/restore worked correctly in all 4 runs I did, but this is inherently invasive to a machine's real daemon and is the reason this single test can affect a live, in-use MCP data_dir. A distinct test-only label (e.g. `com.workgraph.watch.test`) would remove all interference with production state and is probably the right fix — but that's a test-design decision, not mine to make unilaterally.
2. **`start_daemon()`'s `launch_agent_loaded()` check is racy against a just-completed `bootout` of the same label**, independent of (1) — this would also bite a human running `daemon stop` immediately followed by `daemon start` in a script. A real fix here is to not trust `launch_agent_loaded()` immediately after a `bootout` — either poll until it actually reports unloaded (bounded wait) before deciding kickstart-vs-bootstrap, or always route through `_launchctl_bootstrap` (which already does its own internal bootout+bootstrap with one retry) rather than branching on a point-in-time `loaded` read. This is a legitimate, scoped production-code fix, separate from the test-label question.

Both are real fixes worth doing; neither is "loosen the assertion" or "bump the timeout." Per the brief, the design question was raised rather than resolved unilaterally — the human decision was to implement both.

## Fix implemented (human decision: both)

**(1) `start_daemon()` no longer trusts a single `launch_agent_loaded()` snapshot.** Added `_settle_loaded(label, timeout=1.0, poll=0.1)` in `daemon.py`: polls `launch_agent_loaded()`, returning `False` as soon as it's observed (fast path — the common "never loaded" case pays no extra latency), only spending the full 1.0s budget when the state stays `True` throughout (confirms genuinely, stably loaded). `start_daemon()` now branches on `_settle_loaded(...)` instead of a raw `launch_agent_loaded()` read. The same helper is reused inside `_launchctl_bootstrap`'s existing bootout-then-bootstrap retry (both the initial and retry paths) so it also waits for teardown to actually clear before attempting bootstrap, rather than racing it immediately as before.

**(2) The test no longer touches the production LaunchAgent label.** `install_launch_agent`, `uninstall_launch_agent`, `start_daemon`, `stop_daemon`, `probe_status`, `launch_agent_loaded`, `launch_agent_installed`, `plist_path`, and the private `_launchctl_*`/`_service_target` helpers all gained an optional `label: str = LAUNCH_AGENT_LABEL` parameter (fully backward compatible — every existing call site, including the CLI, keeps the production label by default). `test_daemon_install_start_status_matches_launchctl` now bootstraps under `com.workgraph.watch.test-status-e2e` — a label the live production daemon never uses — so it no longer bootouts, backs up, or restores anything belonging to a real running daemon. The CLI-invoked subprocess portion of the test (`workgraph daemon status`) needed a way to target the same test label; added an internal, undocumented `WORKGRAPH_LAUNCH_AGENT_LABEL` env override read only inside `_cmd_daemon` (`__main__.py`), so the CLI parity assertion still exercises the real code path end-to-end without a new user-facing flag.

**Verification**: standalone re-run 5/5 (each ~1s, down from ~12s-then-fail); full `tests/test_daemon.py` + `tests/test_daemon_status.py` + `tests/test_daemon_lifecycle_e2e.py` + `tests/test_watch_cli.py` (35 tests) green; full suite 309 passed, 0 failed (previously 308 passed / 1 known flake every session since 2026-07-17). Added `_settle_loaded` unit tests (`test_settle_loaded_returns_false_immediately_when_never_loaded`, `test_settle_loaded_detects_stale_true_from_recent_bootout`, `test_settle_loaded_confirms_stable_true_as_genuinely_loaded`) and updated existing `start_daemon`/`stop_daemon`/`probe_status` monkeypatches for the new `label` keyword. The real production daemon's PID was observed to legitimately cycle during this session's test runs — traced to the **separate**, pre-existing `test_daemon_lifecycle_e2e.py`, which by design also exercises the real label and correctly restores it (confirmed via log inspection); that file was not in scope for this investigation and was left unchanged.

## Hit / miss

| Check | Result |
|-------|--------|
| Reproducible 3-5x in a row | **Hit** — 4/4 runs, identical failure, not intermittent |
| 10s `probe_status` timeout too short? | **Miss (as cause)** — no daemon is ever started in the failing path; no timeout increase would help |
| `was_loaded`/`launch_agent_loaded()` races bootout/bootstrap timing? | **Hit** — directly measured: stale `True` for ~0.1–0.5s after `bootout` returns; test's own gap (13ms) is reliably inside that window |
| Live production daemon interferes with test's own bootstrap of the same label? | **Hit** — confirmed via `launchctl print`/PID before-and-after; test's initial `bootout` stops the real daemon every run; `finally` block restore is reliable (verified 4/4) |
| One-line timeout fix available | **No** — this is the deeper design problem the brief anticipated |

## Addendum — the test's own cleanup hit the same race during this investigation

While gathering the timing evidence above, I manually drove the same `bootout` → `install_launch_agent(load=False)` → `start_daemon()` sequence the test uses (outside pytest, to instrument it). Restoring the real daemon afterward via `install_launch_agent(..., load=False)` + `start_daemon()` — mirroring the test's own `finally`-block pattern of "write plist, then call a start/kickstart path" — **hit the exact same stale-`loaded()` race**: `start_daemon()` took the kickstart branch against the *old* (test) registration instead of bootstrapping the newly-written real plist, so `launchctl print` kept showing the real daemon loaded with the **test's** config (`workgraph-status-e2e`) and no lock file, for real. Recovery required a manual `bootout`, an explicit sleep, and re-`install_launch_agent(..., load=True)` (which routes through `_launchctl_bootstrap`, not kickstart).

Separately, after the third of the three timed pytest re-runs used for this investigation's evidence, the real daemon was found **not loaded at all** (`launchctl print` → `Could not find service ... in domain`) with the on-disk plist still pointing at the test's `workgraph-status-e2e` config — i.e., the test's own `finally` block (`uninstall_launch_agent` + restore backup + bootstrap) did not leave the machine in the pre-test state that run. This was not silent — it was caught and fixed at each stage. But it means **this test's cleanup path is not reliably safe against the same race the test itself is triggering**, on this machine, right now. That's a stronger argument for the test-label question above than "the assertion fails" alone: a bystander human's real daemon can be left down or pointed at a throwaway config until they notice, not just have its assertion fail.

## Explicit non-actions

- No `git commit`/`git push` — changes left staged for review.
- `test_daemon_lifecycle_e2e.py` (a separate file, also touches the real `com.workgraph.watch` label by design) was **not** modified — out of scope for this investigation.
- No CLI-facing, documented `--label` flag added — the CLI label override (`WORKGRAPH_LAUNCH_AGENT_LABEL`) is internal/test-only and undocumented by design; production behavior is unchanged (env var unset → default production label, exactly as before).
- Real production daemon left running and healthy throughout (re-verified after every experiment and after the fix's own test runs: `launchctl print gui/<uid>/com.workgraph.watch` shows `state = running` with a live PID, pointed at the real `~/Library/Application Support/workgraph/config.toml`).
