# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads``: daily remote job leads that fit the
developer's own hours, engagement type and skills, AI roles first (ADR-0083).

Modules: ``config`` (the developer's window, zone, filters), ``fetch``
(public HTTP only), ``sources`` (one adapter per public board API or feed,
listed in ``sources.toml``), ``normalize`` (one lead shape, dedupe),
``nightfit`` (hours and location rules), ``rank`` (AI-first score with
reasons), ``classify`` (a local model for the cases the rules cannot read),
``runner`` (the daily run) and ``digest`` (Markdown, HTML, notification).
"""
