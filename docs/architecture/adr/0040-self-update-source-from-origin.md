# ADR-0040: Resolve the self-update source from the installing checkout's own `origin`

- **Status:** Accepted — resolve at provisioning time, persist in
  `config.toml`, fall back to the hardcoded public default
- **Date:** 2026-09-05
- **Related:** ADR-0038 (`check_and_apply_self_update`, the hardcoded
  `_SELF_UPDATE_INSTALL_CMD` this decision overrides),
  `docs/architecture/EXTERNAL_DEPENDENCIES.md`

## Context

ADR-0038's `check_and_apply_self_update()` re-runs a hardcoded command,
`uv tool install --force git+https://github.com/workgraph/workgraph`, on a
24h schedule. That URL is the README's documented public install command —
correct for someone who followed the README verbatim, but confirmed broken
live on this session's own machine:

```
error: Git operation failed
  Caused by: failed to fetch into: ...
  Caused by: process didn't exit successfully: `/usr/bin/git fetch ...`
    remote: Repository not found.
    fatal: repository 'https://github.com/workgraph/workgraph/' not found
```

This machine's workgraph was installed from a local checkout
(`uv tool install --force .`, run from inside a clone) whose actual `origin`
is `git@github-personal:dream-achiever/workgraph.git` — a private repo
behind an SSH host alias, not the public HTTPS URL the hardcoded default
assumes. The 24h `com.workgraph.update` LaunchAgent (ADR-0038) had therefore
been silently failing this exact check every single run since it was
provisioned — confirmed by running `workgraph update` on demand and seeing
the failure directly, not inferred.

## Options considered

| ID | Option | Shape |
|----|--------|-------|
| **(a)** | Derive the source from the installing checkout's own `origin` at provisioning time, persist it | `git remote get-url origin` read once when `workgraph setup`/`daemon install` runs; written into `config.toml`; read back by `workgraph update` later |
| **(b)** | Make it configurable only (env var or manual config edit) | No automatic resolution; a human sets `WORKGRAPH_SELF_UPDATE_SOURCE` or hand-edits `config.toml` |
| **(c)** | Hardcode this specific developer's real remote as the new default | Change `_SELF_UPDATE_INSTALL_CMD`'s URL string to this machine's actual repo |

## Tradeoffs

(c) is wrong on its face — it bakes one developer's private SSH remote into
shared source, breaking for anyone else's fork or the eventual real public
repo. (b) solves the problem but reintroduces exactly the "a human has to
remember to do something" failure mode ADR-0038 exists to eliminate — a
fresh machine still needs someone to notice self-update is silently failing
before they'd think to set an override. (a) needs no new manual step:
`workgraph setup`/`daemon install` already run once, from inside whatever
checkout a developer built/installed workgraph from (confirmed the actual
pattern this session used), so resolving `origin` right there costs nothing
new to ask of the developer and fixes the problem for exactly the situation
that broke it — a private fork/checkout whose remote isn't the public URL.

## Decision

**(a)**, decided 2026-09-05. `resolve_self_update_source(cwd)`
(`src/workgraph/daemon.py`) runs `git -C <cwd> remote get-url origin`
best-effort (never raises — not a git checkout, no `origin`, missing `git`,
or a timeout all resolve to `None`, meaning "fall back to the public
default", not "no self-update"), converts the result to a `uv tool
install`-compatible `git+<url>` source, and — when non-`None` — that value
is written into a freshly-created `config.toml` as a top-level
`self_update_source` key by `default_daemon_config_text()`, exactly
alongside the existing `[tools.codegraph]`/`[tools.graphify]` binary pins
it already writes when `shutil.which` finds something on `PATH`. `workgraph
update` reads it back via the daemon config and, when present, builds
`["uv", "tool", "install", "--force", source]` as the `install_cmd` passed
to `check_and_apply_self_update` — otherwise passes `None`, preserving
ADR-0038's original hardcoded-default behavior exactly.

**URL conversion, confirmed empirically, not assumed:** `uv tool install`
rejects the scp-like git shorthand (`user@host:path`) even with a `git+`
prefix — it's parsed as a plain local file path, not a git URL, and errors
immediately. `_git_url_to_uv_install_source()` rewrites that shape to
`ssh://user@host/path` first. Verified against a real fetch through a
custom (non-`github.com`) SSH host alias resolved via `~/.ssh/config` on
this machine — the install actually pulled the correct commit over the
network, not from local disk.

**Only resolved at config-creation time**, matching `ensure_daemon_config`'s
existing "never overwrite an existing file" contract — an already-existing
`config.toml` on a machine that predates this ADR does not get
retroactively rewritten by any code path; a developer on such a machine can
add the `self_update_source` key by hand, or delete/regenerate the config
via a fresh `daemon install`/`setup`.

## Consequences

Shipped 2026-09-05:

- **`resolve_self_update_source(cwd=None)`** (`src/workgraph/daemon.py`):
  best-effort `git remote get-url origin` + URL conversion; `None` on any
  failure.
- **`_git_url_to_uv_install_source(url)`**: scp-syntax → `ssh://` rewrite;
  everything else gets a plain `git+` prefix.
- **`default_daemon_config_text(self_update_source=None)`**: new
  keyword-only parameter, persisted as a top-level `self_update_source =
  "..."` key when given; omitted entirely (not even as an empty/commented
  key) when `None`, so an existing config's shape is unaffected either way.
  `ensure_daemon_config`/`provision_daemon_config` thread the parameter
  through unchanged otherwise.
- **`AppConfig.self_update_source: str | None = None`**
  (`src/workgraph/config/__init__.py`), parsed from the top-level
  `self_update_source` TOML key; a non-string or empty-string value is a
  `ConfigError`, matching every other string field's validation shape in
  this module.
- **`_cmd_daemon_install` / `_cmd_setup`** (`src/workgraph/__main__.py`):
  both now call `provision_daemon_config(..., self_update_source=
  resolve_self_update_source())`, resolving from the CLI process's own
  `Path.cwd()` at the moment the command runs.
- **`_cmd_update`**: gained a `--config` flag (previously had none), loads
  the daemon config via the existing `load_daemon_cli_config`, and builds
  `install_cmd` from `config.self_update_source` when present, `None`
  (→ ADR-0038's hardcoded default) otherwise.
- Tests: `tests/test_daemon.py` covers the URL conversion (HTTPS, SSH,
  scp-syntax including a custom host alias) and `resolve_self_update_source`
  (real git subprocess against a real repo; no git repo; `git` missing)
  entirely against real `subprocess`/temp directories where feasible, mocked
  where not; `default_daemon_config_text`'s persisted-vs-omitted shape;
  `_cmd_update` CLI tests confirming the persisted-source-used and
  no-source-falls-back-to-None cases. `tests/test_config.py` covers
  `self_update_source` parsing (default `None`, valid string, empty-string
  and non-string `ConfigError`s).
- Applied live on this machine: `config.toml`'s existing installation
  predates this fix (per its own "never overwrite" contract) — added the
  `self_update_source` key to it by hand rather than waiting for a future
  `daemon install`/`setup` re-run, confirmed `workgraph update` then
  actually fetches from the real private remote instead of erroring.
- **Not addressed by this ADR**: no retroactive migration for an existing
  `config.toml` predating this fix (explicitly out of scope, matches
  `ensure_daemon_config`'s existing contract, noted above); no validation
  that a persisted `self_update_source` still resolves (a developer who
  deletes/renames their fork after provisioning gets the same class of
  failure this ADR fixes, just for a different reason — `workgraph doctor`
  does not currently check this, a candidate for a future ADR if it proves
  to matter in practice).
