# SPDX-License-Identifier: Apache-2.0
"""Daily health: did each daily feature really produce its result? (ADR-0096)

Phase 1 (:mod:`.checks`) looks at what each feature left behind per day (the
study pack and its gate, the job-leads list, pages the site index read, the
career jobs' runs, the scheduler's waits and misses), not only exit codes.
Phase 2 (:mod:`.causes`) gives each failure a named cause from the job logs
through the scheduler's remedies table. Tier B fixes (:mod:`.fixes`) are
bounded, logged with an undo command and checked again after they run.
:mod:`.report` writes ``~/.agents/pending/health.md``. No model is used.
"""
