/* SPDX-License-Identifier: Apache-2.0
 * The workgraph fill window (ADR-0107), served by the board at /fill/bridge.
 * It holds the board token and is the only part that talks to the board;
 * the application page reaches it with postMessage only.
 */
(function(){
'use strict';
const TOKEN=document.querySelector('meta[name=board-token]').content;
const KNOWN=new Set(JSON.parse(document.getElementById('origins').textContent));
const ok=new Set(), $=id=>document.getElementById(id);
let lead=null, resume='', pageOrigin='';
function say(t,cls){const p=$('msg');p.textContent=t;p.className=cls||''}
let TOKEN_NOW=TOKEN;
async function call(path,body){
  return fetch(path,{method:body?'POST':'GET',cache:'no-store',
    headers:Object.assign({'X-Board-Token':TOKEN_NOW},body?{'Content-Type':'application/json'}:{}),
    body:body?JSON.stringify(body):undefined});
}
async function api(path,body){
  let r=await call(path,body);
  if(r.status===403){  // the board restarted with a new token: take it, retry once
    const page=await (await fetch('/fill/bridge',{cache:'no-store'})).text();
    const m=page.match(/name="board-token" content="([^"]+)"/);
    if(m){TOKEN_NOW=m[1];r=await call(path,body)}
  }
  if(!r.ok){let e='';try{e=(await r.json()).error}catch(_){e=r.statusText}throw new Error(e||('HTTP '+r.status))}
  return r;
}
function post(msg,origin,transfer){
  if(window.opener)window.opener.postMessage(msg,origin,transfer||[]);
}
function allow(origin){
  if(KNOWN.has(origin)||ok.has(origin))return Promise.resolve(true);
  return new Promise(res=>{
    const host=origin.replace(/^https?:\/\//,'');
    $('askhost').textContent=host;$('ask').hidden=false;
    say('This page is not a known application site.','warn');
    $('yes').onclick=()=>{ok.add(origin);$('ask').hidden=true;res(true)};
    $('no').onclick=()=>{$('ask').hidden=true;say('Not filled.');res(false)};
  });
}
function pick(list){
  return new Promise(res=>{
    const sel=$('pick');sel.innerHTML='<option value="">Pick the job…</option>';
    for(const x of list){const o=document.createElement('option');o.value=x.id;
      o.textContent=x.company+' — '+x.title;sel.appendChild(o)}
    $('picker').hidden=false;say('No lead on the board has this page as its form.','warn');
    $('use').onclick=()=>{if(sel.value){$('picker').hidden=true;res(sel.value)}};
  });
}
async function fill(e,data){
  if(!await allow(e.origin)){post({wg:'status',text:'Not filled: you said no.'},e.origin);return}
  pageOrigin=e.origin;  // only after the site is trusted
  const confirmed=!KNOWN.has(e.origin);
  say('Looking up the job…');
  let m=await (await api('/api/autofill/match',{url:String(data.url||''),origin:e.origin,confirmed})).json();
  let id=m.lead&&m.lead.id;
  if(m.resume)resume=m.resume;
  if(!id&&data.done&&lead)id=lead.id;
  if(!id){post({wg:'status',text:'Pick the job in the workgraph window.'},e.origin);id=await pick(m.choices||[])}
  if(data.done){showApplied(id,m.lead||lead);post({wg:'done',lead:m.lead||lead},e.origin);return}
  say('Finding answers…');
  const out=await (await api('/api/autofill/answers',{id,origin:e.origin,confirmed,fields:data.fields||[]})).json();
  lead=out.lead;resume=out.resume.name||'';
  let file=null;
  if(out.resume.file&&out.answers.some(a=>a.kind==='resume')){
    try{const r=await api('/api/autofill/resume?id='+encodeURIComponent(id));
      file={name:out.resume.file,type:out.resume.type,data:await r.arrayBuffer()}}
    catch(err){file={error:String(err.message||err)}}
  }
  post({wg:'answers',lead:out.lead,answers:out.answers,resume:file,missing:out.profile_missing},
       e.origin,file&&file.data?[file.data]:[]);
  $('job').textContent=lead.company+' — '+lead.title;
  say('Filled on the page. Check every field, then submit it yourself.','ok');
  $('after').hidden=false;
}
function showApplied(id,l){
  if(l){lead=l}
  $('job').textContent=lead?lead.company+' — '+lead.title:'';
  $('after').hidden=false;say('Submitted? Mark it as applied.','ok');
}
async function applied(){
  if(!lead)return {ok:false,error:'no job picked'};
  try{await api('/api/applied',{id:lead.id,resume});say('Marked as applied. Undo is on the board.','ok');
    $('after').hidden=true;return {ok:true}}
  catch(err){say('Could not mark it: '+err.message,'warn');return {ok:false,error:err.message}}
}
$('mark').onclick=async()=>{const r=await applied();if(pageOrigin)post(Object.assign({wg:'marked'},r),pageOrigin)};
window.addEventListener('message',async e=>{
  if(!window.opener||e.source!==window.opener)return;  // only the page that opened this window
  const d=e.data||{};
  try{
    if(d.wg==='hello'){window.opener.postMessage({wg:'ready'},e.origin);return}
    if(d.wg==='fill'){await fill(e,d);return}
    if(d.wg==='applied'){if(e.origin!==pageOrigin)return;
      const r=await applied();post(Object.assign({wg:'marked'},r),e.origin);return}
  }catch(err){say(String(err.message||err),'warn');post({wg:'status',text:'workgraph: '+String(err.message||err)},e.origin)}
});
if(window.opener){window.opener.postMessage({wg:'ready'},'*')}  // carries nothing
else{say('Open this from the bookmark on an application page.')}
})();
