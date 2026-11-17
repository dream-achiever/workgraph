# SPDX-License-Identifier: Apache-2.0
"""User jobs with preconditions, event triggers and remedies (ADR-0065).

``workgraph agents schedule`` runs the user's own commands from one
dispatcher LaunchAgent. A job is data in ``~/.agents/schedule.json``: its
steps, when it is due (clock times, an interval, events), what it requires
(network, a host, a route, a command, power) and how to establish a missing
precondition (``ensure``). A run whose precondition stays false is
*deferred*, never failed and never run with less evidence (Principle 17).
A failed step is matched against a remedies table held as data
(``~/.agents/remedies.json`` plus built-in rows).

Modules: :mod:`.model` (jobs and due logic), :mod:`.conditions`,
:mod:`.remedies`, :mod:`.runner` (one run, the dispatcher tick),
:mod:`.launchd` (the one LaunchAgent) and :mod:`.cli`.
"""
