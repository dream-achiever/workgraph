# ADR-0010: Logging and observability

- **Status:** Proposed
- **Date:** 2026-07-14

## Context

Background failures must be diagnosable without attaching a debugger.

## Decision

- `log/slog` structured logging
- Default file sink under platform user data dir; stderr when foreground / `--verbose`
- Job records carry outcome + truncated stdio
- OpenTelemetry **opt-in later** (Phase D), off by default; no phone-home without ADR

## Consequences

**Positive:** Supportable; privacy-preserving defaults.

**Negative:** Users must know where logs live (document paths).
