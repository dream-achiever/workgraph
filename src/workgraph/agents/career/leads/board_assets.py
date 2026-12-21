# SPDX-License-Identifier: Apache-2.0
"""The leads board page's CSS and JavaScript (style, buttons, redraw, apply queue)

Split out of :mod:`workgraph.agents.career.leads.board` (ADR-0105), which
imports these names back, so its old names keep working."""

from __future__ import annotations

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
