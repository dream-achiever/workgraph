# SPDX-License-Identifier: Apache-2.0
"""Deleted job openings never show on the leads board (developer, 2026-12-14).

A posting can be deleted or filled any day after it was first listed. The
daily run checks each job still open on the board (new leads of the last
``DAYS`` runs that were not applied to, hidden or already found gone) at most
once a day: the job board's page and, when found, the employer's own form.
A page that is gone (``fetch.alive`` is False) puts the job in ``gone.json``
for good; the board never shows it again. An unsure answer (bot wall, rate
limit, site down) keeps the job: only a clear "gone" hides it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import applylink, rank
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import read_obj, write_obj
from workgraph.agents.context import HubPaths

DAYS = 7  # the runs the board shows open leads from
MAX_CHECKS = 300  # per run; the board shows far fewer
Alive = Callable[[str], bool | None]


def gone_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "gone.json"


def checked_path(paths: HubPaths) -> Path:
    return cfgmod.leads_dir(paths) / "alive-checked.json"


def load(paths: HubPaths) -> set[str]:
    """Ids of job openings found deleted."""
    return set(read_obj(gone_path(paths)))


def mark(paths: HubPaths, found: dict[str, str], day: str) -> None:
    """Remember deleted openings (id -> the URL that was gone)."""
    if not found:
        return
    data = read_obj(gone_path(paths))
    for lead_id, url in found.items():
        data.setdefault(lead_id, {"day": day, "url": url})
    write_obj(gone_path(paths), data)


def open_leads(paths: HubPaths, skip: Iterable[str] = ()) -> list[Lead]:
    """Jobs the board can still show: new leads of the last ``DAYS`` runs
    not applied to (a pipeline job at stage ``lead`` still counts as open),
    not in ``skip``, not already gone and not dropped by today's rules
    (``rank.off_now``)."""
    folder = cfgmod.leads_dir(paths)
    files = (
        sorted(folder.glob("????-??-??.json"), reverse=True)[:DAYS]
        if folder.is_dir()
        else []
    )
    done = {k for k, j in pipeline.by_lead(paths).items() if j.get("stage") != "lead"}
    drop = done | set(skip) | load(paths)
    cfg = cfgmod.load(paths)
    links = applylink.load(paths)
    out: dict[str, Lead] = {}
    for f in files:
        data = read_obj(f)
        new_ids = set(data.get("new_ids") or [])
        for raw in data.get("leads") or []:
            lead_id = str(raw.get("id", ""))
            if lead_id in new_ids and lead_id not in drop and lead_id not in out:
                lead = Lead.from_json(raw)
                link = links.get(lead_id)
                if not rank.off_now(lead, cfg, link.where if link else ""):
                    out[lead_id] = lead
    return list(out.values())


def urls_of(lead: Lead, links: dict[str, applylink.ApplyLink]) -> list[str]:
    """The pages the board links to for a job: the board's and the form."""
    out = [lead.url] if lead.url else []
    link = links.get(lead.id)
    if link is not None and link.direct and link.url and link.url not in out:
        out.append(link.url)
    return out


def recheck(
    paths: HubPaths,
    alive: Alive,
    day: str,
    *,
    skip: Iterable[str] = (),
    log: Callable[[str], None] = lambda _m: None,
) -> dict[str, str]:
    """Check each open job at most once per ``day``; returns the gone ones
    (id -> URL), already saved to ``gone.json``."""
    checked = read_obj(checked_path(paths))
    links = applylink.load(paths)
    todo = [x for x in open_leads(paths, skip) if checked.get(x.id) != day]
    todo = todo[:MAX_CHECKS]
    pairs = [(x.id, u) for x in todo for u in urls_of(x, links)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(alive, [u for _, u in pairs]))
    found: dict[str, str] = {}
    for (lead_id, url), ok in zip(pairs, answers, strict=True):
        if ok is False:
            found.setdefault(lead_id, url)
    keep = {x.id for x in open_leads(paths, skip)}
    checked = {k: v for k, v in checked.items() if k in keep}
    checked.update({x.id: day for x in todo})
    write_obj(checked_path(paths), checked)
    mark(paths, found, day)
    if found:
        log(f"{len(found)} job opening(s) deleted since they were listed: hidden")
    return found
