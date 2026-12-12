# ADR-0089: Work-from-home days and model hours for all model work

- **Status:** Accepted
- **Date:** 2026-11-28
- **Related:** ADR-0087 (model hours), ADR-0061 (local models policy), ADR-0071 (runtime adapters)

## Context

ADR-0087 holds back only *background* model work outside the model hours; commands the developer types
always run. Some developers may use local models only at the office: on weekdays in office hours, for every
purpose (typed commands, MCP tools, delegate, jobs), and not at all on a day they work from home (power,
network or employer policy). ADR-0087 cannot express either rule, and nothing in workgraph knows which days
are work-from-home days.

## Decision

- `"applies_to"` in the `"hours"` setting of `~/.agents/models.json`: `"background"` (default, ADR-0087
  behaviour) or `"all"`. Set with `workgraph agents models hours --applies-to all`. With `"all"`, every process
  gets its runtime behind `HoursGate`, so typed commands, the `workgraph_delegate` MCP tool and `delegate`
  raise `OutsideModelHours` outside the hours too.
- `"wfh"` in the same file: `{"days": ["fri"], "dates": ["2026-12-03"], "office": ["2026-12-05"]}`.
  `days` repeat weekly, `dates` are single WFH days, `office` overrides a repeating day. On a WFH day
  `hours.allowed` is false for all model work, whatever `applies_to` says, and `closed_reason` names how
  to undo it. Past dates are dropped on save.
- `workgraph agents models wfh [on|off] [--date YYYY-MM-DD] [--days mon,fri|none] [--json]`; the day defaults
  to today by the laptop clock. Without arguments it shows the setting and today's state.
- `make_runtime` gates when the process is background, the hours apply to all work, or WFH days are set.
- The hub's `localai` reads the same keys: on a WFH day its jobs skip the model part even with `--force`;
  `localai claude` and `index search` follow `wfh` and `"applies_to": "all"`.

## Consequences

- Absent keys change nothing: a developer who never sets them keeps ADR-0087 behaviour.
- Declaring a WFH day is a manual step (`models wfh on`); workgraph does not guess location from the network.
- Cheap reads (version, installed, loaded) still pass, so status commands keep working on a WFH day.

## Amendment (2026-12-12): holidays are days off too

- `"holidays"` in the same file: `{"country": "IN", "yearly": ["01-01"], "dates": ["2026-12-31"],
  "work": ["2026-10-02"]}`. `country` picks a built-in calendar (IN: Republic Day, Independence Day,
  Gandhi Jayanti, Christmas, Good Friday from the Easter date, Holi and Diwali listed per year to 2030); when
  the optional `holidays` Python package is installed its calendar for that country is added, so any country
  works. `yearly` are `MM-DD` days off every year, `dates` single days off, `work` overrides a holiday.
- A holiday is treated like a WFH day: `hours.day_off` is the one check (WFH first, then holiday), used by
  `hours.allowed`/`closed_reason`, the scheduler, the office queue, the reranker, career leads and health.
  `make_runtime` gates when holidays are set.
- `workgraph agents models holidays [off|work] [--date D] [--country CC|none] [--yearly MM-DD,..|none] [--json]`
  shows the next holidays; `models hours --json` adds `holiday_today` and `open_now` is false on a holiday.
- Weekends stay governed by `hours.days` with `"applies_to": "all"`, which already holds typed commands.
- Absent key changes nothing. No new dependency: the package is optional (ADR-0090: no paid or hosted service).
