# SPDX-License-Identifier: Apache-2.0
"""One prioritised inbox over every queue that waits for the developer (ADR-0109).

A read-only view: each queue keeps its own store and command; the inbox reads
them through small adapters (:mod:`.sources`), merges the same item seen in
several queues (:mod:`.model`) and orders it by priority, then age. Archiving
(off by default) hides old items in a restorable file and never touches a
queue's store (:mod:`.store`).
"""
