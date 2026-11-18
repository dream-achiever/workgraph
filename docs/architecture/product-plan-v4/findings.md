# Findings F63–F72 (plan v4)

Input: 26 commits on one developer's personal tooling branch of a team repo (2026-09-22 to 2026-11-16). These are
the commits not on the team's base branch. Each one is decided in the `agents learn` ledger, and `learn check`
passes. Each finding names the general problem, not the site.

| # | What the developer did by hand | The general problem |
| --- | --- | --- |
| F63 | Built triage, sync and repair tooling on a side branch. The product heard about it only when someone wrote a plan. | Daily fixes never reach the product, and nothing proves that every fix was looked at. |
| F64 | A daily job at a fixed time needed a VPN and an SSO login. They added a "connect first, wait up to 30 min, else defer" step, plus a watcher that reruns when the network changes (and every 15 min) until that day's run succeeds. | Jobs need preconditions and event triggers, and run at most once a day after a success. Fixed-time cron is not enough. |
| F65 | Wrote a preflight that checks every evidence source in seconds. It checks the routing table before any TCP connect, gives each check its own timeout, runs the checks concurrently and prints blockers first. | Before an agent gathers evidence, it needs one fast, honest answer to "what can I reach right now?". |
| F66 | Wrote a failure → remedy table (login expired, local runtime down, dirty tree, branch checked out, no network). Self-repair is limited to starting the local model runtime. A local model writes an advisory note for unknown failures. | Background jobs fail for a few known reasons. The fixes are data, and only safe local repairs should run automatically. |
| F67 | A local model writes a one-file fix for a crashing script. The fix is applied in a throw-away copy, the tests run under `sandbox-exec` with no network and a minimal environment, and only then is it saved as a pending patch with a todo. | Model-written code needs the same stage → sandboxed test → human apply path as other human-only changes (ADR-0060). |
| F68 | Kept a registry of which tag each environment runs. A tag counts as deployed only after a CI/CD proof. They added date-series tags, recovery candidates (newer tags after an incident tag) and a known rollback gap. Only scalar edits are applied, on clean detached checkouts. | "What code is running?" needs a pin, newer-tag candidates in any tag series, a proof from the user's own command, and rollback detection. |
| F69 | An HTTP 401 was reported late. Credential sources were not tried in order. A real password sat in a tracked file and was already in pushed history. They moved it to a git-ignored mode-600 file and asked for a rotation. | Credentials need an ordered fallback that reports what was tried. A secret found in pushed history needs a rotation step, because rewriting history is not enough. |
| F70 | Built a one-command sync: prove, apply, refresh, promote, rebuild the graph and audit. It writes a report, sends a notification and opens a hub todo when a human must review. | A recurring chore is a job made of steps with one report, not a shell script per laptop. |
| F71 | Made direct cluster scripts use the same gate as MCP calls, and held the concurrency slot for the whole query. | Already a workgraph feature (`script_gate` with `lease_ttl_s`, ADR-0056 / C3). The hub script now hands over to it. |
| F72 | A tool returned about 40k tokens for one pipeline. They planned a filtered wrapper or a local summariser. | Oversized tool results need field selection and size caps at the proxy, before they reach a context window. |
| F73 | Wrote a guard in front of read-only production database MCP servers that refuses query shapes able to hurt a cluster (unbounded scans, deny-listed aggregation stages and operators, large ranges, verbose explains). It runs a planner-only explain first and fails closed. Its local policy file can only tighten the limits. | Read-only is not harmless: one read can load a production cluster. The proxy limits which tools and how often; it also needs to limit how much work one call may do. |
| F74 | Kept a versioned improvement plan whose tracker is checked against evidence in both directions: a `done` item must pass its checks (file exists, pattern present or absent, commit merged), an open item whose checks all pass is stale, and manual evidence expires. The status table is generated and a version can only be frozen when it is clean. | Hand-written plan status tables drift from the code. Status should be a claim the tool can check. |

Also seen, and already covered: build outputs committed by accident (`workgraph preflight`, ADR-0053), a grounding
policy for agent-written text (`agents verify-text`, ADR-0058), and local semantic recall used as a lead, not a
match (v3 E7). The site's incident prompts, RCA documents and topology data are site-specific and stay with the
user.
