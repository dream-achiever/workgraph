# ADR-0055: Local version bump and self-install on commit

- **Status:** Accepted
- **Date:** 2026-11-09
- **Supersedes:** [Decision 010](legacy-010-release-please.md) (Release Please)
- **Related:** ADR-0038 (daemon self-update), ADR-0040 (self-update source from
  `origin`), `scripts/install-git-hooks.sh`

## Context

- The developer wants the newest workgraph on their Mac automatically after
  every feature or fix, and the version to move with each one.
- `workgraph update` (ADR-0038) restarts the watch daemon only when the
  installed **version** changes. The version stayed `0.8.0` for months while
  the code changed daily, so a scheduled update installed new code and never
  restarted the daemon.
- Release Please was configured but no release PR was ever merged; it would
  also bump the version a second time in CI on top of any local bump.
- The git hooks reinstalled workgraph on `pull`, `merge`, `rebase` and `push`,
  but not on a plain `commit`, the developer's most common operation.
- The built-in default install source pointed at `github.com/workgraph/workgraph`,
  not the project's real repository `github.com/dream-achiever/workgraph`.

## Decision

1. **Version bump in a `post-commit` hook** (`scripts/git-hooks/bump-version.py`).
   On a release branch (default `main`; `git config workgraph.bumpBranches`),
   for a commit that changes package code (`src/` or `pyproject.toml`):
   - `feat` → minor; `fix`, `perf`, `refactor`, `improve` → patch;
     `!` or `BREAKING CHANGE` → major (minor while the version is 0.x);
     other types → no bump.
   - Updates `pyproject.toml`, the `workgraph` entry in `uv.lock`, the fallback
     in `src/workgraph/__init__.py` and `CHANGELOG.md` (the `[Unreleased]`
     notes move under the new version; the commit subject is used when there
     were none), amends the commit (`--no-verify`, `WORKGRAPH_BUMPING=1` so
     the nested hook does nothing), and tags `vX.Y.Z` (annotated).
   - Never during a rebase, merge, cherry-pick or revert; never when the commit
     already changes the version; `WORKGRAPH_NO_BUMP=1` skips one commit. A
     failure prints a line and never blocks the commit.
2. **Reinstall on commit.** The same `post-commit` block then runs the existing
   background self-install (`uv tool install --force --reinstall-package
   workgraph <checkout>` and a daemon restart) when the commit is on a release
   branch. The block is placed at the **top** of the hook: graphify's
   `post-commit` block exits early in several cases, so an appended block would
   often never run.
3. **Tags travel with pushes.** The installer sets `push.followTags true`.
4. **Release Please is removed** (workflow, config, manifest).
5. **Default install source** is `git+https://github.com/dream-achiever/workgraph`.
   A checkout's own `origin` still wins (ADR-0040), so a private SSH remote
   keeps working.

## Consequences

- Every shipped feature or fix changes the version, so `workgraph update`
  (daily) and the hooks (commit, pull, merge, rebase, push) both restart the
  daemon onto the new build.
- History is rewritten once per bumping commit (an amend right after the
  commit, before any push). A commit already pushed is never amended: the hook
  runs only at commit time.
- `docs`, `test` and `chore` commits do not bump; their code still installs.
- A developer who prefers manual versions sets `WORKGRAPH_NO_BUMP=1` or removes
  the hook with `scripts/install-git-hooks.sh --uninstall`.

## Verification

- `tests/test_bump_version.py`: bump rules, changelog move, `uv.lock` scope,
  end-to-end commits through the installed hook (feat bumps, amends once,
  tags, installs once; docs-only and other-branch commits do not bump; a commit
  that sets the version is left alone).
- `tests/test_self_install_git_hooks.py`: commit on `main` installs once,
  configurable release branches, the block runs before another tool's
  early-exiting block.

## Amendment 2026-11-24: a missed release can no longer stay missed

