# SPDX-License-Identifier: Apache-2.0
"""Query-cost guard for production data MCP servers (plan v4 E16, ADR-0072).

The read-only proxy limits which tools, the gate limits how often; this
guard limits how much work one call may do. Rules per store kind are data
(``query_guard.json``); a user file can only tighten them.
"""
