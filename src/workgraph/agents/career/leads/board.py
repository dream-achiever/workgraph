# SPDX-License-Identifier: Apache-2.0
"""The one leads page a pinned browser tab keeps open (ADR-0084).

Built fresh on every request from the saved runs, the pipeline and the votes:

* **New today**: the latest run's new leads you have not acted on;
* **Still open**: new leads from the last ``EARLIER_DAYS`` runs, same rule;
* **Applied**: leads you marked applied, with the résumé you sent.

Each open lead names the résumé to send (``resumes.suggest``). Post text is
a stranger's and is escaped; the page's buttons carry a per-server token.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
from dataclasses import dataclass, field
from typing import Any, cast

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import (
    applylink,
    applytime,
    fresh,
    jobsites,
    rank,
    resumes,
    runner,
    websearch,
)
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import gone as gonemod
from workgraph.agents.career.leads.digest import is_ai, line
from workgraph.agents.career.leads.normalize import Lead, minutes_since
from workgraph.agents.career.store import career_dir, read_obj
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

EARLIER_DAYS = gonemod.DAYS  # 7: the runs whose open leads the board shows
APPLIED_SHOWN = 30


@dataclass
class Card:
    lead: Lead
    day: str  # the run that first listed it
    suggestion: resumes.Suggestion | None = None
    job: dict[str, Any] | None = None
    link: applylink.ApplyLink | None = None  # the employer's form, when found
    skipped: bool = False  # marked "Not for me"; shown only to bring it back
    questions: bool = False  # website index on: "Interview questions" section
    # a "just posted" lead with no direct form: kept in its section, applied
    # to on the job board (the fresh run looks no form up)
    on_board: bool = False


@dataclass
class Board:
    day: str = ""
    generated: str = ""
    today: str = ""
    new: list[Card] = field(default_factory=list)
    earlier: list[Card] = field(default_factory=list)
    applied: list[Card] = field(default_factory=list)
    board_only: list[Card] = field(default_factory=list)  # no direct form found
    skipped: list[Card] = field(default_factory=list)  # "Not for me", can come back
    resumes: list[resumes.Resume] = field(default_factory=list)
    search_problem: str = ""  # why web search stopped early in the last run
    just_posted: list[Card] = field(default_factory=list)  # today's fresh run
    fresh_generated: str = ""  # when the fresh run last added a lead
    sites: list[jobsites.SiteLinks] = field(default_factory=list)  # sign-in sites
    now: dt.datetime | None = None  # for "posted N min ago"
    pace: str = ""  # minutes per application and this week's count (applytime)
    # the prepared apply queue (queue.py, ADR-0106); empty when queue_size = 0
    queue: list[Any] = field(default_factory=list)  # queue.Item, board order
    queue_line: str = ""  # ready / waiting for model hours / next drafting run
    queue_stamp: str = ""  # queue.json "updated"

    def stamp(self) -> str:
        """Changes when the page would: a new run, a new "just posted" lead,
        a new day, or (queue on) a newly prepared lead."""
        base = f"{self.day}|{self.generated}|{self.today}|{self.fresh_generated}"
        return f"{base}|{self.queue_stamp}" if self.queue_stamp else base


def vocab(cfg: cfgmod.LeadsConfig) -> list[str]:
    base = [str(s) for s in rank.words()["skills"]]
    return list(dict.fromkeys([*base, *(s.lower() for s in cfg.skills)]))


def resume_terms(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, words: list[str]
) -> dict[str, list[str]]:
    cache = career_dir(paths) / "resume-terms.json"
    return {r.name: resumes.terms_for(r, words, cache) for r in cfg.resumes}


def build(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, now: dt.datetime | None = None
) -> Board:
    board = Board(today=cfgmod.today(cfg, now).isoformat(), resumes=cfg.resumes)
    board.now = now or dt.datetime.now(dt.UTC)
    board.pace = applytime.summary(paths, cfg, pipeline.load(paths)["jobs"], board.now)
    if cfg.site_links:
        board.sites = jobsites.links(cfg, jobsites.from_bookmarks(cfg)[1])
    if cfg.search.provider:
        board.search_problem = websearch.problem(paths)
    folder = cfgmod.leads_dir(paths)
    files = (
        sorted(folder.glob("????-??-??.json"), reverse=True)[:EARLIER_DAYS]
        if folder.is_dir()
        else []
    )
    fresh_dir = cfgmod.fresh_dir(paths)
    fresh = (
        sorted(fresh_dir.glob("????-??-??.json"), reverse=True)[:EARLIER_DAYS]
        if fresh_dir.is_dir()
        else []
    )
    if not files and not fresh:
        return board
    latest = read_obj(files[0]) if files else {}
    if files:
        board.day, board.generated = files[0].stem, str(latest.get("generated", ""))
    # today's "just posted" leads first; earlier days' join "Still open"
    ordered = [
        *((f, board.just_posted) for f in fresh if f.stem == board.today),
        *((f, board.new if f == files[0] else board.earlier) for f in files),
        *((f, board.earlier) for f in fresh if f.stem != board.today),
    ]
    hidden = runner.rejected_ids(paths)
    deleted = gonemod.load(paths)  # deleted openings are never shown
    jobs = pipeline.by_lead(paths)
    links = applylink.load(paths)
    words = vocab(cfg)
    terms = resume_terms(paths, cfg, words)
    shown: set[str] = set()
    for f, section in ordered:
        data = latest if files and f == files[0] else read_obj(f)
        if section is board.just_posted:
            board.fresh_generated = str(data.get("generated", ""))
        new_ids = set(data.get("new_ids") or [])
        for raw in data.get("leads") or []:
            lead = Lead.from_json(raw)
            if lead.id not in new_ids or lead.id in shown or lead.id in deleted:
                continue
            shown.add(lead.id)
            if lead.id in hidden:
                board.skipped.append(Card(lead, f.stem, skipped=True))
                continue
            link = links.get(lead.id)
            if rank.off_now(lead, cfg, link.where if link else ""):
                continue  # today's rules (goal, words, employer's location) drop it
            job = jobs.get(lead.id)
            if job and job.get("stage") != "lead":
                continue  # listed under Applied, from the pipeline
            card = Card(
                lead,
                f.stem,
                resumes.suggest(lead, cfg.resumes, terms, words),
                link=links.get(lead.id),
            )
            if card.link is not None and not card.link.direct:
                if section is board.just_posted:  # fast beats a direct form
                    card.on_board = True
                    section.append(card)
                else:  # the daily-run sections, as before
                    board.board_only.append(card)
            else:  # direct, or not looked up yet (`career leads resolve`)
                section.append(card)
    board.just_posted.sort(key=lambda c: c.lead.posted_at, reverse=True)
    for job in sorted(
        (j for j in jobs.values() if j.get("stage") != "lead"),
        key=lambda j: str(j.get("updated", "")),
        reverse=True,
    )[:APPLIED_SHOWN]:
        stub = Lead(
            source=str(job.get("source", "")),
            label=str(job.get("source", "")),
            url=str(job.get("url", "")),
            title=str(job.get("title", "")),
            company=str(job.get("company", "")),
            id=str(job.get("lead", "")),
        )
        board.applied.append(Card(stub, str(job.get("created", ""))[:10], job=job))
    if index_on(paths):
        for c in (*board.just_posted, *board.new, *board.earlier, *board.applied,
                  *board.board_only):  # fmt: skip
            c.questions = True
    if cfg.queue_size:
        from workgraph.agents.career.leads import queue as queuemod

        board.queue = queuemod.items(paths, cfg, board)
        board.queue_line = queuemod.line(paths, board.queue, board.now)
        board.queue_stamp = queuemod.updated(paths)
    return board


def index_on(paths: HubPaths) -> bool:
    """The website index is on and has sites (``study.index_source``)."""
    index_source = feature_hooks.load("study.index_source")

    try:
        return cast(bool, index_source.enabled(paths))
    except Exception:  # c) the index is optional: the board never breaks on it
        from workgraph import report

        report.exception(
            "career-board",
            "check the website index",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return False


# ------------------------------------------------------------------ render

_CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--mut:#6e6e73;--line:#e5e5ea;--card:#f5f5f7;
--ai:#5e5ce6;--ok:#248a3d;--acc:#0071e3;--warn:#b25000}
@media (prefers-color-scheme:dark){:root{--bg:#1c1c1e;--fg:#f2f2f7;--mut:#a1a1a6;
--line:#38383a;--card:#2c2c2e;--ai:#7d7aff;--ok:#30d158;--acc:#0a84ff;--warn:#ff9f0a}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,system-ui,
sans-serif;margin:0 auto;max-width:900px;padding:24px 16px 64px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px}
.sub{color:var(--mut);margin:0 0 8px}
.card{background:var(--card);border-radius:10px;padding:12px 14px;margin:10px 0}
.card a.t{color:inherit;font-weight:600;text-decoration:none}
.card a.t:hover{text-decoration:underline}.co{color:var(--mut)}
.ai{background:var(--ai);color:#fff;border-radius:4px;font-size:11px;
padding:1px 6px;margin-left:6px;vertical-align:1px}
.meta{color:var(--mut);font-size:13px}.fit{color:var(--ok)}
.cv{margin-top:8px;font-size:13px}.cv b{color:var(--acc)}
.cv .miss{color:var(--warn)}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px}
button,select{font:inherit;font-size:13px;border-radius:7px;padding:5px 11px;
border:1px solid var(--line);background:var(--bg);color:var(--fg);cursor:pointer}
button.go{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:600}
button:disabled{opacity:.5;cursor:default}
.done{color:var(--ok);font-weight:600}.empty{color:var(--mut)}
a.apply{color:var(--acc);font-weight:600}
details.fill,details.iq{margin-top:8px;font-size:13px}details.iq summary,
details.fill summary,details.later summary,
details.skipped summary{cursor:pointer;color:var(--acc)}
details.later,details.skipped{margin-top:28px}
table.ff{border-collapse:collapse;width:100%;margin-top:6px}
table.ff td{border-top:1px solid var(--line);padding:6px 4px;vertical-align:top}
table.ff td.l{width:32%;color:var(--mut)}table.ff .a{white-space:pre-wrap}
table.ff .n{color:var(--mut);font-size:12px}table.ff button{padding:2px 8px}
.iqbody ol{margin:4px 0 6px;padding-left:22px}.iqbody li{margin:3px 0}
.iqbody h4{margin:8px 0 2px;font-size:13px}
.hot{color:var(--ok)}ul.sites{margin:6px 0;padding-left:20px;font-size:14px}
ul.sites li{margin:4px 0}details.sites{margin-top:20px}
details.sites summary{cursor:pointer;color:var(--acc);font-weight:600}
.hint{color:var(--mut);font-size:13px;border-left:3px solid var(--line);
padding-left:10px;margin:12px 0}
"""

