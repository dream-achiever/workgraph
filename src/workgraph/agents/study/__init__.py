# SPDX-License-Identifier: Apache-2.0
"""Daily interview study cards on the lock screen, written by local models (ADR-0077).

Every day a local model writes one concept for the developer's target roles:
an overview, key points, a diagram and interview questions with full answers.
The pack becomes a full HTML page plus screen-sized PNG cards. Outside the
developer's quiet hours the cards rotate as the desktop picture, which macOS
also shows on the lock screen; inside quiet hours the developer's own picture
is put back. Nothing leaves the machine: only loopback model runtimes are
called and diagrams are drawn as inline SVG, with no third-party script.

Files: ``~/.agents/study/config.json`` (settings), ``state.json`` (history,
rotation, wallpaper backup) and ``packs/<day>-<slug>/`` (pack.json, index.html,
cards/*.png).
"""
