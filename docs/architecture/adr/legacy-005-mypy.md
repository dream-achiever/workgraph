# Decision 005 — MyPy (strict)

## Status

Accepted

## Context

Python will host long-lived daemon and plugin-host code. Type errors found late
in daemons are expensive.

## Decision

Run **MyPy in strict mode** on the `workgraph` package from day one.

## Rationale

- Public APIs must be documented *and* typed.
- Strict mode prevents half-typed modules from becoming the norm as M2 lands.

## Consequences

- Slightly slower contribution ramp for newcomers — mitigated by clear examples.
- Tests may use limited typing overrides (`tests.*`) so fixtures stay ergonomic.
