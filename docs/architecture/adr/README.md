# Architecture Decision Records

## One decision series (ADR-0105)

Every decision lives in this directory. New decisions take the next four-digit
number (one more than the highest `NNNN`). Until [ADR-0105](./0105-layered-architecture-one-adr-series.md)
there was a second series in `docs/decisions/` (scaffold and tooling choices,
`001`-`026`); those records moved here **with their numbers kept**, as
`legacy-NNN-….md`, and the investigations moved to
[`../investigations/`](../investigations/README.md). Old `decisions/…` links
redirect to the new pages.

Why a `legacy-` prefix and not new numbers: code comments, tests, commit
messages and other records cite "Decision 023" or "Decision 026 §5"; renumbering
would break every such citation, and `0023` or `0026` would collide with
ADR-0023 and ADR-0026, which already exist. The prefix keeps each citation
findable and unambiguous ("Decision NNN" = `legacy-NNN`, "ADR-NNNN" = `NNNN`).

## Legacy decisions (001-026)

| Decision | Title |
|----------|-------|
| [001](./legacy-001-language-python.md) | Python 3.12+ (supersedes Go ADR) |
| [002](./legacy-002-src-layout.md) | `src/` layout |
| [003](./legacy-003-uv.md) | uv as package manager |
| [004](./legacy-004-ruff-and-black.md) | Ruff lint + Black format (and why both) |
| [005](./legacy-005-mypy.md) | MyPy strict |
| [006](./legacy-006-pytest.md) | Pytest + coverage gate |
| [007](./legacy-007-mkdocs.md) | MkDocs Material |
| [008](./legacy-008-pre-commit.md) | pre-commit hooks |
| [009](./legacy-009-github-actions.md) | GitHub Actions CI — **superseded by ADR-0090** |
| [010](./legacy-010-release-please.md) | Release Please (superseded by ADR-0055) |
| [011](./legacy-011-dependabot.md) | Dependabot — **superseded by ADR-0090** |
| [012](./legacy-012-codeowners.md) | CODEOWNERS |
| [013](./legacy-013-governance.md) | License and community files |
| [014](./legacy-014-milestone-1-boundary.md) | No business logic in M1 (superseded by Decision 015) |
| [015](./legacy-015-core-framework.md) | Core framework M2a scope |
| [016](./legacy-016-coverage-gate.md) | Coverage fail_under 90% |
| [017](./legacy-017-mvp-before-daemon.md) | MVP sync before daemon (defer M4a/M4b) (superseded by Decision 022, ADR-0018) |
| [018](./legacy-018-codegraph-plugin.md) | CodeGraph plugin (M3.1) |
| [019](./legacy-019-graphify-plugin.md) | Graphify plugin (M3.2) |
| [020](./legacy-020-job-handler-wiring.md) | Job handler wiring (M3.3) |
| [021](./legacy-021-workgraph-watch.md) | `workgraph watch` MVP (M3.4) |
| [022](./legacy-022-daemon-lifecycle.md) | Daemon lifecycle (M4a, macOS) |
| [023](./legacy-023-cross-repo-scope-and-non-goals.md) | Cross-repo scope & non-goals (Phase 0; see ADR-0020) |
| [024](./legacy-024-frozen-vision-v1.md) | Frozen vision v1.0 (`VISION.md`) |
| [025](./legacy-025-change-coupling-scoring.md) | Change-coupling scoring (Phase 4) |
| [026](./legacy-026-edge-aware-ranking-fusion.md) | Edge-aware ranking fusion (Phase 5a) |

## ADRs