_JS = """
let TOKEN=document.querySelector('meta[name=board-token]').content;
let STAMP=document.querySelector('meta[name=board-stamp]').content;
// Redraw the board in place, never a full reload: open sections, loaded
// "What to fill in" answers, résumé picks and the scroll position stay.
async function refresh(){
  const y=window.scrollY;
  let doc;
  try{const r=await fetch('/',{cache:'no-store'});
    if(!r.ok)throw r.status;
    doc=new DOMParser().parseFromString(await r.text(),'text/html')}
  catch(e){location.reload();return}
  const next=doc.getElementById('board'),cur=document.getElementById('board');
  if(!next||!cur){location.reload();return}
  const cards={};
  for(const c of cur.querySelectorAll('.card[data-id]'))cards[c.dataset.id]=c;
  for(const c of next.querySelectorAll('.card[data-id]')){
    const old=cards[c.dataset.id];if(!old)continue;
    for(const k of ['fill','iq']){
      const of=old.querySelector('details.'+k),nf=c.querySelector('details.'+k);
      if(of&&nf)nf.replaceWith(of)}
    const os=old.querySelector('select'),ns=c.querySelector('select');
    if(os&&ns&&[...ns.options].some(o=>o.value===os.value))ns.value=os.value}
  for(const d of cur.querySelectorAll('details[open]:not(.fill):not(.iq)')){
    const k=d.className,n=next.querySelector('details.'+k.split(' ')[0]);
    if(k&&n)n.open=true}
  cur.replaceWith(document.adoptNode(next));
  const m=doc.querySelector('meta[name=board-stamp]');if(m)STAMP=m.content;
  const t=doc.querySelector('meta[name=board-token]');if(t)TOKEN=t.content;
  window.scrollTo(0,y);
}
async function post(path,body,again){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json',
    'X-Board-Token':TOKEN},body:JSON.stringify(body)});
  // the server restarted with a new token: take it from a fresh page, retry once
  if(r.status===403&&!again){await refresh();return post(path,body,true)}
  const j=await r.json().catch(()=>({error:r.statusText}));
  if(!r.ok){alert(j.error||r.statusText);return null}
  return j;
}
// an apply link opened: the start of "minutes per application" (no alert,
// the link opens whatever this answers)
function opened(e){
  const a=e.target.closest('a[data-open]');if(!a)return;
  const card=a.closest('[data-id]');if(!card)return;
  fetch('/api/opened',{method:'POST',keepalive:true,headers:{'Content-Type':
    'application/json','X-Board-Token':TOKEN},
    body:JSON.stringify({id:card.dataset.id})}).catch(()=>{})}
document.addEventListener('click',opened);
document.addEventListener('auxclick',opened);
document.addEventListener('click',async e=>{
  const b=e.target.closest('button[data-act]');if(!b)return;
  const card=b.closest('[data-id]');const id=card.dataset.id;
  const sel=card.querySelector('select');
  b.disabled=true;
  const res=await post('/api/'+b.dataset.act,{id,resume:sel?sel.value:''});
  if(res&&b.dataset.act!=='reveal')await refresh();else b.disabled=false;
});
function el(tag,cls,text){const n=document.createElement(tag);
  if(cls)n.className=cls;if(text!=null)n.textContent=text;return n}
function answerCell(card,f){
  const td=el('td');const a=el('div','a',f.answer||'');td.append(a);
  if(f.answer){const b=el('button',null,'Copy');
    b.onclick=()=>{navigator.clipboard.writeText(a.textContent);b.textContent='Copied'};
    td.append(' ',b)}
  if(f.kind==='draft'){const b=el('button',null,f.answer?'Redraft':'Draft with local model');
    b.onclick=async()=>{b.disabled=true;b.textContent='Drafting… (up to a minute)';
      const r=await post('/api/draft',{id:card.dataset.id,label:f.label,
        resume:(card.querySelector('select')||{}).value||''});
      if(r){f.answer=r.answer;f.note=r.note;td.replaceWith(answerCell(card,f))}
      else{b.disabled=false;b.textContent='Draft with local model'}};
    td.append(' ',b)}
  if(f.options&&f.options.length&&!f.answer)td.append(el('div','n','options: '+f.options.join(' · ')));
  if(f.note)td.append(el('div','n',f.note));
  return td}
async function loadFill(card){
  const box=card.querySelector('.fillbody');
  const r=await fetch('/api/fill?id='+encodeURIComponent(card.dataset.id),{cache:'no-store'});
  const d=await r.json();box.textContent='';
  if(!r.ok){box.textContent=d.error||'failed';return}
  const head=el('div','n',d.source+(d.resume?' · upload '+d.resume.name:''));box.append(head);
  if(d.profile_missing.length)box.append(el('div','n',
    'Not in your profile yet: '+d.profile_missing.join(', ')+
    ' (workgraph agents career profile set KEY VALUE)'));
  const t=el('table','ff');
  for(const f of d.fields){const tr=el('tr');
    tr.append(el('td','l',f.label+(f.required?' *':'')));tr.append(answerCell(card,f));t.append(tr)}
  box.append(t)}
const WEB=u=>/^https?:/i.test(u)?u:'#';  // index links are web pages only
const FIT={role:'For this role',any:'Role not stated',other:'Other roles at the company'};
async function loadIQ(d){
  const box=d.querySelector('.iqbody');
  const q='/api/questions?company='+encodeURIComponent(d.dataset.company)+
    '&role='+encodeURIComponent(d.dataset.role);
  let r,j;
  try{r=await fetch(q,{cache:'no-store'});j=await r.json()}
  catch(e){box.textContent='failed';return}
  box.textContent='';
  if(!r.ok){box.textContent=j.error||'failed';return}
  if(!j.questions.length){
    box.append(el('div','n','No interview questions for '+j.company+
      ' in your website index yet.'))}
  for(const fit of ['role','any','other']){
    const qs=j.questions.filter(x=>x.fit===fit);if(!qs.length)continue;
    box.append(el('h4',null,FIT[fit]));const ol=el('ol');
    for(const x of qs){const li=el('li',null,x.q+' ');
      const a=el('a','n',(x.role?x.role+' · ':'')+x.host);a.href=WEB(x.url);
      a.target='_blank';a.rel='noopener noreferrer';li.append(a);ol.append(li)}
    box.append(ol)}
  if(j.pages.length){const p=el('div','n','Interview pages: ');
    j.pages.forEach((x,i)=>{const a=el('a',null,x.title);a.href=WEB(x.url);
      a.target='_blank';a.rel='noopener noreferrer';if(i)p.append(' · ');p.append(a)});
    box.append(p)}}
document.addEventListener('toggle',e=>{const d=e.target;
  if(d.classList&&d.classList.contains('fill')&&d.open&&!d.dataset.done){
    d.dataset.done='1';loadFill(d.closest('[data-id]'))}
  if(d.classList&&d.classList.contains('iq')&&d.open&&!d.dataset.done){
    d.dataset.done='1';loadIQ(d)}},true);
async function check(){
  try{const r=await fetch('/api/state',{cache:'no-store'});const s=await r.json();
    if(s.stamp!==STAMP)await refresh();}catch(e){}
}
const POLL=+(document.querySelector('meta[name=board-poll]')||{}).content||600;
setInterval(check,POLL*1000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)check()});
"""  # noqa: E501 (inline JavaScript)


