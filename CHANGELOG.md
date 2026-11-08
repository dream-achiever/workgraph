# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Release Please maintains release PRs from Conventional Commits. This file is the
human-readable history; Release Please will reconcile it on release.

## [0.9.0](https://github.com/dream-achiever/workgraph/compare/workgraph-v0.8.0...workgraph-v0.9.0) (2026-11-08)


### Features

* **agents:** add agent hub (workgraph agents), share IntelliJ idea MCP, reinstall on every git pull (ADR-0042) ([3816ee2](https://github.com/dream-achiever/workgraph/commit/3816ee24b2ff7415bd3f107fc56890208e8f69f2))
* **agents:** re-hide unhidden repos automatically once the agent-file edit is pushed; add agents hide (ADR-0042) ([5607e45](https://github.com/dream-achiever/workgraph/commit/5607e453be3a1108b6acb02a1faade67a60cd730))
* background reindex, auto-reinstall workgraph and its MCP on git pull/push ([3b47334](https://github.com/dream-achiever/workgraph/commit/3b473341fc54459f280b0f820a8aaf2a588fe9ff))
* **cli:** add `workgraph setup` for one-shot daemon auto-provisioning ([bfa42f3](https://github.com/dream-achiever/workgraph/commit/bfa42f3c1793640de26445d7b38b1643bbd4e77f))
* **cli:** add top-level daemon lifecycle aliases + restart command ([df398a8](https://github.com/dream-achiever/workgraph/commit/df398a8f07140274f97a80fa35857e890be0510a))
* **cli:** add workgraph doctor for multi-surface data_dir split-brain diagnosis (R17) ([6c266f7](https://github.com/dream-achiever/workgraph/commit/6c266f7bbf07e856e3d1a0a1b366d8659aaa45c6))
* **cli:** add workgraph mcp-init generator subcommand (Investigation 025) ([09a7d62](https://github.com/dream-achiever/workgraph/commit/09a7d6297f524d89d8275d71a030c81ec4e832c5))
* **config_refs:** field-aware GitHub Actions workflow scanning, fixes latent FP (Investigation 043, R37) ([d320937](https://github.com/dream-achiever/workgraph/commit/d320937306fb657ff16199d67153b131f66406e7))
* **config_refs:** field-aware K8s manifest image: scanning, fixes latent FP (Investigation 044, R38) ([71fdb28](https://github.com/dream-achiever/workgraph/commit/71fdb2807a97e6883f5a1b100482a98fd478a705))
* **config,log:** complete ADR-0009/0010 precedence+log-sink; amend ADR-0002/0004/0007/0011; file Investigation 047 ([2e2ad7a](https://github.com/dream-achiever/workgraph/commit/2e2ad7a5b9531de0f1c330f807f419a506b53af0))
* **config:** expand ${workspaceFolder} paths for MCP dogfood ([624bb3e](https://github.com/dream-achiever/workgraph/commit/624bb3e947a77bf5aebe34db08421b5f29d3b1c3))
* **cross-repo:** Phase 8 schema — generation publish + environments/datasources (ADR-0032) ([296719e](https://github.com/dream-achiever/workgraph/commit/296719e77407f5839d91ae6e9e26ad3849af63cd))
* **daemon:** add self-update (workgraph update + StartInterval LaunchAgent, ADR-0038) ([9c8cf0e](https://github.com/dream-achiever/workgraph/commit/9c8cf0e74306aa1f4930476174b508d49178f806))
* **daemon:** auto-update codegraph/graphify and fix self-update source resolution (ADR-0039, ADR-0040) ([5927434](https://github.com/dream-achiever/workgraph/commit/5927434924fca1a31179363039bbb8a68366286b))
* **doctor:** decide ADR-0037 nested-repo discovery as manual opt-in; add doctor hint ([77f99fa](https://github.com/dream-achiever/workgraph/commit/77f99fa28a46735e2e6ae37ac2edf69728902c83))
* **doctor:** surface FAILED jobs read-only (R34, Option A) ([8f4e662](https://github.com/dream-achiever/workgraph/commit/8f4e6629c7a3dfe200b5b8fac681849a8a7e083e))
* **graph:** add Cargo.toml, Terraform provider, Dockerfile edge coverage ([ee5c6e0](https://github.com/dream-achiever/workgraph/commit/ee5c6e0b494a6d4f9e355d9a2768d1148529dec5))
* **graph:** CODEOWNERS repo-level ownership annotation (Investigation 037) ([be15c46](https://github.com/dream-achiever/workgraph/commit/be15c46cf6823187cd4638a2ae9b2526301f9046))
* **graph:** field-aware docker-compose config_reference scanning ([455820e](https://github.com/dream-achiever/workgraph/commit/455820e374fae933ecba0f023bb9d99df3491a7f))
* **graph:** match compose depends_on inline/flow + condition-mapping forms ([b04bfdb](https://github.com/dream-achiever/workgraph/commit/b04bfdb3c81ef2d77cdf2435528be3d3ba054221))
* **graph:** Phase 4 change_coupling via Decision 025 scoring ([2297ea3](https://github.com/dream-achiever/workgraph/commit/2297ea3f1bae37b2cf731e61f84a71027aa4308b))
* hub consent and undo, clients as data, action queue, MCP lifecycle, index trust, checkout roles, triggers and preflight, data connections (ADR-0047..0054) ([3e0701b](https://github.com/dream-achiever/workgraph/commit/3e0701bf959112de87b537023fc860ed99c77b60))
* **mcp,doctor:** ship workgraph_refs (ADR-0035) and job_failure_trends (ADR-0036) ([1e80eee](https://github.com/dream-achiever/workgraph/commit/1e80eeeeb662118dc9eeaf94185dcf43fd690c5f))
* **mcp/context:** ship Phase 11 engineering-memory docs provider ([2441513](https://github.com/dream-achiever/workgraph/commit/2441513fb7b9a5d1d27f898727ce181bcdfb67c5))
* **mcp:** Phase 1.5 workgraph_context walking skeleton ([91eba95](https://github.com/dream-achiever/workgraph/commit/91eba95a5ba8b9379f59f04e2c1ce724a4f3f1a4))
* **mcp:** pin workgraph_blast_radius reads to one generation via read_transaction ([9c8071d](https://github.com/dream-achiever/workgraph/commit/9c8071dc7e2235c2bf2f60cb952345d03b4b8729))
* **mcp:** propagate generation pinning to workgraph_coupled_repos; resolve affected_tests as N/A ([df30fbd](https://github.com/dream-achiever/workgraph/commit/df30fbd3521feea56fa8217f183dc0c846841ef1))
* **mcp:** ship Phase 7 honesty and affected-tests recommendations ([6449e34](https://github.com/dream-achiever/workgraph/commit/6449e34b2168e9a54aef96ebf71c690c90e69216))
* **mcp:** ship workgraph_files (Phase 12 close-out), document R41 pydantic-settings drift ([bb3df18](https://github.com/dream-achiever/workgraph/commit/bb3df18381708a09d65ce9f9369a5de22c1c5ca9))
* **phase8b:** propagate datasource hop to coupled_repos + CLI blast-radius ([e321f8a](https://github.com/dream-achiever/workgraph/commit/e321f8aea06d37ddde877925cad21c64ed53f0d5))
* **repos:** Phase 1 repo groups with suggest-only discovery ([9f53f82](https://github.com/dream-achiever/workgraph/commit/9f53f82d37ceb4de75f0f361925b2c790a525482))
* ship workgraph_search (Phase 12) + structural grep lockout (preToolUse/Grep + shell); amend ADR-0030 ([a98b70c](https://github.com/dream-achiever/workgraph/commit/a98b70cfcda7a00802fcd5ca4222092ca4c55904))
* **stats:** tool_call_log logging layer, Phase A (ADR-0033) ([2aa8f35](https://github.com/dream-achiever/workgraph/commit/2aa8f352287d4e5d1a0ba1bb4ca54c49c6172f56))


### Bug Fixes

* **agents:** require approval for MCP servers and skills sourced from repo files (ADR-0042) ([e1f0cc8](https://github.com/dream-achiever/workgraph/commit/e1f0cc8af3f02326eaf92d1920fc56648b0656e5))
* **codegraph:** self-repair index folders without a database and old-schema indexes (ADR-0046) ([9a0b3eb](https://github.com/dream-achiever/workgraph/commit/9a0b3ebffafc34df200eca497bac8a42f13fadd5))
* **contracts:** discover provider routes via CodeGraph @RestController scanning, fixes R39 ([363b3b0](https://github.com/dream-achiever/workgraph/commit/363b3b07b473e3598bfc70f8437bad7bfb27391f))
* **contracts:** switch provider route discovery to CodeGraph's native route node kind, mitigates R40 ([eb05fbd](https://github.com/dream-achiever/workgraph/commit/eb05fbd8c94504ba6ea0f1aaed5746b3107d8299))
* **cursor-hooks:** remove undocumented jq dependency; fail closed if python3 is missing (R30) ([aede5b2](https://github.com/dream-achiever/workgraph/commit/aede5b247cf02bc850b5255678f2ccc54514b0f1))
* **cursor:** deny codegraph MCP/shell execution in this repo via hooks ([7ebaa3f](https://github.com/dream-achiever/workgraph/commit/7ebaa3f0b64c4c0500a3cc7d226c195da0f892c5))
* **cursor:** reopen dev-tooling routing to CodeGraph/Graphify (ADR-0028 2026-08-07 amendment) ([e1c167d](https://github.com/dream-achiever/workgraph/commit/e1c167d28ccf6a58bd860bed051ae31eb0a98763))
* **daemon,graphify,config:** resolve launchd test flake, graphify LLM-key gap, and env casing; investigate MCP reconcile + edge_aligns fallback ([8f0df6e](https://github.com/dream-achiever/workgraph/commit/8f0df6e178fbfb0760a55d2e072414220ccb5ea7))
* **daemon:** clarify status after uninstall; full state cleanup ([61abaaa](https://github.com/dream-achiever/workgraph/commit/61abaaa67f2e666aaf0b75cb1877fc5edf75512f))
* **daemon:** close R28's uv-tool-install gap; add structural guards against resolved-path persistence (R29) ([cad635c](https://github.com/dream-achiever/workgraph/commit/cad635ce1f31c6ccd9de6f0121a0c8fff1b77ae2))
* **daemon:** stop via launchctl bootout so KeepAlive cannot restart ([e00e58d](https://github.com/dream-achiever/workgraph/commit/e00e58d470ea7e2ee80acdaf2a2e44ddb5f686ae))
* **daemon:** thread label through uninstall_daemon; docs(investigations): validate datasource scanner against real config, reprioritize R19 ([5ae466e](https://github.com/dream-achiever/workgraph/commit/5ae466e632b0a9f82bf922437a33c919c247da93))
* **daemon:** uninstall requires --confirm when data_dir holds real state ([d8f1c4f](https://github.com/dream-achiever/workgraph/commit/d8f1c4fc798a6f2991d4201f353400e9795dee1c))
* **deps:** cap mcp&lt;2 to keep uv tool install / pipx (lockfile-blind) resolution working + ci: add uv-tool-install job verifying the documented install path ([43aae72](https://github.com/dream-achiever/workgraph/commit/43aae72e058c9fe78c6a2d3757a0d81561552cee))
* **deps:** pin pydantic-settings&lt;2.15; make submodule layout explicit ([63e521a](https://github.com/dream-achiever/workgraph/commit/63e521a17fe88bddd02e14541371cfa34e877e8f))
* **discovery,scheduler:** isolate reconcile/tick publish and signal calls (R26) ([b9b8e9f](https://github.com/dream-achiever/workgraph/commit/b9b8e9f0cd0782ed6074fe426589f6db8e667b41))
* **discovery:** suppress same-origin worktree edges (ADR-0029) ([734b6cc](https://github.com/dream-achiever/workgraph/commit/734b6ccc3f40431e3a5395196fe568af62823843))
* **doctor,ranking:** honor injected Platform in MCP resolve; query-gate structural edges ([6544c3c](https://github.com/dream-achiever/workgraph/commit/6544c3ca12e16920480868d3c7f452592974c4c9))
* execute Investigation 027 recovery; add standing external-binary dependency audit (R31) ([2357fe6](https://github.com/dream-achiever/workgraph/commit/2357fe63b8f2fa6c19e58ce742ccce3dad9148d7))
* **freshness:** reject foreign graphify stamps; Phase 7 honesty + EM ADRs ([b5d529e](https://github.com/dream-achiever/workgraph/commit/b5d529e592ec1ce093df5ced1c465cf581045e86))
* **freshness:** treat non-ancestor worktree stamps as foreign ([35a2f02](https://github.com/dream-achiever/workgraph/commit/35a2f02f6ff4878dd5259a1c056d3a5fe8bc70d6))
* **gitignore:** .obsidian/ pattern was merged with *.log, never matched ([beaca73](https://github.com/dream-achiever/workgraph/commit/beaca7321b04361597b6ceaa12d630a20d9e22c9))
* **graph:** widen datasource scanner key regexes for real Kafka/Mongo config shapes (R21) ([f8d84b0](https://github.com/dream-achiever/workgraph/commit/f8d84b010757c92e27e9c404e5e234da17e22424))
* harden production reliability for lock storms, retries, and isolation ([318c3b9](https://github.com/dream-achiever/workgraph/commit/318c3b91d8fc1986666fa8ecb8dfa4f94f20c093))
* **mcp:** ADR-0030 context-assembly honesty for inv011 H1–H5 ([a1ab573](https://github.com/dream-achiever/workgraph/commit/a1ab573530d5acd163af5930f9da843dd984c970))
* **mcp:** delete edge_aligns' _edge_tokens fallback to stop spurious snippet boosts (R20) ([69dae80](https://github.com/dream-achiever/workgraph/commit/69dae809da7b1123d12878c77ec1598440e1c9ea))
* pin black 26.5.1, resolve mkdocs strict link warnings, add staleness.py coverage, rename decision-021, document bare-repo worktree shape ([63a26bb](https://github.com/dream-achiever/workgraph/commit/63a26bb51fad619e90e75a9b492a6edc3a160cb1))
* **plugins:** pass cwd=repo_path to Graphify/CodeGraph subprocess calls (R19) ([d9b9af7](https://github.com/dream-achiever/workgraph/commit/d9b9af77fd236ff7b1dcdbf565ff50adebd73871))
* R35 worktree move loses repository identity, R36 suggest surfaces missing repos ([12de905](https://github.com/dream-achiever/workgraph/commit/12de905f5399c0a73ad039208db12ce1d2c23ff5))
* **release:** restore 0.8.0 version-authority baseline after erroneous Release Please merge ([44d8fa3](https://github.com/dream-achiever/workgraph/commit/44d8fa39914d8ac11852bc32489afe5d1b85fbe6))
* **tests:** make test_doctor.py CLI-level fixtures host-OS-agnostic; fix stale roadmap status line ([c8fb48d](https://github.com/dream-achiever/workgraph/commit/c8fb48da876f6f334a3da8179c0c539c0097aa56))
* **watch:** signal all active repos on daemon restart (R33) ([240a6c3](https://github.com/dream-achiever/workgraph/commit/240a6c3f9c5c4c0bea054fe41f28bbe1326c2c6d))


### Documentation

* add CODEOWNERS/CI-workflow/K8s-manifest/tool_call_log phases to CROSS_REPO_ROADMAP, reframe Windows parity as not-scheduled in MILESTONES ([a283e1f](https://github.com/dream-achiever/workgraph/commit/a283e1f925f0aeba66c2657c2e1cd62a03fb61b6))
* add Investigation 025 — production install mechanism evaluation ([182a489](https://github.com/dream-achiever/workgraph/commit/182a4892a8a0279baa16e6481b9b292944bce7e1))
* add Investigation 026, gRPC/protobuf contract_match feasibility ([bc1f4c0](https://github.com/dream-achiever/workgraph/commit/bc1f4c0adf79a84a41b327af85860aaffdbd51e3))
* add Investigation 027, live repo_groups regression + R25 ([4f36e66](https://github.com/dream-achiever/workgraph/commit/4f36e66c8c1668dc2720e2cf2cb77aa44bf84222))
* add Investigation 028, exception-handling audit ([822d62f](https://github.com/dream-achiever/workgraph/commit/822d62f470176da706c484820b8aa6e42b4aef69))
* add Investigation 029, Terraform module block feasibility ([a6c68b6](https://github.com/dream-achiever/workgraph/commit/a6c68b68ae3e141b160b36e7db872cc97440b4a4))
* add Investigation 030, Phase 11 engineering-memory design ([6e790ad](https://github.com/dream-achiever/workgraph/commit/6e790ad961cc585e2201edf1da89d12337d6c682))
* add Investigation 031, Phase 12 workgraph_search design ([472d791](https://github.com/dream-achiever/workgraph/commit/472d7911b7a011fcedeb10ef3b62c4b5fa18cf2a))
* add Investigation 035 — daemon restart catch-up resync gap ([a241144](https://github.com/dream-achiever/workgraph/commit/a2411440ae3c43a4edc750b4ab8dbe1f19f54e2b))
* add Investigation 036 — FAILED-job recovery confirmed automatic, R34 visibility gap ([249dc91](https://github.com/dream-achiever/workgraph/commit/249dc914483f52e67c3d556f6250d58efef583f2))
* add Investigation 037 — CODEOWNERS ownership annotation design (repo-level attach, amend ADR-0024) ([3148255](https://github.com/dream-achiever/workgraph/commit/3148255076ada4d8fa827b620d47466bcecca2e3))
* add Investigation 038 — Phase 13 positioning comparison + benchmark design, correct stale Vision 2.1/README tool-count and Surface-B claims ([58f51a9](https://github.com/dream-achiever/workgraph/commit/58f51a922b7f054d4bd8db832b5d72541c9d86d7))
* add Investigation 039 — repo_key format bridge confirmed non-issue (debugging-friction only) ([69eb874](https://github.com/dream-achiever/workgraph/commit/69eb87470b2bca2013cb7d34c6b1b2bc653957e4))
* add Investigation 040 — lockfile version-mismatch design, recommend indefinite deferral (Maven has no lockfile, npm has no comparable pair) ([229416f](https://github.com/dream-achiever/workgraph/commit/229416f2f277e6be3a6b9be58f51da5dd14ad26a))
* add Investigation 041 — workgraph stats design (new ADR needed, two-phase: logging now, reporting deferred) ([a02ad32](https://github.com/dream-achiever/workgraph/commit/a02ad32763176d0ab6c791d99f28a0beb088f9b6))
* add Investigation 042 — worktree correctness audit, R35/R36 (git worktree move identity loss, suggest surfaces missing repos) ([138b187](https://github.com/dream-achiever/workgraph/commit/138b187ee70216b224c0cb80c05073610a4a69b4))
* add investigation-048 (root workspace real-usage still untested, 23 days post-fix) ([736b1ad](https://github.com/dream-achiever/workgraph/commit/736b1ad46fa6a706b2506998bdbc9fbcff17506f))
* **adr-0015,investigation-025,risks:** record uv tool install adoption and R24 finding ([43aae72](https://github.com/dream-achiever/workgraph/commit/43aae72e058c9fe78c6a2d3757a0d81561552cee))
* **adr-0032:** investigate datasource-hop ranking for workgraph_context ([5e05db7](https://github.com/dream-achiever/workgraph/commit/5e05db7a3ecca3cf4d2c34e679fbf820d30ce0a3))
* **adr-0032:** verify atomicity, resolve generation pinning, fix IPv6 host bug ([9307501](https://github.com/dream-achiever/workgraph/commit/930750149f80196f2e4ccc6cb40de305ae7c7537))
* **adr:** amend ADR-0018 for top-level daemon aliases and restart ([df398a8](https://github.com/dream-achiever/workgraph/commit/df398a8f07140274f97a80fa35857e890be0510a))
* **adr:** draft 0035–0037 scopes; add graphify stop-hook ([20cc429](https://github.com/dream-achiever/workgraph/commit/20cc429114111aaef9e0469970725d5c533b0b4e))
* apply Investigation 038 comparison table, fix stale tool-count/Phase-8B claims in README and Vision 2.1 ([f31db93](https://github.com/dream-achiever/workgraph/commit/f31db93bb92c8f2af3e7ab792c3eaff128c594c1))
* **architecture:** add worktree porting guide with diagrams for DLC ([8b1d917](https://github.com/dream-achiever/workgraph/commit/8b1d917e6d8084165286006cd3ce6beece8ff901))
* **built:** record CHANGELOG lag is pending Release Please 0.4.0 PR ([f19c0ae](https://github.com/dream-achiever/workgraph/commit/f19c0ae4bb5476769b1355088d56c01e1eeaaa79))
* **built:** report release-please branch/last-release-sha investigation — premise invalidated, not resolved ([6a40722](https://github.com/dream-achiever/workgraph/commit/6a407228d58a529168be455708a8884d0eae0093))
* clarify Grep lockout means orchestrate indexes, not replace ripgrep ([bf103bf](https://github.com/dream-achiever/workgraph/commit/bf103bf2263f00cfddd295693f69baf1cadcd940))
* close Phase 0 follow-ups (Spike B+, ADR-0021/0022) ([8650ea0](https://github.com/dream-achiever/workgraph/commit/8650ea00654b15c9f5a8656e94ae8592a5fba25a))
* correct R32's macOS CI cost note for public-repo billing ([2e1c5f0](https://github.com/dream-achiever/workgraph/commit/2e1c5f09a4f1f77a71c67ae7de225ac1cf1c3a74))
* document monorepo/sub-package granularity as an explicit non-goal (WORKTREE.md §11, README) ([cf27ece](https://github.com/dream-achiever/workgraph/commit/cf27ecefc44154480f97e90b88baa28cb813182d))
* drop unimplemented deferred backlog from living docs ([eba6964](https://github.com/dream-achiever/workgraph/commit/eba69641e9ea3d6f5b4b44f9c7c7c8a397225be2))
* freeze vision v1 and reconcile architecture docs (Decision 024) ([324c5a8](https://github.com/dream-achiever/workgraph/commit/324c5a8b2702869790d1949f0592c394dfa66ec1))
* GLOSSARY entries for the two repo_key formats (Investigation 039) ([3888eeb](https://github.com/dream-achiever/workgraph/commit/3888eeb0447e3005e6f71d846a729547de3c3b80))
* **inv010:** record same-origin worktree group pollution findings ([e697a79](https://github.com/dream-achiever/workgraph/commit/e697a798e2854e53337267fa259a6a276c40f973))
* **inv011:** record context-assembly truncation/dedup/staleness findings ([ceee2d9](https://github.com/dream-achiever/workgraph/commit/ceee2d98cfa9205dffb7b76788c9146789af73ad))
* **inv042:** mark I3 submodule layout detection closed ([62a5c13](https://github.com/dream-achiever/workgraph/commit/62a5c13560c5c9d1bcf4e6a1a268e607ff1dc413))
* Investigation 043 — GitHub Actions cross-repo workflow scanning design (recommend build) ([e11a90e](https://github.com/dream-achiever/workgraph/commit/e11a90e2db88ee65dfa805d3dce451d49782d899))
* Investigation 044 — Kubernetes manifest cross-repo coupling design (recommend build), R38 ([61e55c8](https://github.com/dream-achiever/workgraph/commit/61e55c8f0fd14a635730e7f331d10c7c59b31d1a))
* Investigation 045 — contract_match zero-signal diagnosis finds coverage gap (R39), drift design deferred ([7180d09](https://github.com/dream-achiever/workgraph/commit/7180d095e26086e098182588de6885b48cd86a0e))
* Investigation 046 — CodeGraph route-kind query fixes R40's provider side; add CLAUDE.md commit-message rule ([5b0b6c3](https://github.com/dream-achiever/workgraph/commit/5b0b6c32a1ffe9bed71af40ec1e8d6670a9bd888))
* **investigation-016:** audit live Campaign/daemon population gap ([d43bd0a](https://github.com/dream-achiever/workgraph/commit/d43bd0a1f2da181abecbf84d1e6fa5932c749828))
* **investigation-017:** prep Campaign MCP reconcile onto daemon data_dir ([2584660](https://github.com/dream-achiever/workgraph/commit/25846604fb4ebe807d3e832006de9c799887a207))
* live-verify R39 fix (still 0 contract_match, confirmed honest), find and file R40 ([57672ee](https://github.com/dream-achiever/workgraph/commit/57672ee14e74b1b50c2da1e1fb7405d6667533ef))
* macOS product plan and ADR-0046 docs menu fix ([11cb8be](https://github.com/dream-achiever/workgraph/commit/11cb8be9eff6ba8c6fd020897e8bd6eea652564b))
* mark Phase 4 shipped; change_coupling via Decision 025 ([6af2efc](https://github.com/dream-achiever/workgraph/commit/6af2efc16bb404068623dddbb13614f024f26bc8))
* move agent hub ADRs 0043/0044 into the ADR folder; update vision, README, changelog, BUILT ([6cc4457](https://github.com/dream-achiever/workgraph/commit/6cc4457cc2be2838fff5714accb493600bfc2135))
* product plan v2 from field sessions, agent hub guide, and doc status fixes ([93534ac](https://github.com/dream-achiever/workgraph/commit/93534ac1f9c3ee90612fd67d6c7e0fa772712bc5))
* propose ADR-0033 — local-only tool-call logging (Investigation 041) ([52c2c93](https://github.com/dream-achiever/workgraph/commit/52c2c935733719af3b0ddb243726369f91c6e9ec))
* **readme,milestones:** document top-level daemon commands and restart ([df398a8](https://github.com/dream-achiever/workgraph/commit/df398a8f07140274f97a80fa35857e890be0510a))
* **readme:** add "Install workgraph" section documenting uv tool install as primary path ([43aae72](https://github.com/dream-achiever/workgraph/commit/43aae72e058c9fe78c6a2d3757a0d81561552cee))
* **readme:** point MCP registration example at mcp-init, resolve 3-way inconsistency ([09a7d62](https://github.com/dream-achiever/workgraph/commit/09a7d6297f524d89d8275d71a030c81ec4e832c5))
* record workgraph as selected product name (ADR-0020) ([45cb96c](https://github.com/dream-achiever/workgraph/commit/45cb96cfef30e4abe66c90c955ed69a0cc68344a))
* **rules:** document workgraph-only tool policy for this repo (ADR-0028 amendment) ([7ebaa3f](https://github.com/dream-achiever/workgraph/commit/7ebaa3f0b64c4c0500a3cc7d226c195da0f892c5))
* sync EM whiteboard adoption row and flip ADR-0003/0005 to Accepted per-source verification ([2f2d996](https://github.com/dream-achiever/workgraph/commit/2f2d99667d060f6fc164788ec1f2e75df9ae3675))
* sync living docs with latest changes ([fe1c37b](https://github.com/dream-achiever/workgraph/commit/fe1c37b6711bf7d6038176a8dea45650587045a4))
* sync living docs with latest changes ([27bfde3](https://github.com/dream-achiever/workgraph/commit/27bfde3636626a95561bbb2f466fcdf76867be33))
* sync RISKS/CHANGELOG/BUILT.md with ADR-0033/0034, enforce mkdocs nav/link validation ([5a753f4](https://github.com/dream-achiever/workgraph/commit/5a753f42b403830cb7db3696b34367d2166a5ffa))
* verify Phase 12 adoption end-to-end (no code changes) ([4d028e1](https://github.com/dream-achiever/workgraph/commit/4d028e188e60c1b3d2cf7558a434e96ece634933))

## [Unreleased]

### Documentation

- Product plan v2 (`docs/architecture/PRODUCT_PLAN.md`): v1 (A0–A7) summarised
  with its open items; field findings F17–F40; track B (guard that parses
  commands, visible queues, MCP stage/apply and safe installs, connection
  matrix and JetBrains writer, checkout roles finished, skill and memory
  hygiene, trustworthy tests) and track C (hub backup and restore, shared work
  log, MCP gate, read-only proxy, hub review loop, resumable setup, run
  configurations, observability connections, team bundle); order, success
  measures, vision note and open questions.
- New task guide `docs/agent-hub.md`. README lists all 8 MCP tools and links
  the guide and plan; roadmap, docs index, architecture index and BUILT.md
  brought up to date; ADR index gains 0035–0041.

### Fixed

- ADR-0047: `agents doctor` compares pins by resolved path, so a pin to a
  symlink's target is no longer reported as drift; tests close their SQLite
  connections (suite passes with `-W error::ResourceWarning`); personal paths
  and hostnames removed from tracked docs, with a hygiene test.
- ADR-0046: the CodeGraph plugin repairs two index faults instead of failing
  every sync. A `.codegraph/` folder without a database (CodeGraph then fell
  back to a parent project's index and timed out) is re-initialised with
  `init`. A sync that fails on an old-schema or corrupt index database (`no
  such table: unresolved_refs`) gets one full `index` rebuild, with a 6-hour
  cooldown after a failed rebuild. The ADR-0041 reindex uses `init` for the
  same broken folder, because `index` refuses it.

### Added

- ADR-0054: `workgraph agents connections list|add|remove|apply|recipe|reveal|mcp`.
  One registry (`~/.agents/connections.json`, 0600) of data connections that
  hold secret references, never passwords. `apply` writes SQLTools and the VS
  Code Kafka extension into every VS Code-family editor without a password
  (dry run by default, backed up, JSONC skipped, replaced by name); `recipe`
  prints secret-free fields and quirks for MongoDB for VS Code, JetBrains and
  Redis for VS Code; `mcp` suggests an official MongoDB/Redis MCP entry with
  `env_from`. `reveal` is human-only in the guard.
- ADR-0053: prompt triggers as data (`triggers` in `~/.agents/hooks.json`, one
  managed `prompt_submit` hook that ignores paths and agent hand-backs);
  `workgraph preflight [--staged]` (secrets in added lines and tracked build
  outputs, never printing values, exit 1 on findings); team profile
  `.workgraph/agents.toml` servers staged as pending for approval.
- ADR-0052: migration 12 (`checkouts`); `workgraph worktree pin|list|role`
  (detached worktrees pinned to a tag or branch with cited evidence, drift
  shown); MCP tool `workgraph_checkouts`.
- ADR-0051: `workgraph repos health [--fast] [--json]` (index state,
  freshness, failure groups, extractor coverage gaps with the exact install
  command); `workgraph graphify-ignore suggest REPO [--write]`;
  `repos_without_index` in `workgraph doctor`; skill version-file drift,
  stray `.bak` files and dead instruction paths in `agents doctor`.
- ADR-0050: MCP server lifecycle — `workgraph agents mcp list|test|add|remove|run`
  (stdio probe with process-group cleanup, `requires` reachability, flaky
  marking, `health.json`), risk blocks (`environments`, `access`,
  `enforced_by`, `clients: guarded-only`) used by the guard, launch-time
  secrets via `env_from` (Keychain or user-declared provider commands), and a
  secret scan of editor and JetBrains settings in `agents doctor`.
- ADR-0049: human action queue `workgraph agents todo add|list|done|drop`;
  agents can add steps, only a human closes them.
- ADR-0048: AI clients, quirks and doctor rules as data
  (`agents/clients.toml`, user overrides in `~/.agents/clients.toml`,
  silences in `~/.agents/doctor.json`).
- ADR-0047: `workgraph agents init|uninstall|restore` (consent via
  `~/.agents/hub.json`, undo of only what the hub wrote, restore from backups);
  `workgraph jobs list|retry|clear` with grouped failure causes in `doctor`;
  daemon uninstall backs up the database first (`--no-backup` to skip);
  doctor explains a project-local MCP config instead of reporting split-brain;
  non-macOS platforms get a clear message at start-up.
- ADR-0045: production guard (`python -m workgraph.agents.guard`, a built-in
  pre-tool hook synced to Claude Code, Gemini CLI and Cursor: deny/ask rules for
  prod-touching commands and mutating MCP tools, protection of its own config
  and of human-only hub commands, fail-open, secret-free audit log, denials
  recorded as lessons); `workgraph agents doctor [--json]`; `workgraph agents
  mcp-update [--check]` (official local MCP npm packages, same major only,
  `--ignore-scripts`, rollback on failure); `workgraph update` now re-applies the
  hub; `~/.agents/.hub-version` stamp; stale managed hooks are replaced after a
  reinstall; the capability-map block now carries production-safety text;
  `tests/conftest.py` keeps `HubPaths.default()` off the real home.
- ADR-0043: `workgraph agents sync` also pushes `~/.agents/hooks.json` (one
  client-neutral hook registry, additive only) to Claude Code, Gemini CLI and
  Cursor, and writes `~/.agents/CAPABILITIES.md` / `capabilities.json` — every
  skill, MCP server and hook, which MCP servers each skill calls, and named
  orchestration chains from `~/.agents/chains.json` (steps checked against
  real skills; unknown ones flagged). A managed block in `~/.agents/AGENTS.md`
  points every agent at the map. Autosync watches `hooks.json` and `chains.json`.
- ADR-0044: `workgraph agents lessons add|list|promote|reject` — agents record
  mistakes and fixes in `~/.agents/lessons/ledger.json` (repeats merge and
  count); a human promotes a lesson into a skill's `SKILL.md` or the global
  AGENTS.md; sync re-applies promoted lessons after skill upgrades. Capture
  refuses URLs, shell-like and secret-like text.
- ADR-0042: `workgraph agents sync|status|unhide|autosync` — one MCP
  registry (`~/.mcp/servers.json`), skills folder (`~/.agents/skills`) and
  global AGENTS.md shared by Claude Code, Cursor, VS Code, Junie/IntelliJ,
  Kiro, Copilot CLI, Gemini and Codex; servers added in any client spread to
  the others (servers and skills found in repo files wait for
  `workgraph agents approve`); IntelliJ IDEA's MCP server (`idea`) is shared automatically when
  IntelliJ is installed; opt-in centralisation of repo agent files;
  `com.workgraph.agents-sync` LaunchAgent. `render_plist` gains optional
  `watch_paths`/`environment`.
- `workgraph agents sync` re-hides an unhidden repo automatically once an
  agent-file edit made after `unhide` is committed and pushed; new
  `workgraph agents hide <repo>|--all` does it at once. `hide`/`unhide`
  accept a repo name under the configured roots, not only a path.
- `scripts/install-git-hooks.sh` now reinstalls workgraph on every `git pull`,
  including a pull that brings no commits (`reference-transaction` hook).

- ADR-0034: R40 consumer-side (Feign) wildcard-import fallback —
  `CodeGraphRouteClient.discover_call_sites` gains a narrow, fallback-only
  candidate-file path for `.java` files the import-node query misses due to
  a wildcard import. New `_wildcard_candidate_files` identifies the
  confirmed-miss set via CodeGraph's own
  `codegraph files -p <root> --pattern "*.java" -j` listing
  (import-style-independent, never a filesystem walk) minus
  `_candidate_files`'s own result; new `_read_file_direct` reads only that
  confirmed-miss set's content directly from disk, feeding the existing
  `_allows_spring_mapping`-gated Feign regex family unchanged.
  `discover_provider_routes` and every other CodeGraph-mediated path are
  untouched. Regression: `tests/test_graph_contracts.py`'s "R40
  consumer-side (Feign) wildcard-import fallback (ADR-0034)" section (7
  tests).
- ADR-0033 Phase A: local-only `tool_call_log` — migration 10 adds an
  append-only `tool_call_log` table (`id`/`tool`/`called_at`/`group_name`/
  `duration_ms`/`ok`/`response_bytes`/`cross_repo_hit`); all 5
  `@mcp.tool()` handlers instrumented via a shared `_log_call` closure
  (`mcp/server.py`) that never breaks the caller's response on a
  log-write failure. New `StatsConfig` (`[stats] enabled`/
  `retention_days`, default on/90 days); new `stats.py::ToolCallLogStore`
  (`record`/`purge`/`prune_older_than`) with opportunistic time-based
  pruning; CLI `workgraph stats --purge`. No query/response content
  logged by default, no network transmission ever, no reporting command
  yet (Phase B deliberately deferred). Regression: `tests/test_stats.py`,
  `tests/test_mcp_stats_logging.py`.
- Phase 8 generation pinning for `workgraph_blast_radius` (ADR-0032): a new
  `Database.read_transaction()` (explicit `BEGIN`/`COMMIT`, WAL snapshot
  isolation) pins every DB read in one MCP call to a single
  `cross_repo_edges` generation, so a `correlate_group` publish landing
  mid-call can no longer pair a stale generation's impact hops with a fresh
  generation's timestamp in the response. `edges_snapshot_line` gained an
  optional `generation` parameter (backward compatible — existing
  `workgraph_context` caller unaffected). Verified with an actual race
  (`threading.Event`-paused writer thread), not sequential assertions.
  Implemented for `workgraph_blast_radius` only; `workgraph_context` /
  `workgraph_coupled_repos` / `workgraph_affected_tests` are explicit
  follow-up. Regression: `tests/test_generation_pinning.py`,
  `tests/test_generation_publish.py::test_transaction_prevents_torn_read_across_connections`.
- Phase 8 schema (ADR-0032), migrations only — no CLI/MCP surface yet:
  `generation` column on `repo_groups` / `cross_repo_edges` with atomic
  publish (`CrossRepoEdgeStore.replace_group_edges` now bumps the group's
  generation, deletes, and inserts inside one `Database.transaction()`, so a
  concurrent reader can no longer observe a torn write); new `environments` /
  `environment_members` tables (cross-repo branch pairing); new `datasources`
  / `datasource_references` tables (`identity_key` is host/database-qualified
  per Investigation 013, not name-only). Regression:
  `tests/test_phase8_schema.py`, `tests/test_generation_publish.py`.
- Phase 9 (ADR-0027): MCP `workgraph_affected_tests(repo, symbol)` — in-repo
  test recommendations from CodeGraph `impact` (`source=cli`); does not run
  tests. Classification prefers CodeGraph kind, else path/name heuristic.
- Phase 7 (ADR-0025): `workgraph_context` freshness now includes an explicit
  `cross_repo_edges computed at … (member HEADs: …)` snapshot line; in-place
  branch-checkout E2E (`tests/test_branch_switch_e2e.py`). Phase 7 **shipped**.
- ADR-0028: multi-repo workspaces register **sole** `workgraph mcp`; the
  workgraph git checkout stays **provider-first** (CodeGraph MCP + Graphify)
  until self-host dogfood is credible. Decision 027 / ADR-0026 withdrawn
  (unimplemented deferred designs removed from the docs set).

### Fixed

- ADR-0031 / Investigation 012: worktree freshness ancestry honesty — a
  Graphify `built_at_commit` stamp that is a real commit object in a
  **shared** worktree object store (same-origin sibling checkouts) but is
  **not an ancestor** of this worktree's HEAD is now reported as a foreign
  stamp (`index_sha` cleared) instead of misleadingly labeled "graphify index
  behind HEAD." True fork-point lag (stamp *is* an ancestor, just old) still
  reports "behind HEAD." Regression: `tests/test_same_origin_worktrees.py`.
- ADR-0030 / Investigation 011: context-assembly honesty — `format_merged`
  emits per-repo budget omission; global dedup annotates
  `also_matched_in`; fairness-floor fill (no alphabetical repo monopoly);
  `workgraph_context` freshness covers all group members (prune is
  relevance-only); blast/affected-tests prepend unmissable
  `STALE WARNING (ADR-0030)` when seed indexes lag HEAD. Regression:
  `tests/test_context_assembly_honesty.py`.
- ADR-0029 / Investigation 010: `read_origin_url` follows worktree `commondir`;
  `suggest_groups` keeps at most one checkout per origin in generic heuristics
  and emits `same_origin_worktrees`; `correlate_group` skips
  `shared_dependency` / `config_reference` / `change_coupling` /
  `contract_match` between same-origin members by default (opt-in
  `allow_same_origin_edges=True`); CLI + MCP freshness surface the
  suppression note. Regression: `tests/test_same_origin_worktrees.py`.
- `affected_tests` narrows CodeGraph `startLine` before `int()` (strict mypy).
- Freshness stamps reject Graphify `built_at_commit` values that are not
  commits in the probed repo (Investigation 009 `6544e11` anomaly — binder /
  user_survey carried a workgraph SHA). Regression:
  `test_probe_freshness_rejects_foreign_built_at_commit`,
  `test_probe_freshness_distinct_stamps_per_repo`.
- ARCHITECTURE §6.8 synced to ADR-0024 (query verbs on PluginHost; gap closed).
- Git ``*.lock`` paths under ``refs/`` / ``HEAD.lock`` no longer enqueue
  ``repo.sync`` (commit/rebase/fetch storms from lock files).
- Job retry after failure now uses exponential backoff (5s → 10s → … cap 5m)
  instead of immediate re-claim, avoiding hammer loops on flaky plugins.
- Watchdog git-change callbacks and discovery event publish/signal are
  exception-isolated so a buggy subscriber cannot kill the Observer thread.
- ``RepoSyncHandler`` isolates per-plugin exceptions so one crash cannot skip
  later plugins in the same job.
- Periodic discovery rescan no longer tears down/recreates identical FS
  watches (reduces blind spots and FSEvents churn at scale).
- `workgraph daemon stop` used `launchctl kill SIGTERM` while the LaunchAgent
  keeps `KeepAlive=true`, so launchd immediately restarted the job (PID
  changed; status stayed running). Stop now **bootouts** the service (plist
  remains); start **bootstraps** when unloaded or **kickstarts** (no `-k`)
  when already loaded. Install writes the plist only (optional `--load`).
  Status reports `installed` / `loaded` alongside process state. ADR-0018 /
  Decision 022 updated.
- `workgraph daemon status` / `stop` used `load_watch_config`, which prefers cwd
  `.workgraph.toml` over the LaunchAgent config. That made status report
  `not_running` / `no instance lock` while `launchctl` showed a live agent on
  the real data dir. Daemon CLI commands now load
  `<platform-data-dir>/config.toml` (same file install bakes into the plist)
  unless `--config` is given.
- Empty `discovery.roots` (default / daemon config) incorrectly installed
  `ManualGitStateWatch`, so discovery and periodic rescan worked while
  filesystem git events never fired and `repo.sync` never ran after the
  initial discover. Product path now always uses `WatchdogGitStateWatch`
  unless tests inject a manual watch.
- LaunchAgent `bootstrap` failure (often exit 5 when already loaded): retry
  after bootout with a clearer error; prefer `python -m workgraph` over a
  project `.venv` console-script shim in `ProgramArguments`.

### Changed

- Watch/sync pipeline emits structured stage tokens at INFO:
  `WATCH_REGISTERED`, `GIT_EVENT`, `REPO_CHANGED`, `SYNC_QUEUED`,
  `SYNC_STARTED`, `PLUGIN_*_STARTED` / `FINISHED`, `SYNC_FINISHED`.
- M3 correction: primary `.git` triggers are `HEAD` and `refs/**` only;
  `index` is observe-only (does not enqueue or reset debounce). ADR-0017
  rationale and lifecycle/Windows-fingerprint gaps clarified.

## [0.8.0] - 2026-07-15

### Added

- Milestone 4a daemon lifecycle (macOS): per-data-dir instance lock before
  SQLite, LaunchAgent install/uninstall (`com.workgraph.watch`, KeepAlive),
  Unix-socket NDJSON `ping`, `workgraph daemon status|start|stop` with
  three-way status (`not_running` / `running` / `stale`). Decision 022,
  ADR-0018.

## [0.7.0] - 2026-07-15

### Added

- Milestone 3.4 `workgraph watch` MVP: foreground loop composing discovery,
  git watch, scheduler rescan ticks, and worker pool; `--once` smoke mode;
  Decision 021. Concurrent watches on one data dir remain unsafe (no lock).

## [0.6.0] - 2026-07-15

### Added

- Milestone 3.3 job handler wiring: `RepoSyncHandler` runs every enabled
  plugin for `repo.sync` jobs (sequential), aggregates partial failures into
  JSON `last_error`, fingerprint-keyed `plugin_sync_state` (migration 4).
  Decision 020.

## [0.5.0] - 2026-07-15

### Added

- Milestone 3.2 Graphify plugin: `extract` / SHA-gated `update` / skip,
  `plugin_sync_state` storage, `[tools.graphify]` config, Event Bus outcomes
  including `plugin.invoke.skipped`. Decision 019.

## [0.1.0] - 2026-07-15

### Added

- Milestone 3.1 CodeGraph plugin: detect `.codegraph/`, run `init`/`sync` with
  timeout and captured I/O, resolve binary via PATH/`[tools.codegraph]`, report
  results on the Event Bus. Decision 017 (MVP before daemon) and 018.
- `PluginManager.set_host` for per-plugin hosts; `PluginResult` result shape.

### Changed

- Roadmap: Graphify plugin, job wiring, and `workgraph watch` ahead of deferred
  M4a/M4b (daemon lifecycle / git hooks).

## [0.0.0] - 2026-07-14

### Added

- Milestone 3 repository discovery: root scanning, SQLite repo registry, `.git`
  filesystem watching as the primary change signal, move/delete detection, and
  per-repo debounce-with-cancellation plus mutual exclusion via
  `RepoWorkScheduler`.
- ADR-0017 documenting why FS observation superseded hooks as the primary path.
- Optional `watchdog` dependency for OS-native watches.

## [0.2.0] - 2026-07-14

### Added

- Core framework (M2a): DI container, configuration manager, logging, in-process
  event bus, plugin manager, platform abstraction, SQLite + job store, scheduler,
  and worker pool — without repository discovery or git hooks.
- Decision docs 015–016 and ADR-0016.

## [0.1.0] - 2026-07-14

### Added

- Production repository scaffold (Milestone 1): packaging, uv toolchain, quality
  gates, docs, CI/CD, and a version-only CLI.
