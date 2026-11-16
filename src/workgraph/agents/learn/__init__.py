# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents learn``: turn daily tooling commits into product input.

A developer often fixes their daily problems in a side repo or branch: a script,
a LaunchAgent, a hook, a skill. ``learn`` watches such a source (any repo, any
branch, optionally minus a base branch the team owns), records every new commit
in a ledger, sorts it by file kind and theme, and suggests which workgraph
feature it improves or which new feature it asks for. A person or an agent then
decides each commit (adopted, planned, site-specific, duplicate, skipped).
``learn check`` proves that no commit was missed, none was left undecided, none
vanished in a rebase, and every plan item a decision names exists in the plan.

Everything is local and deterministic: git on local refs, no network, no model
(plan v3 Principle 12). See ADR-0063.
"""
