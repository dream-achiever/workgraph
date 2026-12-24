# SPDX-License-Identifier: Apache-2.0
"""The website index (ADR-0077 §39): every bookmarked site read into its own SQLite
graph, goal-scored, signed in, audited and healed.

Part of the study feature's sub-package map (ADR-0110); the old flat module paths
``workgraph.agents.study.<name>`` stay aliases of the modules here."""
