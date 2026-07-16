# Roadmap

Horizon is product intent, not a promise of calendar dates.

> **Sequencing:** See [Decision 017](../decisions/017-mvp-before-daemon.md).
> Sync MVP preceded daemon lifecycle. M4a is done; M4b (hooks) remains deferred.

```text
Done     M1 → … → M3.4 `devgraph watch` → M4a daemon lifecycle (macOS)
Next     Manual soak of LaunchAgent; then M4b hook fast-path (optional)
Later    Harden / ecosystem · Windows service parity
```

## Near-term (value first)

| Phase | Outcome |
|-------|---------|
| CodeGraph Plugin | Done — Decision 018 |
| Graphify Plugin | Done — Decision 019 |
| Job handler wiring | Done — Decision 020 |
| `devgraph watch` (MVP) | Done — Decision 021 |
| Daemon lifecycle (M4a) | Done — Decision 022 / ADR-0018 |

## Deferred (not cancelled)

| ID | Scope | Why later |
|----|-------|-----------|
| M4b | Optional hook debounce ping | Best-effort; must not gate correctness (ADR-0017) |

## Later

- Stable external plugin API, installers, operability, performance budgets
- Windows parity (fingerprint / service) when cross-platform work is scheduled

## Explicitly out of product scope (unchanged)

| Idea | Why |
|------|-----|
| Cloud multi-tenant control plane | Out of v1 architecture |
| Replacing CodeGraph / Graphify engines | Plugins orchestrate; engines stay external |
