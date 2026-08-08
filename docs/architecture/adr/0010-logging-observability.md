# ADR-0010: Logging and observability

- **Status:** Accepted (amended 2026-08-07)
- **Date:** 2026-07-14

## Context

Background failures must be diagnosable without attaching a debugger.

## Decision

- `log/slog` structured logging
- Default file sink under platform user data dir; stderr when foreground / `--verbose`
- Job records carry outcome + truncated stdio
- OpenTelemetry **opt-in later** (Phase D), off by default; **local export only** if ever enabled — no phone-home, no telemetry *requirement* ([VISION.md](https://github.com/dream-achiever/workgraph/blob/main/VISION.md) Principle 1)

## Consequences

**Positive:** Supportable; privacy-preserving defaults.

**Negative:** Users must know where logs live (document paths).

## Amendment (2026-08-07) — file sink implemented with JsonFormatter, not `log/slog`

`log/slog` (this ADR's original text, 2026-07-14) is a Go standard-library
package reference from the same-day-superseded Go plan (ADR-0001 →
ADR-0015, see the 0002/0004/0011 amendment session) — a future reader
should not go looking for a `slog` import in this Python codebase. The
shipped Python implementation already had its own `JsonFormatter`
(`src/workgraph/log/__init__.py`) providing structured JSON logging; this
amendment builds the missing file sink on top of that existing formatter,
not a new one.

**What shipped:** a `workgraph watch --background` flag (set automatically
by `daemon.py`'s `watch_program_argv`, so `workgraph daemon install`'s
LaunchAgent always passes it; never passed by an ad-hoc foreground
invocation, since both otherwise run the identical CLI command and this
flag is the only real process-level signal distinguishing them).
`configure_logging(..., background=True)` additionally attaches a rotating
file handler at `default_log_file_path()` —
`<platform log_dir>/watch.jsonl`, the same `PlatformPaths.log_dir`
convention `daemon.py`'s own `watch.out.log`/`watch.err.log` (raw launchd
stdout/stderr redirection, a separate, pre-existing, untouched mechanism)
already uses — always writing JSON via `JsonFormatter`, independent of
`logging.json`, which continues to govern only the existing stderr stream.
This is a second, additional sink; the stderr path is unchanged.

**Rotation**: bounded via stdlib's `logging.handlers.RotatingFileHandler`
(10MB × 5 backups) rather than a bespoke scheme — already part of this
module's existing `logging` dependency, no new dependency, a few lines.
Not measured against real daemon log volume; revisit the bytes/backup
numbers if that's ever a problem in practice.

**Discoverability**: the resolved path is reported by `workgraph doctor`
(`=== summary ===` section, `log_file=...`), extending its existing
key=value reporting pattern rather than inventing a new one — directly
addressing this ADR's own "users must know where logs live" negative.

**Bug found and fixed while implementing this**: `configure_logging`'s and
the test helper `reset_logging_state`'s existing `root.handlers.clear()`
dropped handler references without calling `.close()` first — harmless
before this change (a bare `StreamHandler` on stderr has no real file
descriptor to leak), but a real file-descriptor leak once a
`RotatingFileHandler` could be attached. Both call sites now close every
handler before clearing.

OpenTelemetry is untouched by this amendment — still opt-in-later
(Phase D), off by default, per this ADR's original text above.

**Status: Accepted (amended 2026-08-07)** — the file-sink half of this
ADR's original decision is now implemented; OpenTelemetry remains
unbuilt and out of scope for this amendment.
