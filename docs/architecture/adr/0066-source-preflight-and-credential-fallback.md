# ADR-0066: Source preflight, credential fallback and secrets already pushed

- **Status:** Accepted
- **Date:** 2026-11-17
- **Related:** [product plan v4](../product-plan-v4/README.md) E12, D10; ADR-0050 (secret references),
  ADR-0053 (`workgraph preflight`), ADR-0054 (connections), ADR-0049 (todo)

## Context

Agents that gather evidence (logs, data stores, MCP servers) found out halfway through a task that a source was
dead: the VPN was down, a login had expired, a password was missing, or a host did not resolve. The error came
late and looked like "no data". A developer wrote a preflight by hand that checks the routing table before any TCP
connect, gives each check its own timeout, runs them concurrently and prints blockers first (F65).

The same field session showed two credential problems (F69): credential sources were not tried in order, so an
HTTP 401 was reported while a working credential sat in another source; and a real password sat in a tracked file
and was already in pushed history. Removing it from the tree did not help: the secret had to be rotated.

## Decision

1. **`workgraph agents preflight [--only NAMES] [--json] [--ensure] [--timeout S]`** checks every MCP server in
   the registry and every data connection. Per source, cheapest first: launcher exists, credentials present,
   declared routes in the routing table (`netstat -rn`, read once), DNS, one bounded TCP connect per target, and
   user-owned command checks. Targets come from `requires` (`tcp`), a remote server's URL, URLs in a server's
   `env`/`args`, and a connection's hosts and URL. All sources run concurrently.
2. **Blockers first.** Each blocker has a stable reason (`no route`, `dns`, `timeout`, `refused`, `401`,
   `login expired`, `missing credential`, `command not found`, `check failed`) and a fix command. `--json` prints
   `{source: {usable, reason, ms, ...}}`. Exit 1 when any source is blocked. A source with no declared network
   target is listed as *not checked*, never as verified.
3. **No server is started and no tool is called.** Production sources are only connected to at the TCP level,
   so preflight is safe to run before any task and does not spend the MCP gate's budget (ADR-0056).
4. **`requires` grows two optional keys:** `{"route": "CIDR", "network": "label"}` and
   `{"command": [argv], "fix": "text"}`. Either can carry `"ensure": [argv]`; `--ensure` runs each distinct ensure
   command once (for example, "connect the VPN"), then checks the blocked sources again (Principle 17).
5. **Ordered credential sources** (D10.1). A connection keeps `secret` (one reference, unchanged) or `secrets`, an
   ordered list of `keychain:`, `cmd:`, `env:VAR` and `envfile:PATH#KEY` sources. A probe tries them in order and
   reports `credentials_tried`: names only. Presence checks never read a Keychain value and never run a `cmd:`
   provider. `connections add --secret` is repeatable. Old connection files work unchanged.
6. **Secrets already pushed** (D10.2). `workgraph preflight --history [--since REF] [--no-todo] [--json]` scans
   commits reachable from remote-tracking refs (no fetch) with the same rules as the diff preflight. Each finding
   names the commit, path, rule and the remote branches that contain it, never the value. One hub todo per
   (path, rule) asks for a **rotation**. workgraph never rewrites history.
7. **Tracked secret files** (D10.3). An `envfile:` source that git tracks is refused as a credential, and doctor's
   `secrets` section reports it as an error with the rotate-then-untrack fix.

## Consequences

- An agent can ask "what can I reach right now?" in about the time of the slowest check, and gets the fix with the
  answer.
- Servers whose launchers resolve hosts at run time show as *not checked* until the user declares a `requires`
  target. That is honest, and the output says how to fix it.
- The top-level `workgraph preflight` stays about commits (diff, build outputs, and now pushed history); the
  `agents preflight` command is about evidence sources. They share the secret rules, not the command name.