A commit with the subject `Suggested commit message: feat(...)` (text copied from an agent's reply) did not match
the Conventional Commits pattern, so no version was bumped, no tag was made, and a hand bump later had no tag.
The hook now closes each gap:

1. **Tolerant parsing.** `bump_kind` strips a `Suggested commit message:` / `Commit message:` wrapper and quotes.
2. **Owed bumps.** On every commit the hook looks at the package-code commits since the last `vX.Y.Z` tag
   (only when that tag is the current version) and bumps once for the strongest of them, even if the commit being
   made is `docs` or `test`. The changelog notes list each owed subject.
3. **Missing tags.** A tag for the current version that does not exist is made on the commit that set it
   (`git log -S`), so a hand bump is released as well.
4. **`commit-msg` guard.** `bump-version.py --check-message FILE` refuses a commit that changes `src/` or
   `pyproject.toml` on a release branch unless its subject is `type(scope): summary` (merge, revert, fixup and
   squash subjects are exempt). `WORKGRAPH_NO_BUMP=1` skips it for one commit.

Tests: the parametrised `bump_kind` cases, `test_wrapped_subject_still_releases`,
`test_owed_feature_released_by_a_later_docs_commit`, `test_untagged_hand_bump_is_tagged_by_a_later_commit` and the
two `commit_msg` tests in `tests/test_bump_version.py`.

## Amendment 2026-12-19: a red quality gate holds the push and the release

`main` reached ruff and black errors that no step caught: `scripts/check.sh` is the only gate (ADR-0090: no hosted
CI) and nothing ran it before a push or a release. One script, `scripts/git-hooks/quality-gate.sh`, now runs the
fast part of `check.sh` (`ruff check`, `black --check`, `mypy`, about 25 s; each step runs and every failing step is
named). It checks the working tree. The full suite stays in `check.sh`: pytest takes many minutes, too slow for
every push.

1. **pre-push.** The installed `pre-push` block (now at the top of the hook) runs the gate before the reinstall and
   refuses the push when it fails. A checkout without the gate script pushes as before.
2. **Release.** `bump-version.py` runs the gate after it decides a bump is owed and before it writes anything.
   When the gate fails it bumps nothing, tags nothing, exits 3 so the `post-commit` block skips the reinstall, and
   appends a `problem` row (`job` `release`, path `release/quality-gate`, kind `gate-red`) to the feature log, so
   `workgraph agents health run` files an issue. The bump stays owed: the next commit with a green gate releases it.
3. **Escape hatch.** `WORKGRAPH_SKIP_GATE=1` skips the gate for one push or commit and prints a warning.
4. Existing checkouts get the new blocks by running `scripts/install-git-hooks.sh` again. Until then the old
   `post-commit` block ignores exit 3 and reinstalls, but no version is bumped.

Tests: the `pre-push quality gate` cases in `tests/test_self_install_git_hooks.py` and the `quality gate holds a
release` cases in `tests/test_bump_version.py`.

## Amendment 2026-12-23: the commit-msg guard repairs a subject instead of refusing it

A commit typed in an editor's commit box (VS Code Source Control) failed whenever the type was left out: the
subject `keep promotional and paid content out of every study index, ...` was refused, nothing was committed and so
nothing could be pushed (VS Code `Git.log`, 2026-12-23 20:19). Refusing protected the release but blocked the work.

1. `--check-message FILE` now repairs the subject in the message file, then accepts the commit: a wrapper
   (`Suggested commit message:`, backticks, quotes) is removed, and a subject with no type gets `fix(<scope>): `
   (`repaired`, `scope_of`: the package folder most staged files are in, e.g. `study`; none outside `src/`).
   `fix` is a patch release, the safe default; write `feat(scope):` yourself for a feature. The body is kept and
   a one-line notice names the subject it committed.
2. Only an empty subject is still refused. `git config workgraph.commitSubject strict` restores the refusal.
3. Nothing to reinstall: the installed `commit-msg` block already calls the script from the checkout.

Tests: `test_commit_msg_repairs_a_bad_subject_and_releases`, `test_commit_msg_keeps_the_body_and_refuses_an_empty_
subject`, `test_scope_is_the_package_folder_most_files_are_in`, `test_commit_msg_strict_refuses_bad_subject_on_code_
change` in `tests/test_bump_version.py`.

## Amendment 2026-12-23: the reinstall no longer replaces the running install

`uv tool install --force` deleted the tool folder that running jobs, MCP sessions and the daemon were importing
from (health issue `9439e5`). The self-install now builds each version in its own folder and switches to it with
atomic renames; see [ADR-0108](0108-self-install-version-folders.md). The hooks, the stamp, the lock and the
version bump are unchanged.