| ADR | Title | Status |
|-----|-------|--------|
| [0001](./0001-language-go.md) | Core language — Go | Superseded |
| [0002](./0002-plugin-model.md) | Out-of-process plugin model | Accepted |
| [0003](./0003-sqlite-orchestration-store.md) | SQLite orchestration store | Accepted |
| [0004](./0004-eventing-and-cqrs-lite.md) | Eventing and CQRS-lite | Accepted |
| [0005](./0005-jobs-workers-scheduler.md) | Jobs, workers, scheduler | Accepted |
| [0006](./0006-service-manager.md) | Cross-platform service manager | Partially superseded (see 0018) |
| [0007](./0007-git-hooks.md) | Git hook manager | Superseded (see 0017) |
| [0008](./0008-filesystem-watching.md) | Filesystem watching | Partially superseded (see 0017) |
| [0009](./0009-configuration.md) | Configuration | Accepted |
| [0010](./0010-logging-observability.md) | Logging and observability | Accepted |
| [0011](./0011-cli-ux.md) | CLI UX | Accepted |
| [0012](./0012-daemon-ipc.md) | Daemon IPC | Partially superseded (see 0018) |
| [0013](./0013-testing-strategy.md) | Testing strategy | Proposed |
| [0014](./0014-open-source-license.md) | Open-source license | Accepted |
| [0015](./0015-language-python.md) | Core language — Python | Accepted |
| [0016](./0016-manual-di-container.md) | Manual DI container | Accepted |
| [0017](./0017-fs-primary-change-detection.md) | FS-primary change detection | Accepted |
| [0018](./0018-daemon-lifecycle-m4a.md) | Daemon lifecycle & single-instance (M4a) | Accepted |
| [0020](./0020-cross-repo-scope-and-non-goals.md) | Cross-repo scope and non-goals | Accepted |
| [0021](./0021-parsing-boundary-interface-defs.md) | Parsing boundary — interface defs vs language parsing | Accepted |
| [0022](./0022-pluginhost-query-verb-deferral.md) | Defer PluginHost query verbs until Phase 5 | Accepted (deferral resolved by 0024) |
| [0023](./0023-contract-match-via-codegraph.md) | Contract-match call-site discovery via CodeGraph | Accepted |
| [0024](./0024-pluginhost-query-verbs.md) | PluginHost query verbs (Phase 5b) | Accepted |
| [0025](./0025-branch-commit-dimension-honesty.md) | Branch/commit dimension — single-snapshot honesty (Phase 7) | Superseded (see 0032) |
| [0027](./0027-impact-intelligence-affected-tests-services.md) | In-repo affected-test recommendations (Phase 9) | Accepted |
| [0028](./0028-investigation-009-adoption-registration.md) | Investigation 009 adoption — multi-repo sole workgraph; self-checkout provider-first | Accepted |
| [0029](./0029-same-origin-worktree-group-pollution.md) | Same-origin worktree group pollution (Investigation 010) | Accepted |
| [0030](./0030-context-assembly-honesty.md) | Context-assembly honesty (Investigation 011) | Accepted |
| [0031](./0031-worktree-freshness-ancestry.md) | Worktree freshness ancestry honesty (Investigation 012) | Accepted |
| [0032](./0032-environment-aware-snapshot-and-datasource-blast-radius.md) | Environment-aware snapshot isolation and cross-repo datasource blast radius | Accepted (supersedes 0025; amends 0020) |
| [0033](./0033-local-only-tool-call-logging.md) | Local-only tool-call logging (`tool_call_log`, Investigation 041) | Accepted |
| [0034](./0034-r40-consumer-side-parsing-boundary-exception.md) | R40 consumer-side (Feign) wildcard-import fallback — narrow ADR-0021 exception | Accepted |
| [0035](./0035-workgraph-refs-scope.md) | `workgraph_refs` MCP tool scope | Accepted (option a: same-file structural co-occurrence) |
| [0036](./0036-failed-job-trend-persistence.md) | Persistent failed-job trend (R34) | Accepted (option a, reset on success) |
| [0037](./0037-nested-repo-discovery-scope.md) | Nested-repo discovery under an already-discovered member | Accepted (option c: manual opt-in) |
| [0038](./0038-daemon-self-update.md) | Daemon self-update (`workgraph update` LaunchAgent) | Accepted |
| [0039](./0039-external-tool-self-update.md) | Keep codegraph and graphify current through `workgraph update` | Accepted |
| [0040](./0040-self-update-source-from-origin.md) | Self-update source resolved from the checkout's `origin` | Accepted |
| [0041](./0041-reindex-on-external-tool-upgrade.md) | Force-rebuild every index after a codegraph or graphify upgrade | Accepted |
| [0042](./0042-agent-hub.md) | Agent hub — one MCP registry, skills folder and AGENTS.md for every AI client | Accepted (widens 0020) |
| [0043](./0043-agent-hub-hooks-and-capability-map.md) | Agent hub — hook sync, capability map and orchestration chains | Accepted (extends 0042) |
| [0044](./0044-agent-hub-lessons-loop.md) | Agent hub — lessons loop with gated promotion | Accepted (extends 0043) |
| [0045](./0045-agent-hub-guard-doctor-mcp-update.md) | Agent hub — production guard, doctor, official MCP updates, update-proof setup | Accepted (extends 0044) |
| [0046](./0046-codegraph-index-self-repair.md) | CodeGraph index self-repair (index folder without a database, old-schema index) | Accepted (amends 0041) |
| [0047](./0047-hub-consent-undo-and-a0-hardening.md) | Hub consent and undo (`hub.json`, `agents init/uninstall/restore`), failed-job management, explained split brain, macOS-only entry, repo hygiene | Accepted (narrows 0042 rule 3) |
| [0048](./0048-clients-and-rules-as-data.md) | AI clients, quirks and doctor rules as data (`clients.toml`, `~/.agents/clients.toml`, `~/.agents/doctor.json`) | Accepted (extends 0042) |
| [0049](./0049-human-action-queue.md) | Human action queue (`workgraph agents todo`) | Accepted (extends 0044) |
| [0050](./0050-mcp-server-lifecycle.md) | MCP server lifecycle: test, risk labels, launch-time secrets (`env_from`), add/remove, secret scan | Accepted (extends 0042, 0045) |
| [0051](./0051-index-trust.md) | Index trust: `repos health`, extractor coverage gaps, `graphify-ignore suggest`, skill and instruction checks | Accepted |
| [0052](./0052-checkout-roles-and-pinned-refs.md) | Checkout roles, `worktree pin/list/role`, MCP `workgraph_checkouts` | Accepted (completed by 0057; extends 0032) |
| [0053](./0053-triggers-preflight-team-profile.md) | Prompt triggers as data, `workgraph preflight`, team profile (servers) | Accepted (extends 0043) |
| [0054](./0054-data-connections-for-ide-tools.md) | Data connections for IDE database tools (`agents connections`) | Accepted (completed by 0057; extends 0050) |
| [0055](./0055-local-version-bump-and-self-install.md) | Local version bump and self-install on commit | Accepted (supersedes Decision 010) |
| [0056](./0056-hub-continuity-safety-and-review.md) | Work log, backup, read-only proxy, gate, guard parsing, session block and review (plan v2 wave 1) | Accepted |
| [0057](./0057-connections-checkouts-setup-and-mcp-part2.md) | Connection matrix, secret files, checkout roles, setup plans, run configurations, bundle, MCP part 2 (plan v2 wave 2) | Accepted |
| [0058](./0058-machine-interface-backup-precision-grounding.md) | Work log `--json`, hub project, whole-word backup terms, `backup check`, `verify-text` (plan v3 wave 1) | Accepted |
| [0059](./0059-agent-file-lint-and-doc-splitter.md) | `agents lint` (budgets file, owners by content, strict front matter, opt-in pre-commit) and `agents split-doc` (plan v3 wave 2) | Accepted |
| [0060](./0060-stage-and-apply-human-only-files.md) | `agents pending stage\|list\|show\|apply\|reject` for hooks, triggers, chains, guard and client hooks (plan v3 wave 3) | Accepted |
| [0061](./0061-local-models-provider-and-delegation.md) | Free local models as a managed provider: `agents models`, `agents delegate`, MCP `workgraph_delegate`; amends VISION principle 4 for the hub | Accepted |
| [0062](./0062-pending-work-brief.md) | Pending-work brief: `agents brief` per repo/branch, morning and Friday-night slots on opening the laptop, local models only; router refuses cloud tags | Accepted |
| [0063](./0063-learn-from-daily-tooling-commits.md) | `agents learn`: ledger of every tooling commit on a watched branch, themes as data, a decision per commit, `learn check` proves completeness against the plan | Accepted |
| [0064](./0064-chat-handoff.md) | `agents handoff`: long-chat signals from transcript readers as data, grounded capsule outside the hub, prompt/pre-compact/session-start hooks via sync, rule for other clients | Accepted |
| [0065](./0065-jobs-preconditions-triggers-remedies.md) | `agents schedule`: one dispatcher LaunchAgent, jobs with preconditions (defer, never degrade), event triggers, one report per run, remedies table with allow-listed repairs | Accepted |
| [0066](./0066-source-preflight-and-credential-fallback.md) | `agents preflight`: every MCP server and connection checked concurrently, blockers first with fixes; ordered credential sources; `preflight --history` finds pushed secrets and asks for rotation | Accepted |
| [0067](./0067-mcp-profiles-hub-search-result-shaping.md) | MCP profiles (registry subsets, mode-600 client files, production only behind proxy + gate), hub search (`workgraph_search corpus=hub`, `agents search`), result shaping at the proxy (`fields`, `max_items`, `max_bytes`, stored full result) | Accepted |
| [0068](./0068-mode-watch-ranked-review-hook-health.md) | Secret-file mode watch, ranked top-5 review with lesson groups, e2e skill archive and old-step answers, hook health per client; VS Code and Junie hook formats verified | Accepted |
| [0069](./0069-pinned-ref-drift-and-patch-staging.md) | `worktree pin --check-newer`: newer tags per series, user proofs cross-checked with `ls-remote`, rollback, recovery, apply on clean detached pins; `pending stage patch`: one-file diff tested in a sandboxed copy, human applies | Accepted |
| [0070](./0070-local-model-clients-and-adopt.md) | Local-model front ends (Continue, Zed, opencode) as client-table rows checked for loopback, liveness and installed models; Continue config from router picks; `agents adopt` turns personal scripts into argument-compatible aliases with fallback; setup plan `personal-productivity` | Accepted |
| [0071](./0071-openai-compatible-model-runtimes.md) | LM Studio and llama.cpp as model runtimes: one OpenAI-compatible adapter behind the loopback rule, picked by `WORKGRAPH_MODELS_RUNTIME` or models.json; no installs there; licences declared in models.json; thinking off by default; Continue provider follows the runtime | Accepted |
| [0072](./0072-query-cost-guard.md) | Query-cost guard: a relay layer after the read-only allow-list, rule sets per store kind (document, key-value, SQL, stream) as data, planner-only pre-flight, fail closed, tighten-only user policy, `isError` refusals counted per rule | Accepted |
| [0073](./0073-plan-status-checked-against-evidence.md) | `agents plan check`: a `tracker.yaml` per plan with evidence checks (path, grep, no_grep, glob_min, git_ancestor, test), stale and failed items both fail, generated README status block (`--write`), `--freeze` gate that never tags; `learn check` reads tracker ids | Accepted |
| [0074](./0074-precommit-secret-and-dump-guard.md) | `agents precommit install\|run\|baseline\|status`: hook that never overwrites, names refused by pattern as data, built-in or gitleaks scanner (missing scanner blocks), fingerprint baseline so only new findings fail, guard asks before `--no-verify` and treats `baseline` as human-only | Accepted |
| [0075](./0075-scored-replay-bench.md) | `agents bench run\|compare\|list\|route`: labelled cases as data, local model or user command as runner (no cloud calls), one ledger line per run with commit, hashes, scores and preconditions (unproven runs invalid, never best), compare exits 1 when worse, best valid model can be pinned in models.json routes | Accepted |
| [0076](./0076-adopt-launchagents-into-schedule.md) | `agents adopt --launchd LABEL`: a hand-written LaunchAgent becomes an `agents schedule` job (calendar, interval, network/login triggers, env, cwd), faithful or refused with a blocker; plist kept for `--undo`; doctor lists adoptable and blocked agents | Accepted |
| [0077](./0077-daily-study-cards-on-lock-screen.md) | `agents study`: a daily interview concept (overview, diagram, questions with full answers) written by local models (writer, reviewer, embedder picked from installed models), shown as rotating lock-screen cards outside quiet hours; own wallpaper restored inside them | Accepted |
| [0078](./0078-computer-clock-is-now-for-local-models.md) | Every local-model chat gets the computer's current date, time and UTC offset in front of its system prompt (both runtime adapters), so models never answer as of their training cutoff | Accepted |
| [0079](./0079-daily-evolve-loop.md) | `agents evolve`: a daily job runs the repos' own checks, opens work items on regressions, keeps only model ideas that cite real facts and pass a cross-family review, and derives each accepted idea's progress from evidence checks that all failed when it was accepted | Accepted |
| [0080](./0080-feature-graph-for-self-improvement.md) | `agents improve`: every feature unit, its import, shared-data and change-history links, dependents, tests and gaps are found from the code, and fed to evolve as facts so any existing or new feature, dependent and cross feature gets improvement ideas | Accepted |
| [0081](./0081-career-evidence-debriefs-and-text-mocks.md) | `agents career`: a private brag log drafted from the developer's own work evidence and confirmed by hand, a debrief bank of generalised real interview questions, and text design/behavioural mocks with pushback graded by two judges of different families | Accepted |
| [0082](./0082-per-feature-quality-metrics-with-trend.md) | `agents improve metrics` and `status`: features declare quality metrics in a `feature.toml` beside their code; each run is logged with commit, models and golden hash, and a drop beyond the noise band of the last 7 runs opens a work item | Accepted |
| [0083](./0083-career-job-leads-in-your-hours.md) | `agents career leads`: daily remote job leads from public board APIs, filtered by where the developer may be hired from and by overlap with their own work window (DST-aware), ranked AI-first with reasons; a local model may only quote the hours sentence; promote to the `career jobs` pipeline | Accepted |
| [0084](./0084-career-leads-board-and-resume-choice.md) | `career leads` board: one fixed 127.0.0.1 URL for a pinned tab that reloads after each run, an *I applied* button that writes the pipeline with the résumé sent, and a rule-based résumé suggestion per lead; opens in the developer's Chrome profile by email | Accepted |
| [0085](./0085-career-direct-apply-and-form-answers.md) | `career leads`: link the employer's own application form (post links, verified public Greenhouse/Lever/Ashby boards, board redirects), list board-only leads apart; show each form's fields (exact for Greenhouse) with answers from `career profile`, fixed rules and on-request local-model drafts from the résumé | Accepted |
| [0086](./0086-career-web-search-for-application-links.md) | `career leads`: when no direct form is found, query an official search API (Google Programmable Search or Brave, the developer's own key from the Keychain) and accept only an ATS form or the company's own job page; daily query cap; never scrape result pages | Accepted |
| [0087](./0087-model-hours.md) | Model hours: one setting (`agents models hours`, e.g. Mon-Fri 09:00-17:30); background model work (dispatcher jobs, `--scheduled` commands) waits for it via `HoursGate` in `make_runtime`; `models` jobs catch up a missed slot when the hours open; study and `localai` follow it; typed commands never wait | Accepted |
| [0088](./0088-career-coding-practice-analysis.md) | `career coding`: LeetCode (browser sign-in, own data) and Codeforces (public API) submissions analysed by rules: mistake labels from verdict and failing test, weakness per core topic, readiness per round, do-next lists; daily job syncs monthly, weekly while you practise (public-profile activity check switches it); AtCoder via AtCoder Problems; local-model "why it failed" notes from failed vs accepted code become study review cards | Accepted |
| [0089](./0089-wfh-and-hours-for-all-model-work.md) | Model hours can apply to all model work (`models hours --applies-to all`: typed commands, MCP, delegate) and work-from-home days (`models wfh on|off|--days`) turn every local-model call off; `localai` follows both; absent keys keep ADR-0087 | Accepted |
| [0090](./0090-no-paid-services.md) | workgraph uses nothing that costs money: no GitHub Actions, Dependabot or other hosted CI (pre-commit hook + test refuse them); `scripts/check.sh` runs every gate locally; evolve probes read a local check script or Makefile before CI files | Accepted |
| [0091](./0091-career-presence-linkedin-github-sync.md) | `career presence`: LinkedIn data export is the source for who you are, GitHub for what you built; `sync --apply` (or the daily job with `auto_apply`) updates GitHub fields, LinkedIn link and a recruiter-first profile README; `linkedin-kit.md` lists what to paste back; `status` scores the profile out of 100 | Accepted |
| [0092](./0092-no-cloud-models.md) | workgraph never uses a cloud model in any feature: every runtime adapter refuses a `*-cloud` model before any call (`require_local_model`), and a test fails on any cloud model SDK, API host or headless agent CLI in `src/` | Accepted |
| [0093](./0093-free-local-ai-for-interview-prep.md) | Seven free, local capabilities that each improve a real interview round: FSRS + concept mastery, hybrid FTS5/vector retrieval, Gossip Glomers and MIT 6.5840 labs, talk transcripts, LLD/SOLID graders, FDE customer simulator, story redaction and postmortem drills; no new required dependency | Accepted |
| [0094](./0094-socratic-tutor-learning-first.md) | Learning before building: `study tutor` asks the questions behind a pack's core story (problem, obvious fix, why it breaks, the idea, a what-if) one at a time, hints instead of answers, teaches only from checked packs and notes, grades an explain-back, feeds mastery and revisit packs; opens `study session` | Accepted |
| [0097](./0097-feature-status-and-issue-ledger.md) | `agents health status [FEATURE]` shows every scheduled feature with its exact issues; an issue ledger (open, contained, fixed, reopened, quiet) with stable ids makes a fix permanent (`health brief ID`, `health fixed ID`, reopened when seen again); playbook re-queues talks that failed on transient errors | Accepted |
| [0098](./0098-feature-log-and-rule-based-autofix.md) | `workgraph.featurelog`: every command and marked sub-feature writes start/end/problem JSON lines (nested paths across processes, file:line, fingerprints, stalls); `health features` shows the tree; `health run` fixes by rules (allow-listed repairs, transient re-queue) and asks a local model only to name unknown causes | Accepted |
| [0099](./0099-feature-log-reasons-and-audit-trail.md) | Feature log records why a command failed (stderr tail) and where (`cwd`); `featurelog.verdict` makes a gate's refusal `refused`, SIGTERM/SIGHUP write `stopped` (no false stalls); hash-chained audit trail of every fix, undo, autofix decision and local-model triage (`health audit --verify`); a fix that does not hold is escalated, not repeated | Accepted |
| [0100](./0100-health-watch-hour-to-year.md) | Hourly `health watch`: closed hours/days kept as summaries (weeks, months, years built from them, so they outlive the 30-day log), each compared with the period before (new failure kinds, worse features, bursts), one banner per period with news, rule autofix every hour; `health period KIND [KEY]` | Accepted |
| [0101](./0101-ollama-vs-llamacpp-runtime-bench.md) | `models runtime-bench`: the same GGUF file through Ollama and a private `llama-server`, speed, load time and peak memory, daily report and a verdict over the last 10 days; office-day job inside the model hours | Accepted |
| [0102](./0102-one-state-layer.md) | One state layer (`workgraph.state`): atomic JSON/text writes (unique temp + fsync + rename), locked appends, SQLite with a busy wait (WAL for ours, read-only/immutable for other apps'), every subprocess call timed; `tests/test_state_bans.py` refuses the old patterns | Accepted |
| [0103](./0103-no-silent-failures.md) | No silent failures: `report.swallow` turns a caught error into a health issue with file:line; one clock (`workgraph.clock`); ruff DTZ/BLE/S110; never-ran jobs, fixes that did not hold, moved job boards (never removed) and per-site index failures as issues | Accepted |
| [0104](./0104-output-contracts-and-feature-completeness.md) | Output contracts on `Job.writes` (fresh_within, min_bytes, json, check); a run that left a broken output is `incomplete` (`output-missing`/`output-stale`/`output-invalid`); built-in contracts in code with a ban test; known skip reasons; `input-missing` after 3 runs; per-feature `[[complete]]` checks in `health status`; e2e smoke tests; 7-day study gate test | Accepted |
| [0105](./0105-layered-architecture-one-adr-series.md) | Five layers (platform, core, hub, features, entry), imports point downward only, features independent, no package cycles; enforced by import-linter in `scripts/check.sh` with an `ignored_imports` baseline that only shrinks; moved modules keep their old path as an alias | Accepted |
| [0106](./0106-prepared-apply-queue.md) | Prepared apply queue: setting `queue_size` (0 = off, board unchanged); the board's top leads in board order (job-board links last, marked) get form lookup, résumé file, form fields and rule answers any time, model drafts only in model hours (job `career-leads-prepare`, models=True, or the daily run); no model work for leads first found earlier unless queued on their first day; drafts cached, number check kept | Accepted |
| [0107](./0107-one-click-form-fill.md) | One-click form fill: setting `autofill` (off = board unchanged); a bookmark runs `fill.js` on the application page, reads the real form, gets answers through a helper window on the board (`/fill/bridge`, token never on the page; GH/Ashby CSP blocks 127.0.0.1), fills and outlines green/orange, attaches the résumé, never submits; Mark as applied = the board's `/api/applied`; CORS only for ATS/employer origins with Private Network Access; résumé only from the tailored folder or the config | Accepted |
| [0108](./0108-self-install-version-folders.md) | Self-install builds each version in `<uv>/workgraph-versions/<id>/workgraph` and switches the fixed `<uv tools>/workgraph/{lib,bin}` symlinks with `rename(2)`, so a running job, MCP session, hook or daemon keeps the version it started from; the package pins its import paths at start; stored paths stay fixed (`stable_tool_path`, R28); 600 s install limit (timeout = still owed); keep 3 / in use / < 6 h; `rollback`; lock-based option rejected (cannot cover MCP sessions, installer starves) | Accepted |
| [0109](./0109-one-inbox-over-every-queue.md) | `agents inbox`: a read-only view over every queue that waits for the developer (health, jobs, evolve, feedback, learn, todo, work, lessons, doctor, hub review); one item model (source, id, title, priority, age, next command), each adapter counts what its queue's command counts; priority class defect > decision > step > review > idea, then oldest first; duplicates merge on shared keys, stale hub-review lines drop; slow queues cached for the hook; archive (off by default) never touches a queue and restores; weekly digest; session start prints one line, old lines behind a setting for one release | Accepted |
| [0110](./0110-study-sub-packages.md) | Study's 248 flat modules become ten sub-packages, highest first: commands, tutoring, videos, pack, siteindex, browser, learnsites, notes, cards, core; each imports only those below (layers + acyclic siblings inside the ADR-0105 contracts, empty baseline); every old path is an alias of the moved module; 14 upward imports late-bound through `core/upcall` on a list that only shrinks; reader and plan-cache keys pinned through the move | Accepted |
| [0111](./0111-siteindex-page-lifecycle.md) | The website index's page lifecycle is one state machine (`siteindex/lifecycle.py`): states grouped into outcomes, named moves, retry schedules as data; every status write goes through it and a move outside the table is reported, never silent, and still made; recorded real pages test each reader without the network | Accepted |
| [0112](./0112-job-step-imports-and-memory-gate.md) | Each job step is checked for missing Python modules with the scheduler's own interpreter (at `schedule add` and daily in health, with the exact fix command); a job with `requires: memory` loads a local model only when it fits in free memory, else a configured smaller one, else it is deferred | Accepted |
| [0113](./0113-closed-loop-scorecard-tiers-and-calibrated-judges.md) | Quality metrics have three tiers never merged into one score (guardrail: any worsening is a regression; success: the noise band; observe: shown only) and a series missing from its feature's latest run reads NOT MEASURED; the evolve report flags a reviewer whose score no longer separates ideas and how long each decision has waited; a scheduled evolve run resumes from saved probe results, a timeout is never a baseline, an accepted idea can be tied to a metric that must rise, a job failing the same way 3 times waits for its next slot, and `improve golden` checks golden set balance | Accepted |
| [0114](./0114-indexing-survives-restarts-and-sees-every-git-operation.md) | Indexing survives restarts and sees every git operation: the HEAD reflog triggers a sync too (commits in linked worktrees), rename destinations count, jobs interrupted by a stop are queued again, vanished or code-less repos are not failures, and the daily update restores a lost watch agent; tests never touch the real daemon |
| [0115](./0115-measuring-the-site-index-never-changes-the-goal.md) | Measuring the website index never changes the goal: an audit mark pins its page but teaches no topic, marks on single pages leave the goal's version and score only their own page, words of any page (measured lists) are never learned, and a real goal change rescores the sites with the most goal pages first | Accepted |

New decisions get the next number. Change a decision only by **superseding** ADR (new file + status update), never silent rewrite of history.
