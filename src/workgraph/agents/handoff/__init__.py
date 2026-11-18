# SPDX-License-Identifier: Apache-2.0
"""Chat handoff (``workgraph agents handoff``, plan v3 E1, ADR-0064).

Measures a chat from the client's transcript, writes a fact-based capsule
when quality is likely to drop, and injects it once into the next chat. Task
state stays in the work log (``agents work``); the capsule carries context.

Kept light on purpose: the hook entry point (``handoff.hook``) runs on every
prompt and must start fast, so this package imports only the standard library
at module level.
"""
