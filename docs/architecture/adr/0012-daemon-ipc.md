# ADR-0012: Daemon IPC

- **Status:** Partially superseded (M4a NDJSON ping) by [ADR-0018](./0018-daemon-lifecycle-m4a.md); full framing/Windows still Proposed
- **Date:** 2026-07-14

## Context

CLI and git hooks must talk to a running daemon safely on one machine.

## Decision

- Transport: Unix domain socket (macOS/Linux); named pipe (Windows)
- Framing: length-prefixed JSON request/response (same vocabulary as command/query DTOs)
- Permissions: user-only; path under user runtime dir
- No remote TCP listener in v1

## Consequences

**Positive:** Simple; local-only; maps cleanly to CQRS handlers.

**Negative:** Not a multi-machine API (intentional).

**Rejected:** Unauthenticated localhost HTTP as the only channel; mandatory gRPC (revisit if streaming logs demand it).
