# SPDX-License-Identifier: Apache-2.0
"""Free local models: install, update, route and delegate simple work (ADR-0061).

``runtime`` talks to Ollama on 127.0.0.1, ``policy`` holds licence, size and
power rules, ``router`` picks a model per task kind, ``manage`` installs and
updates, ``delegate`` runs one task and checks the result, ``cli`` wires
``workgraph agents models`` and ``workgraph agents delegate``.
"""
