# ADR-0069: Pinned-ref drift with user proofs, and staged model-written patches

- **Status:** Accepted
- **Date:** 2026-11-17
- **Related:** [product plan v3](../product-plan-v3/improve.md) D7; [product plan v4](../product-plan-v4/items.md)
  D7 extended (F68) and E14 (F67); ADR-0052 (checkout roles and pinned refs), ADR-0060 (stage and apply for
  human-only files)

## Context

ADR-0052 lets a developer pin a detached worktree at the tag a deployment runs, with an evidence line. Two
gaps showed in daily use:

1. **Pins go stale silently.** A newer release ships, or a rollback happens, and the pin keeps answering "what
   code runs there?" with the old tag. Developers kept a registry by hand, added date-series tags
   (`prefix-YYYY.MM.DD[-N]`), counted a tag as deployed only after their own CI/CD proof, and listed recovery
   candidates after an incident.
2. **Model-written fixes had no safe path.** A local model wrote a one-file fix for a crashing script. The
   developer applied it in a throw-away copy, ran the tests under `sandbox-exec` with no network and a minimal
   environment, and only then saved it as a pending patch. ADR-0060 already gives every other human-only change
   that path; code patches were missing.

## Decision

### Drift: `workgraph worktree pin --check-newer`

1. **Series.** A tag is in a series: semver (`1.2.3`, pre-releases sort below their release), prefixed semver
   (`v1.4`, `release-svc-22.0.10`) or a date series (`prefix-YYYY.MM.DD[-N]`, `-N` is the same-day counter).
   "Newer" means newer within the pin's series only. A pin on a branch or a SHA is skipped with a reason.
2. **Candidates only.** It runs `git fetch --tags` (the user's own git; on failure it says so and uses local
   tags) and lists each tag newer than the pin, with the pin's evidence line. workgraph never calls a tag
   deployed.
3. **Proof is the user's command.** `--proof-command ARGV` prints JSON `{tag, commit, proven, evidence}` (an
   object or a list). `{repo} {name} {path} {ref}` are filled in; with `{tag}` it runs once per candidate,
   otherwise once per pin (so it can also report an older tag). A claimed proof counts only when `git
   ls-remote` on `origin` has the tag at the same commit (and the local tag agrees). workgraph never contacts
   CI or a deploy system itself.
4. **Rollback.** A proven tag older than the pin, with nothing proven at or above the pin, is reported as a
   rollback.
5. **Recovery.** `--incident TAG` lists the tags newer than the incident tag in its series, for the user to
   prove.
6. **Apply.** `--apply` moves each pin to its newest proven tag through `pin_worktree`, and records the proof's
   evidence. A missing checkout, a checked-out branch or a dirty tree is reported with its remedy and skipped.
   Without a proof nothing moves.
7. **Review.** Each run updates `~/.agents/pending/pinned-ref-drift.json`. The hub review shows one line per pin
   with unresolved drift ("Pinned-ref drift"); a pin whose drift is gone drops out. `--work-item` opens one
   work item per pin whose drift is new since the last run. `--json` prints every result.

### Patches: `workgraph agents pending stage patch`

1. `--repo PATH --diff FILE --tests "ARGV" [--only-file PATH] --why TEXT`. The diff must modify exactly one
   existing file (the `--only-file`, or the single file it touches). Adding, deleting, renaming, copying, mode
   changes, binary patches, absolute paths and `..` are refused. A diff that looks like it holds a secret is
   refused.
2. The repo is copied to a throw-away folder and the diff applied there with `git apply`. The tests run in the
   copy under `sandbox-exec` with the ADR-0060 profile: no network, writes only inside the throw-away folder,
   an allow-listed environment (no inherited tokens). Without `sandbox-exec` the patch is staged as
   `untested`. A failing test stages nothing.
3. The proposal (`pending/proposals/patch-*.json`, mode 600) records the repo, file, the file's SHA-256 at
   staging time, the diff, the test command, status and output. One todo names the apply command.
4. `pending show ID` prints the diff and the test result. `pending apply ID` (human-only through the guard)
   refuses when the file changed since staging, runs `git apply --check`, then `git apply`, archives the
   proposal and closes the todo. Nothing is committed or pushed.

## Consequences

- "Which tag runs there?" gets a checkable answer: candidates from git, proofs from the user's own command,
  cross-checked against `origin`, and a review line until the drift is resolved.
- The only network calls are the user's own `git fetch --tags` and `git ls-remote`; the proof command is the
  user's and runs with their environment (it is theirs to trust).
- Copying a large repo for a patch test costs disk and time; tests that need network (dependency installs) fail
  in the sandbox by design and should run against already-installed tools.
- Model-written code now follows the same stage → sandboxed test → human apply path as every other human-only
  change.
