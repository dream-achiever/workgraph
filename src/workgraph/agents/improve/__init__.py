# SPDX-License-Identifier: Apache-2.0
"""Feature graph for self-improvement (ADR-0080).

Every feature of a Python repo is found from the code, never declared by
hand: a new module or package is a new feature the next time the graph is
built, and a new import or shared data folder is a new dependency.
"""
