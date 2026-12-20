"""The launchd labels of workgraph's two LaunchAgents (ADR-0038).

Kept apart from :mod:`workgraph.daemon` so the modules split out of it can
use them as default arguments without importing the daemon at load time;
:mod:`workgraph.daemon` imports them back under their old names.
"""

from __future__ import annotations

LAUNCH_AGENT_LABEL = "com.workgraph.watch"

# Second, distinct LaunchAgent (ADR-0038): periodically runs `workgraph update`
# on a StartInterval schedule (not KeepAlive — this is a one-shot maintenance
# invocation, not a long-running process). Separate label so it never collides
# with the watch daemon's plist/registration.
UPDATE_LAUNCH_AGENT_LABEL = "com.workgraph.update"
