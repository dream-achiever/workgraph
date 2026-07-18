# ADR-0006: Cross-platform service manager

- **Status:** Partially superseded (macOS M4a) by [ADR-0018](./0018-daemon-lifecycle-m4a.md); systemd/Windows still Proposed
- **Date:** 2026-07-14

## Context

“Install once” requires OS-managed auto-start. Brief requires a service manager abstraction.

## Decision

Define port `ServiceManager` with adapters:

- macOS: `launchd` **user** LaunchAgent
- Linux: `systemd --user`
- Windows: Windows Service (SCM) — **Milestone 2** for full support; M1 offers foreground

Default: **user scope**, not system-wide root.

CLI: `workgraph service install|uninstall|start|stop|status`.

## Consequences

**Positive:** Testable via fakes; OS details isolated; safe defaults.

**Negative:** Per-OS quirks (linger on systemd user sessions, Windows permissions).

**Rejected:** Requiring Docker; root daemons by default; third-party always-on “agent clouds.”