def _resume_block(card: Card, rs: list[resumes.Resume]) -> str:
    e = html.escape
    s = card.suggestion
    if not rs:
        return (
            '<div class="cv">No résumés yet: <code>workgraph agents career leads '
            "resume add NAME FILE</code></div>"
        )
    if s is None:
        return ""
    bits = [f"Apply with <b>{e(s.name)}</b>"]
    if s.fits:
        bits.append(f"role: {e(', '.join(s.fits))}")
    if s.matched:
        bits.append(f"matches {e(', '.join(s.matched[:8]))}")
    if not s.matched and not s.fits:
        bits.append("no skill overlap; your default")
    out = " · ".join(bits)
    if s.missing:
        out += (
            f' · <span class="miss">post asks, résumé lacks: '
            f"{e(', '.join(s.missing))}</span>"
        )
    return f'<div class="cv">{out}</div>'


def _select(card: Card, rs: list[resumes.Resume]) -> str:
    if not rs:
        return ""
    e = html.escape
    pick = card.suggestion.name if card.suggestion else rs[0].name
    opts = "".join(
        f'<option value="{e(r.name, quote=True)}"'
        f"{' selected' if r.name == pick else ''}>{e(r.name)}</option>"
        for r in rs
    )
    return (
        f'<select aria-label="résumé sent">{opts}</select>'
        '<button data-act="reveal" title="Show the file in Finder to attach it">'
        "Show file</button>"
    )


