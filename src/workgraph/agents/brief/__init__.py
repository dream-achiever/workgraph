# SPDX-License-Identifier: Apache-2.0
"""Pending-work brief: every type of open work in chosen repos, at set times (ADR-0062).

``workgraph agents brief`` lists what is still to do in the repos named in
``~/.agents/brief.json`` (optionally one branch per repo): open, blocked and
stale work items with their next steps and gaps, uncommitted changes, commits
not pushed or not pulled, TODO/FIXME markers the branch added, stashes, plus
the hub queues (steps waiting for the developer, lessons, staged proposals).

A LaunchAgent runs ``brief run --scheduled`` every 30 minutes, after wake and
at login. It writes a brief only when a time slot (default: every morning and
Friday night) is due and the user is at the machine, so "when I open my
laptop" is when it shows up. The optional summary on top comes from a model on
this machine only (Ollama on 127.0.0.1, never a ``*-cloud`` tag); without one,
the facts are still written.

Modules: ``config`` (repos, slots), ``slots`` (what is due), ``facts`` (the
deterministic lists), ``summary`` (local model), ``macos`` (presence,
notification), ``schedule`` (LaunchAgent), ``runner`` (one run), ``cli``.
"""