_COPY_OF = re.compile(r"^\s*copy of\s+", re.I)


def shown_title(title: str) -> str:
    """The title as the board shows it: without a recruiter's "Copy of" prefix.

    Display only; the stored title (and so the job id) never changes.
    """
    return _COPY_OF.sub("", title) or title


def _posted(card: Card, now: dt.datetime | None, hot_minutes: int) -> str:
    """ " · posted 7 min ago" (bold when inside the "just posted" window)."""
    age = minutes_since(card.lead, now) if now else None
    if age is None:
        return ""
    text = f"posted {fresh.ago(age)}"
    if hot_minutes and age <= hot_minutes:
        return f' · <b class="hot">{html.escape(text)} — apply first</b>'
    return f" · {html.escape(text)}"


def _card(
    card: Card,
    rs: list[resumes.Resume],
    now: dt.datetime | None = None,
    hot_minutes: int = 0,
) -> str:
    e = html.escape
    x = card.lead
    ai = '<span class="ai">AI</span>' if is_ai(x) else ""
    fit = ' class="fit"' if x.night in ("async", "fit") else ""
    link = card.link
    target = link.url if link and link.direct else x.url
    title = e(shown_title(x.title))
    head = (
        f'<a class="t" href="{e(target, quote=True)}" rel="noopener noreferrer" '
        f'target="_blank">{title}</a> <span class="co">— {e(x.company)}</span>{ai}'
    )
    if card.skipped:
        return (
            f'<div class="card" data-id="{e(x.id, quote=True)}">{head}'
            f'<div class="row"><span class=meta>listed {e(card.day)}</span>'
            '<button data-act="unskip">Bring back</button></div></div>'
        )
    if card.job is not None:
        j = card.job
        used = f" with {e(str(j['resume']))}" if j.get("resume") else ""
        undo = (
            '<button data-act="undo">Undo</button>'
            if j.get("stage") == "applied"
            else ""
        )
        return (
            f'<div class="card" data-id="{e(x.id, quote=True)}">{head}'
            f'<div class="row"><span class="done">{e(str(j.get("stage", "")))}'
            f"</span><span class=meta>{e(card.day)}{used}</span>{undo}</div>"
            f"{_questions_block(card)}</div>"
        )
    return (
        f'<div class="card" data-id="{e(x.id, quote=True)}">{head}'
        f'<div class="meta"><span{fit}>{e(line(x))}</span> · via {e(x.label)}'
        f" · listed {e(card.day)}{_posted(card, now, hot_minutes)}</div>"
        f'<div class="meta">{e("; ".join(x.reasons))}</div>'
        f"{_apply_block(card)}"
        f"{_resume_block(card, rs)}"
        f"{_questions_block(card)}"
        '<details class="fill"><summary>What to fill in</summary>'
        '<div class="fillbody">Loading…</div></details>'
        f'<div class="row">{_select(card, rs)}'
        '<button class="go" data-act="applied">I applied</button>'
        '<button data-act="skip">Not for me</button></div></div>'
    )


def _questions_block(card: Card) -> str:
    """Questions the company asked, for this role first, loaded when opened
    (``GET /api/questions``, from the website index); "" without an index."""
    x = card.lead
    if not card.questions or not x.company.strip():
        return ""
    e = html.escape
    return (
        f'<details class="iq" data-company="{e(x.company, quote=True)}" '
        f'data-role="{e(x.title, quote=True)}"><summary>Interview questions at '
        f'{e(x.company)}</summary><div class="iqbody">Loading…</div></details>'
    )


def _apply_block(card: Card) -> str:
    e = html.escape
    link, x = card.link, card.lead
    if link is None:
        return (
            '<div class="cv miss">Direct form not looked up yet '
            "(<code>career leads resolve</code>)</div>"
        )
    if not link.direct and card.on_board:
        return (
            f'<div class="cv"><a class="apply" data-open="1" href="'
            f'{e(x.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"Apply on the job board ({e(x.label)}) ↗</a>"
            ' <span class="meta">no direct form looked up yet</span></div>'
        )
    if not link.direct:
        return (
            f'<div class="cv miss">No direct form found: <a data-open="1" href="'
            f'{e(x.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{e(x.label)} page</a></div>"
        )
    return (
        f'<div class="cv"><a class="apply" data-open="1" '
        f'href="{e(link.url, quote=True)}" '
        f'target="_blank" rel="noopener noreferrer">Apply on {e(link.label())} ↗</a>'
        f' <span class="meta">{e(link.how)}</span></div>'
    )


def _section(
    title: str,
    cards: list[Card],
    rs: list[resumes.Resume],
    empty: str,
    now: dt.datetime | None = None,
    hot_minutes: int = 0,
) -> str:
    body = "".join(_card(c, rs, now, hot_minutes) for c in cards) or (
        f'<p class="empty">{empty}</p>'
    )
    return f"<h2>{html.escape(title)} ({len(cards)})</h2>{body}"


def _sites(rows: list[jobsites.SiteLinks]) -> str:
    """Searches on job sites that need your sign-in: links only, opened in
    this browser; workgraph never reads these sites."""
    if not rows:
        return ""
    e = html.escape
    out = []
    for row in rows:
        links = " · ".join(
            f'<a href="{e(url, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer">{e(text)}</a>'
            for text, url in row.links
        )
        notes = [n for n in (row.newest, row.site.note) if n]
        if row.bookmarked:
            notes.append(f"{row.bookmarked} in your bookmarks")
        meta = f' <span class="meta">({e("; ".join(notes))})</span>' if notes else ""
        out.append(f"<li><b>{e(row.site.label)}</b>: {links}{meta}</li>")
    return (
        '<details class="sites" open><summary>Search job sites that need your '
        f'sign-in ({len(rows)})</summary><ul class="sites">{"".join(out)}</ul>'
        '<p class="meta">Links only: they open in this browser, signed in as you. '
        "workgraph never reads these sites.</p></details>"
    )


def render(board: Board, cfg: cfgmod.LeadsConfig, token: str) -> str:
    e = html.escape
    rs = board.resumes
    hot = cfg.fresh_minutes
    just = (
        _section(
            f"Just posted (last {fresh.WINDOW_HOURS} h, newest first)",
            board.just_posted,
            rs,
            "Nothing new since the last daily run.",
            board.now,
            hot,
        )
        if hot or board.just_posted
        else ""
    )
    sites = _sites(board.sites)
    if not board.day and not board.just_posted:
        main = (
            '<p class="empty">No runs yet: <code>workgraph agents career leads run'
            "</code></p>" + sites
        )
    else:
        stale = (
            f' · <span class="miss">last run {e(board.day or "none")}, not today</span>'
            if board.day != board.today
            else ""
        )
        main = (
            f'<p class="sub">Window {e(cfg.window)} ({e(cfg.zone_name())}) · '
            f"latest run {e(board.day)}{stale} · {len(board.new)} new · "
            f"{sum(1 for c in board.new if is_ai(c.lead))} AI</p>"
            + (f'<p class="sub pace">{e(board.pace)}</p>' if board.pace else "")
            + (_queue_section(board, rs) if cfg.queue_size else "")
            + '<p class="hint"><b>Apply on …</b> opens the employer\'s own form. '
            "<b>What to fill in</b> lists its fields with your answers to copy. "
            "<b>Interview questions</b> shows what the company asked, this role "
            "first, from interview pages in your website index. Then click "
            "<b>I applied</b>: it moves to Applied and into "
            "<code>career jobs</code> with a follow-up in 7 days.</p>"
            + (_fill_bookmark(cfg) if cfg.autofill else "")
            + just
            + sites
            + _section(
                "New today", board.new, rs, "Nothing new in this run.", board.now, hot
            )
            + _section(
                "Still open",
                board.earlier,
                rs,
                f"Nothing left from the last {EARLIER_DAYS} runs.",
                board.now,
                hot,
            )
            + _section("Applied", board.applied, rs, "Nothing marked applied yet.")
            + (
                f'<p class="miss">Web search for direct forms stopped: '
                f"{e(board.search_problem)}</p>"
                if board.search_problem
                else ""
            )
            + (
                f'<details class="later"><summary>Board page only '
                f"({len(board.board_only)}): no direct form found</summary>"
                + "".join(_card(c, rs) for c in board.board_only)
                + "</details>"
                if board.board_only
                else ""
            )
            + (
                f'<details class="skipped"><summary>Not for me '
                f"({len(board.skipped)}): only these jobs are hidden, never their "
                "company</summary>"
                + "".join(_card(c, rs) for c in board.skipped)
                + "</details>"
                if board.skipped
                else ""
            )
        )
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f'<meta name="board-token" content="{e(token, quote=True)}">'
        f'<meta name="board-stamp" content="{e(board.stamp(), quote=True)}">'
        f'<meta name="board-poll" content="{60 if hot else 600}">'
        '<link rel=icon href="data:,">'
        f"<title>Job leads</title><style>{_CSS}</style></head><body>"
        f'<h1>Job leads</h1><main id="board">{main}</main>'
        f"<script>{_JS}</script>"
        + (f"<script>{_QUEUE_JS}</script>" if cfg.queue_size else "")
        + "</body></html>\n"
    )


def _fill_bookmark(cfg: cfgmod.LeadsConfig) -> str:
    """The one-click fill bookmark (ADR-0107): drag it to the bookmarks bar."""
    from workgraph.agents.career.leads import autofill

    href = autofill.bookmarklet(f"http://127.0.0.1:{cfg.port}")
    return (
        '<p class="hint fill">Fill forms in one click: drag '
        f'<a class="bmk" href="{html.escape(href, quote=True)}" '
        'style="font-weight:600;padding:2px 8px;border:1px solid var(--acc);'
        'border-radius:6px;text-decoration:none" '
        'title="Drag me to the bookmarks bar">Fill with workgraph</a> to your '
        "bookmarks bar. On a Greenhouse, Lever or Ashby application page (or an "
        "employer's own form) click it: it fills your answers and the résumé, "
        "outlines each field green (filled) or orange (left for you, with the "
        "reason) and <b>never submits</b>. Check the form, submit it yourself, "
        "then <b>Mark as applied</b> in the small workgraph window.</p>"
    )


# ------------------------------------------------------------ apply queue

_QUEUE_CSS = """
.qcard{border:2px solid var(--acc)}.qst{font-size:13px;margin-top:6px}
.qst.ready{color:var(--ok)}.qst.wait,.qst.hand,.qcard .warn{color:var(--warn)}
.qcard code{font-size:12px;word-break:break-all}
"""

_QUEUE_JS = """
(function(){let cur='';
function cards(){return[...document.querySelectorAll('.qcard')]}
function show(){const cs=cards();if(!cs.length)return;
  let i=cs.findIndex(c=>c.dataset.id===cur);if(i<0)i=0;
  cs.forEach((c,k)=>{c.hidden=k!==i});cur=cs[i].dataset.id;
  const p=document.getElementById('qpos');if(p)p.textContent=(i+1)+' of '+cs.length}
document.addEventListener('click',e=>{
  const n=e.target.closest('button[data-qnext]');
  if(n){const cs=cards();const i=cs.findIndex(c=>c.dataset.id===cur);
    cur=cs[(i+1)%cs.length].dataset.id;show();return}
  const b=e.target.closest('button[data-copy]');if(!b)return;
  const a=b.parentElement.querySelector('.a');
  navigator.clipboard.writeText(a?a.textContent:b.dataset.copy);b.textContent='Copied'});
// the board redraws <main> in place: keep showing the same card
new MutationObserver(show).observe(document.body,{childList:true});
show()})();
"""


def _queue_status(status: str, entry: dict[str, Any], qline: str) -> str:
    e = html.escape
    if status == "ready":
        return '<div class="qst ready">Ready: everything below is filled in.</div>'
    if status == "waiting":
        nxt = qline.rsplit("next drafting run: ", 1)[-1] if qline else ""
        return (
            '<div class="qst wait">Free-text drafts wait for model hours'
            + (f" (next drafting run: {e(nxt)})" if nxt else "")
            + "; the rest is ready.</div>"
        )
    return (
        '<div class="qst hand">First found on an earlier day: no model draft; '
        "write the free-text answers yourself (or use the card below).</div>"
    )


def _queue_fields(entry: dict[str, Any], status: str) -> str:
    e = html.escape
    rows = []
    for f in entry.get("fields") or []:
        label = str(f.get("label", "")) + (" *" if f.get("required") else "")
        answer = str(f.get("answer", ""))
        note = str(f.get("note", ""))
        cell = f'<div class="a">{e(answer)}</div>' if answer else ""
        if answer:
            cell += ' <button data-copy="1">Copy</button>'
        elif f.get("kind") == "draft":
            cell += (
                '<div class="n">draft waiting for model hours</div>'
                if status == "waiting"
                else '<div class="n">write it yourself</div>'
            )
        if f.get("options") and not answer:
            cell += f'<div class="n">options: {e(" · ".join(f["options"]))}</div>'
        if note and (answer or f.get("kind") != "draft"):  # no button here
            warn = " warn" if note.startswith("check:") else ""
            cell += f'<div class="n{warn}">{e(note)}</div>'
        rows.append(f'<tr><td class="l">{e(label)}</td><td>{cell}</td></tr>')
    return f'<table class="ff">{"".join(rows)}</table>' if rows else ""


def _queue_card(
    item: Any, i: int, rs: list[resumes.Resume], now: dt.datetime | None, qline: str
) -> str:
    e = html.escape
    card, entry, status = item.card, item.entry, item.status
    x = card.lead
    ai = '<span class="ai">AI</span>' if is_ai(x) else ""
    link = card.link
    target = link.url if link and link.direct else x.url
    head = (
        f'<a class="t" href="{e(target, quote=True)}" rel="noopener noreferrer" '
        f'target="_blank">{e(shown_title(x.title))}</a> '
        f'<span class="co">— {e(x.company)}</span>{ai}'
    )
    only = (
        '<div class="qst wait">Job-board link only: no direct employer form '
        "was found; apply on the job board's page.</div>"
        if entry.get("board_only")
        else ""
    )
    cv = entry.get("resume") or {}
    kind = "tailored PDF" if cv.get("tailored") else f"résumé {cv.get('name', '')}"
    resume = (
        f'<div class="cv">Upload ({e(kind)}): <span class="a"><code>'
        f"{e(str(cv.get('file', '')))}</code></span> "
        '<button data-copy="1">Copy path</button></div>'
    )
    source = f'<div class="n meta">{e(str(entry.get("source", "")))}</div>'
    missing = entry.get("profile_missing") or []
    prof = (
        f'<div class="n meta">Not in your profile yet: {e(", ".join(missing))} '
        "(<code>workgraph agents career profile set KEY VALUE</code>)</div>"
        if missing
        else ""
    )
    hidden = " hidden" if i else ""
    return (
        f'<div class="card qcard" data-id="{e(x.id, quote=True)}"{hidden}>{head}'
        f'<div class="meta">{e(line(x))} · via {e(x.label)} · listed '
        f"{e(card.day)}{_posted(card, now, 0)}</div>"
        f'<div class="meta">{e("; ".join(x.reasons))}</div>'
        f"{_queue_status(status, entry, qline)}{only}{_apply_block(card)}{resume}"
        f"{source}{prof}{_queue_fields(entry, status)}"
        f'<div class="row">{_select(card, rs)}'
        '<button data-qnext="1">Next</button>'
        '<button class="go" data-act="applied">I applied</button>'
        '<button data-act="skip">Not for me</button></div></div>'
    )


def _queue_section(board: Board, rs: list[resumes.Resume]) -> str:
    """ "Today's N": one prepared job at a time, in board order; the full
    board stays below it."""
    e = html.escape
    n = len(board.queue)
    pos = f' <span class="meta" id="qpos">1 of {n}</span>' if n else ""
    body = "".join(
        _queue_card(it, i, rs, board.now, board.queue_line)
        for i, it in enumerate(board.queue)
    ) or (
        '<p class="empty">Nothing prepared yet: '
        "<code>workgraph agents career leads prepare</code></p>"
    )
    return (
        f"<style>{_QUEUE_CSS}</style>"
        f'<p class="sub queue">{e(board.queue_line)}</p>'
        f"<h2>Today's {n}{pos}</h2>{body}"
    )


def state(board: Board) -> str:
    return json.dumps(
        {
            "stamp": board.stamp(),
            "day": board.day,
            "new": len(board.new),
            "earlier": len(board.earlier),
            "just_posted": len(board.just_posted),
            "applied": len(board.applied),
        }
    )
