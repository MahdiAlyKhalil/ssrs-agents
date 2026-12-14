// The HTML report engine. One file for every HTML report: a report only brings its settings (the JSON in #config, written
// by app/htmlreport.py from the designer's *.page.json). Runs on the report server itself, so the reader's own Windows
// sign-in and report permissions apply. No libraries, nothing loaded from the internet.
const CFG=JSON.parse(document.getElementById('config').textContent);
const RS='/ReportServer', NS='http://schemas.microsoft.com/sqlserver/reporting/2010/03/01/ReportServer';

// ---------------------------------------------------------------- helpers
const $=id=>document.getElementById(id);
const SVG='http://www.w3.org/2000/svg', SVGTAGS=new Set('svg g rect line path circle text title'.split(' '));
function el(tag,at={},...kids){const e=SVGTAGS.has(tag)?document.createElementNS(SVG,tag):document.createElement(tag);
  for(const[k,v]of Object.entries(at)){if(v==null||v===false)continue;if(k.startsWith('on'))e.addEventListener(k.slice(2),v);else e.setAttribute(k,v)}
  e.append(...kids.flat().filter(k=>k!=null));return e}
const REP=window.__report={state:'loading',errors:[]};          // read by the platform's automatic page check
addEventListener('error',e=>REP.errors.push(String(e.message)));
addEventListener('unhandledrejection',e=>REP.errors.push(String(e.reason&&e.reason.message||e.reason)));
const full=n=>n==null?'–':Math.round(n).toLocaleString('en-US').replace(/^-0$/,'0');
function short(n){if(n==null)return'–';const a=Math.abs(n),f=(d,s,p)=>(n/d).toLocaleString('en-US',{maximumFractionDigits:p,minimumFractionDigits:p})+s;
  return a>=1e9?f(1e9,'B',2):a>=1e6?f(1e6,'M',1):a>=1e4?f(1e3,'K',0):a>=1e3?f(1e3,'K',1):a<10&&a%1?n.toFixed(1):full(n)}
const axis=n=>short(n).replace(/\.0+(?=[BMK])|(\.\d)0(?=B)/,'$1');
const pct=(x,d=1)=>x==null?'–':(x*100).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d})+'%';
const chg=(b,l)=>b!=null&&l>0?(b-l)/l:null;
const day=s=>{const m=/^(\d{4})-(\d\d)-(\d\d)/.exec(s||'');return m?new Date(+m[1],m[2]-1,+m[3]).toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'}):s||''};
const fmt=(v,t,brief)=>v==null||v===''?'–':t==='percent'?pct(v):t==='date'?day(v):t==='text'?String(v):t==='decimal'?v.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):brief?short(v):full(v);
const store={get(k){try{return localStorage.getItem(k)}catch{return null}},set(k,v){try{localStorage.setItem(k,v)}catch{}}};
function ticks(lo,hi,n=5){if(!(hi>lo))return[lo];const raw=(hi-lo)/n,p=10**Math.floor(Math.log10(raw)),s=[1,2,2.5,5,10].map(x=>x*p).find(x=>x>=raw*.999),o=[];
  for(let t=Math.ceil(lo/s-1e-6)*s;t<=hi+s*1e-6;t+=s)o.push(Math.abs(t)<s*1e-6?0:t);return o}
const clip=(t,w)=>{const n=Math.max(3,Math.floor(w/6.5));return t.length>n?t.slice(0,n-1).trimEnd()+'…':t};
function wrapText(t,w){const o=[''];for(const word of t.split(' ')){const i=o.length-1;if((o[i]+' '+word).trim().length*6.4>w&&o[i])o.push(word);else o[i]=(o[i]+' '+word).trim()}
  const r=o.slice(0,2);if(o.length>2)r[1]+=' …';return r.map(s=>clip(s,w+6))}
const cap=s=>s&&s[0].toUpperCase()+s.slice(1);

// small calculator for tiles and columns: names of columns, numbers, + - * / ( ) and change(now, before)
const parsed=new Map();
function compile(src){
  if(parsed.has(src))return parsed.get(src);
  const tk=src.match(/[A-Za-z_]\w*|\d+(?:\.\d+)?|[-+*/(),]/g)||[];let i=0;
  const no=()=>{throw Error(`Cannot read the calculation "${src}"`)}, eat=c=>{if(tk[i]!==c)no();i++};
  const bin=(f,a,b)=>g=>{const x=a(g),y=b(g);return x==null||y==null?null:f(x,y)};
  const atom=()=>{const t=tk[i++]||'';
    if(t==='('){const e=add();eat(')');return e}
    if(t==='-'){const e=atom();return g=>{const x=e(g);return x==null?null:-x}}
    if(/^\d/.test(t))return()=>+t;
    if(t==='change'&&tk[i]==='('){i++;const a=add();eat(',');const b=add();eat(')');return bin(chg,a,b)}
    if(/^[A-Za-z_]/.test(t))return g=>g(t);
    no()};
  const mul=()=>{let a=atom();while(tk[i]==='*'||tk[i]==='/'){const op=tk[i++],b=atom();a=bin(op==='*'?(x,y)=>x*y:(x,y)=>y===0?null:x/y,a,b)}return a};
  const add=()=>{let a=mul();while(tk[i]==='+'||tk[i]==='-'){const op=tk[i++],b=mul();a=bin(op==='+'?(x,y)=>x+y:(x,y)=>x-y,a,b)}return a};
  const e=add();if(i<tk.length)no();parsed.set(src,e);return e}
const sum=(rs,k)=>{let t=0,any=false;for(const r of rs)if(r[k]!=null){t+=r[k];any=true}return any?t:null};
const calcRow=(src,r)=>compile(src)(k=>r[k]);
const calc=(src,rs)=>compile(src)(k=>k==='count'?items(rs).length:sum(rs,k));
const num=(src,rs)=>src?calc(src,rs)??0:0;

// ---------------------------------------------------------------- filters: the report's own parameters
let P=[], V={}, shownKey=null, job=null, CTX={};
const byName=n=>P.find(p=>p.name===n);
const visible=()=>P.filter(p=>p.visible);
function readHash(){for(const[k,v]of new URLSearchParams(location.hash.slice(1)))V[k]=k in V?[].concat(V[k],v):v}
function writeHash(){const h=new URLSearchParams();
  for(const p of visible()){const v=V[p.name];if(v==null||(p.type==='DateTime'&&v===p.dated))continue;[].concat(v).forEach(x=>h.append(p.name,x))}
  history.replaceState(null,'','#'+h)}
function values(all){const o=[];
  for(const p of visible()){const v=V[p.name];
    if(v==null){if(all&&p.nullable&&!p.multi&&!p.def.length)o.push([p.name+':isnull','true']);continue}
    if(p.type==='DateTime'&&v===p.dated)continue;                 // the report's own default, e.g. today
    [].concat(v).forEach(x=>o.push([p.name,x]))}
  return o}
const url=extra=>`${RS}?${encodeURIComponent(CFG.reportPath)}&rs:Command=Render${extra}${values(true).map(([k,v])=>`&${k}=${encodeURIComponent(v)}`).join('')}`;
const ready=()=>P.length>0&&visible().every(p=>{const v=V[p.name];return p.multi?(v?v.length>0:p.def.length>0):(v!=null&&(v!==''||p.blank))||p.nullable});
const usDate=s=>{const m=/^(\d\d?)\/(\d\d?)\/(\d{4})/.exec(s||'');return m?`${m[3]}-${m[1].padStart(2,'0')}-${m[2].padStart(2,'0')}`:/^\d{4}-\d\d-\d\d/.test(s||'')?s.slice(0,10):null};
async function askParams(){
  const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
  const sent=P.length?values():Object.entries(V).flatMap(([k,v])=>[].concat(v).map(x=>[k,x]));
  const body=`<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><GetItemParameters xmlns="${NS}"><ItemPath>${esc(CFG.reportPath)}</ItemPath><ForRendering>true</ForRendering><Values>${sent.map(([k,v])=>`<ParameterValue><Name>${esc(k)}</Name><Value>${esc(v)}</Value></ParameterValue>`).join('')}</Values></GetItemParameters></soap:Body></soap:Envelope>`;
  const r=await fetch(`${RS}/ReportService2010.asmx`,{method:'POST',credentials:'include',headers:{'Content-Type':'text/xml; charset=utf-8','Accept-Language':'en-US',SOAPAction:`"${NS}/GetItemParameters"`},body});
  const x=new DOMParser().parseFromString(await r.text(),'text/xml');
  if(!r.ok)throw Error(r.status===401?'You do not have access to this report.':(x.querySelector('faultstring')?.textContent.split('--->')[0]||`The report server answered ${r.status}.`));
  const all=(e,n)=>[...e.getElementsByTagNameNS(NS,n)], t=(e,n)=>[...e.children].find(c=>c.localName===n)?.textContent;
  P=all(x,'ItemParameter').map(e=>{
    const type=t(e,'ParameterTypeName'), p={name:t(e,'Name'),type,label:(t(e,'Prompt')||'').trim(),multi:t(e,'MultiValue')==='true',nullable:t(e,'Nullable')==='true',blank:t(e,'AllowBlank')==='true',
      options:all(e,'ValidValue').map(v=>({value:t(v,'Value')??'',label:(t(v,'Label')||t(v,'Value')||'').trim()})),
      deps:all(e,'Dependency').map(d=>d.textContent), def:[...(all(e,'DefaultValues')[0]?.children||[])].map(v=>v.textContent)};
    p.visible=t(e,'PromptUser')!=='false'&&!!p.label;
    if(type==='Boolean'&&!p.options.length)p.options=[{value:'True',label:'Yes'},{value:'False',label:'No'}];
    if(type==='DateTime'&&!p.options.length){p.def=p.def.map(usDate).filter(Boolean);p.dated=p.def[0]}
    return p})}
async function loadParams(){
  try{await askParams()}catch(e){if(P.length||!Object.keys(V).length)throw e;V={};await askParams()}      // a stale link must not lock the page
  for(const p of P){
    let v=V[p.name];if(!p.visible){delete V[p.name];continue}
    const ok=x=>!p.options.length||p.options.some(o=>o.value===x);
    if(p.multi){if(v!=null){v=[].concat(v).filter(ok);V[p.name]=v.length&&!(p.options.length&&v.length===p.options.length&&p.def.length===v.length)?v:null}}
    else{if(Array.isArray(v))v=v[0];if(v==null||!ok(v))v=p.def.length&&ok(p.def[0])?p.def[0]:null;V[p.name]=v}}}
const feeds=n=>P.filter(p=>p.deps.includes(n));
async function changed(p){        // a choice other lists depend on: refresh those lists, keep their value where it still exists
  const down=new Set(), walk=n=>feeds(n).forEach(d=>{if(!down.has(d)){down.add(d);walk(d.name)}});walk(p.name);
  const was=[...down].filter(d=>d.visible).map(d=>[d.name,V[d.name]]);
  if(was.length){
    was.forEach(([n])=>V[n]=null);drawFilters();if(!await params())return;
    let again=false;
    for(const[n,v]of was){const q=byName(n);if(v!=null&&q&&[].concat(v).every(x=>!q.options.length||q.options.some(o=>o.value===x))){V[n]=v;if(feeds(n).some(d=>d.visible))again=true}}
    if(again)await params()}
  drawFilters();if(!data){if(ready())run();else ask()}}
function ask(){const p=visible().find(p=>!p.multi&&V[p.name]==null&&!p.nullable);REP.state='choose';REP.missing=p?.name;
  say(p?`Choose ${/^[aeiou]/i.test(p.label)?'an':'a'} ${p.label.toLowerCase()} to ${visible().some(q=>!q.multi&&V[q.name]!=null&&q.options.length)?'continue':'start'}.`:'Select Show report to load the figures.')}
async function params(){$('progress').classList.add('on');
  try{await loadParams();drawFilters();return true}
  catch(e){REP.state='error';REP.message=e.message;say(`The filters could not be loaded. ${e.message}`,true,()=>params().then(ok=>ok&&(ready()?run():ask())));return false}
  finally{if(!job)$('progress').classList.remove('on')}}
const closePops=()=>document.querySelectorAll('.pop').forEach(p=>{p.parentNode.querySelector('button').setAttribute('aria-expanded','false');p.remove()});
addEventListener('pointerdown',e=>{if(!e.target.closest('.pick'))closePops()});
function pick(p){
  const n=p.options.length, cur=p.multi?(V[p.name]||p.def):V[p.name], label=x=>p.options.find(o=>o.value===x)?.label;
  const text=(p.multi?(!n||!cur.length?null:cur.length===n?'All':cur.length===1?label(cur[0]):`${cur.length} selected`):label(cur))||'Choose';
  const box=el('div',{class:'pick','data-p':p.name}), btn=el('button',{type:'button','aria-haspopup':'listbox','aria-expanded':'false',title:text,onclick:()=>box.querySelector('.pop')?closePops():open()},el('small',{},p.label),el('b',{},text));
  function open(){
    closePops();btn.setAttribute('aria-expanded','true');
    const many=n>8, sel=new Set(p.multi&&cur.length<n?cur:[]), list=el('div',{class:'opts',role:'listbox','aria-multiselectable':p.multi?'true':null}), q=el('input',{type:'search',placeholder:'Type to search','aria-label':`Search ${p.label}`});
    const draw=()=>list.replaceChildren(...p.options.filter(o=>o.label.toLowerCase().includes(q.value.trim().toLowerCase())).slice(0,400).map(o=>{const on=p.multi?sel.has(o.value):cur===o.value;
      return el('button',{type:'button',class:'opt',role:'option','aria-selected':String(on),onclick(){
        if(!p.multi){closePops();btn.focus();V[p.name]=o.value;return changed(p)}
        const at=list.scrollTop,i=[...list.children].indexOf(this);sel.has(o.value)?sel.delete(o.value):sel.add(o.value);draw();list.scrollTop=at;list.children[i]?.focus({preventScroll:true})}},el('i',{},on?'✓':''),o.label)}));
    const apply=()=>{closePops();V[p.name]=sel.size&&sel.size<n?[...sel]:p.def.length===n?null:p.options.map(o=>o.value);changed(p)};
    const pop=el('div',{class:'pop'},many?q:null,list,p.multi?el('div',{class:'popfoot'},el('button',{type:'button',onclick(){sel.clear();draw()}},'Clear (all)'),el('button',{type:'button',onclick:apply},'Apply')):null);
    q.addEventListener('input',draw);
    pop.addEventListener('keydown',e=>{const o=[...list.children],i=o.indexOf(document.activeElement);
      if(e.key==='ArrowDown'){e.preventDefault();o[Math.min(i+1,o.length-1)]?.focus()}
      if(e.key==='ArrowUp'){e.preventDefault();(i>0?o[i-1]:many?q:o[0])?.focus()}
      if(e.key==='Escape'){e.stopPropagation();closePops();btn.focus()}});
    draw();box.append(pop);const r=pop.getBoundingClientRect();if(r.right>innerWidth-8)pop.style.left=`${innerWidth-8-r.right}px`;
    (many?q:list.querySelector('[aria-selected=true]')||list.firstChild)?.focus();list.querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest'})}
  box.append(btn);return box}
function field(p){
  const t=p.type==='DateTime'?'date':p.type==='Integer'||p.type==='Float'?'number':'text';
  return el('label',{class:'date','data-p':p.name},el('small',{},p.label),el('input',{type:p.multi?'text':t,step:p.type==='Float'?'any':null,value:p.multi?(V[p.name]||p.def).join(', '):V[p.name],placeholder:p.nullable?'Any':null,
    onchange(){const v=this.value.trim();V[p.name]=p.multi?(v?v.split(/\s*,\s*/):null):v===''&&!p.blank?null:v;changed(p)}}))}
function drawFilters(){
  const ok=ready(), dirty=JSON.stringify(values(true))!==shownKey;
  $('filters').replaceChildren(...visible().map(p=>p.options.length||(p.type==='String'&&p.deps.length)?pick(p):field(p)),el('button',{class:'go',type:'button',id:'go',disabled:!ok||!dirty,onclick:run},'Show report'));
  for(const[id,f]of[['aClassic',''],['aXls','&rs:Format=EXCELOPENXML'],['aPdf','&rs:Format=PDF']]){const a=$(id);a.style.visibility=ok?'':'hidden';a.href=url(f)}}
// "{P_Company}" in a text becomes the chosen label; {P_Year:yy} its last two digits; {P_Company:code} the raw value
const tx=s=>(s||'').replace(/\{(\w+)(?::(\w+))?\}/g,(m,n,f)=>{
  const p=byName(n);if(!p)return m;const v=V0[n]??(p.multi?p.def:null), lab=x=>p.type==='DateTime'?day(x):p.options.find(o=>o.value===x)?.label||x;
  if(f==='yy')return String(v??'').slice(-2);
  if(f==='code')return[].concat(v??'').join(', ');
  if(p.multi)return!v||v.length===p.options.length?`All (${p.label.toLowerCase()})`:v.length<=2?v.map(lab).join(', '):`${v.length} selected (${p.label.toLowerCase()})`;
  return v==null?'any':lab(v)});

// ---------------------------------------------------------------- data
let data=null, V0={};                        // data: {table: {rows, totals}}; V0: the filters the shown figures belong to
function readTable(x,t){
  const root=x.getElementsByTagNameNS('*',t.element)[0];if(!root)throw Error('The report came back in an unexpected layout.');
  const conv=(v,type)=>v==null||v===''?null:type==='text'||type==='date'?v.trim():isNaN(v)?null:Number(v), cols=Object.entries(t.columns), rows=[], seen=new Map();
  (function walk(e,above){                   // a detail row also gets the cells of the groups it sits in
    const own=e===root?{}:{...above};
    for(const a of e.attributes){if(e!==root)own[a.localName]=a.value;if(e.localName!==t.row&&!seen.has(a.localName))seen.set(a.localName,a.value)}
    if(e!==root&&e.localName===t.row){rows.push(Object.fromEntries(cols.map(([k,c])=>[k,conv(own[c.cell],c.type)])));return}
    for(const c of e.children)walk(c,own)})(root,{});
  const totals={};for(const[k,c]of cols)if(c.total&&seen.has(c.total)){const v=conv(seen.get(c.total),'number');if(v!=null)totals[k]=v}
  return{rows,totals}}
async function loadData(signal){
  const u=url('&rs:Format=XML&rs:ClearSession=true'), cut=u.indexOf('&');
  const r=await(u.length<1900?fetch(u,{credentials:'include',signal}):fetch(u.slice(0,cut),{method:'POST',credentials:'include',signal,headers:{'Content-Type':'application/x-www-form-urlencoded'},body:u.slice(cut+1)}));
  const text=await r.text();
  if(!r.ok||/^\s*<(!doctype )?html/i.test(text)){
    if(r.status===401)throw Error('You do not have access to this report.');
    const b=new DOMParser().parseFromString(text,'text/html');b.querySelectorAll('style,script,a').forEach(e=>e.remove());
    throw Error((b.body.textContent.split('Reporting Services Error').pop().replace(/\s+/g,' ').trim()||`The report server answered ${r.status}.`).slice(0,400))}
  const x=new DOMParser().parseFromString(text,'text/xml'), out={};for(const[n,t]of Object.entries(CFG.data))out[n]=readTable(x,t);return out}
function say(text,err,retry){const m=$('msg');m.hidden=!text;m.className='msg'+(err?' err':'');m.replaceChildren(el('span',{},text||''),...(retry?[el('button',{onclick:retry},'Try again')]:[]))}
async function run(){
  job?.abort();const me=job=new AbortController(), key=JSON.stringify(values(true)), t0=Date.now(), used=structuredClone(V);
  shownKey=key;drawFilters();writeHash();REP.state='loading';$('main').classList.add('stale');$('progress').classList.add('on');
  const tick=()=>say(`Reading live data… ${Math.round((Date.now()-t0)/1000)}s`+(Date.now()-t0>12000?'. Larger selections can take up to a minute.':''));tick();const timer=setInterval(tick,1000);
  try{
    const d=await loadData(me.signal);if(me!==job)return;
    V0=used;CTX={secs:(Date.now()-t0)/1000,at:new Date()};data=d;
    ROWS=d.main.rows.map(r=>({...r,_id:ITEM?String(r[ITEM.id]??''):'',_n:ITEM?String(r[ITEM.name]??r[ITEM.id]??'').trim()||'(no name)':''}));
    shortNames();if(!ROWS.some(r=>r._id===UI.focus))UI.focus=null;UI.all=false;UI.page=1;REP.rows=ROWS.length;
    if(ROWS.length){say('');$('main').hidden=false;render();REP.state='ready'}else{$('main').hidden=true;REP.state='empty';say('Nothing found for this selection.')}}
  catch(e){if(e.name==='AbortError')return;shownKey=null;drawFilters();REP.state='error';REP.message=e.message;say(`The report could not be loaded. ${e.message}`,true,run)}
  finally{clearInterval(timer);if(me===job){job=null;$('main').classList.remove('stale');$('progress').classList.remove('on')}}}

// ---------------------------------------------------------------- shared drawing
const ITEM=CFG.item, MEAS=CFG.measures, TABLE=CFG.blocks.find(b=>b.type==='table');
const UI={measure:0,focus:null,all:false,page:1,q:'',sort:null,open:new Set(TABLE.groups.map((g,i)=>g.open===false?-1:i))};
let ROWS=[],PRINT=false;
const focused=()=>UI.focus==null?ROWS:ROWS.filter(r=>r._id===UI.focus);
const memo=new WeakMap();
function items(rs){            // one entry per item, its rows added up
  if(!ITEM)return rs;if(memo.has(rs))return memo.get(rs);
  const m=new Map();for(const r of rs){let g=m.get(r._id);if(!g)m.set(r._id,g=[]);g.push(r)}
  const out=[...m.values()].map(g=>{const o={_id:g[0]._id,_n:g[0]._n};for(const[k,c]of Object.entries(CFG.data.main.columns))o[k]=c.type==='text'||c.type==='date'?g[0][k]:sum(g,k);return o});
  memo.set(rs,out);return out}
// one giant next to bars too small to read: the platform's page check reports it
const flat=v=>{const s=[...v].sort((a,b)=>b-a);return s.length>4&&s[0]>0&&s[s.length>>1]/s[0]<.02?1:null};
// a code such as "100|124" only exists to keep rows apart; readers don't need to see it
const codeOf=r=>ITEM.id!==ITEM.name&&!r._id.includes('|')?r._id:null;
// "Bedding · DECORATION" is "Bedding" in a chart, unless there are two different Beddings
let SHORT=new Map();
function shortNames(){const by=new Map(),cut=n=>n.split(' · ')[0];for(const r of ROWS){const k=cut(r._n);by.set(k,(by.get(k)||new Set()).add(r._id))}
  SHORT=new Map(ROWS.map(r=>[r._id,by.get(cut(r._n)).size===1?cut(r._n):r._n]))}
const nick=r=>SHORT.get(r._id)||r._n;
const one=()=>ITEM?.one||'row', many=()=>ITEM?.many||'rows', an=w=>(/^[aeiou]/i.test(w)?'an ':'a ')+w;
const setFocus=c=>{if(!ITEM)return;UI.focus=UI.focus===c?null:c;hideTip();render()};
const dim=id=>UI.focus!=null&&UI.focus!==id?' dim':'';
const M=()=>MEAS[UI.measure], now=r=>r[M().now]||0, bef=r=>r[M().before]||0, upGood=m=>m.goodWhen!=='down';
// an amount where less is better (old stock, overdue) is drawn in the warm accent, everywhere on the page
const warm=()=>!M().before&&!upGood(M()), tone=()=>warm()?'var(--hot)':'var(--now)', tone2=()=>warm()?'var(--hot2)':'var(--now2)';
const own=v=>Array.isArray(v)?v[UI.measure]:v, bucket=k=>own(k.value),       // a list holds one entry per measure
   part=x=>pct(x,x>0&&x<.1?1:0);
const hideTip=()=>{$('tip').hidden=true};
function tipAt(title,lines,x,y){
  const t=$('tip');t.replaceChildren(el('strong',{},title),...lines.map(([k,v])=>el('div',{},el('span',{},k),el('b',{},v))));t.hidden=false;
  const w=t.offsetWidth,h=t.offsetHeight;t.style.left=Math.max(8,Math.min(innerWidth-w-8,x+w+24>innerWidth?x-w-16:x+16))+'px';t.style.top=Math.max(8,Math.min(innerHeight-h-8,y+16))+'px'}
function tipOf(r){
  const m=M(),b=now(r),o=[[`${m.label} ${tx(CFG.now)}`.trim(),fmt(b,m.type)]];
  if(m.before){const l=bef(r);o.push([cap(tx(CFG.before)),fmt(l,m.type)],['Difference',fmt(b-l,m.type)],['Change',pct(chg(b,l))])}
  else if(m.whole){const a=r[m.whole]||0;o.push([cap(tx(m.wholeText)),fmt(a,m.type)],['Share',pct(a>0?b/a:null)])}
  for(const t of CFG.tiles)if(t.type==='percent'&&!t.only&&!/\bcount\b/.test(t.value))o.push([tx(t.label),pct(calcRow(t.value,r))]);return o}
function mark(r,label,lines,...k){
  const g=el('g',{class:'mark'+dim(r._id),tabindex:0,role:'button','aria-label':label},...k), show=(x,y)=>tipAt(r._n,lines(r),x,y);
  g.addEventListener('pointermove',e=>show(e.clientX,e.clientY));g.addEventListener('pointerleave',hideTip);g.addEventListener('blur',hideTip);
  g.addEventListener('focus',()=>{if(g.matches(':focus-visible')){const b=g.getBoundingClientRect();show(b.left+b.width/2,b.top+b.height/2)}});
  g.addEventListener('click',()=>setFocus(r._id));g.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setFocus(r._id)}});return g}
const aria=r=>`${r._n}: ${fmt(now(r),M().type,true)}`+(M().before?`, ${pct(chg(now(r),bef(r)))} against ${tx(CFG.before)}`:'');
function delta(x,good,unit){
  if(x==null)return el('span',{},'no comparison');const flat=Math.abs(x)<.0005;
  return el('span',{class:flat||good==='none'?null:(x>0)===(good!=='down')?'good':'bad'},`${flat?'':x>0?'▲ ':'▼ '}${unit==='pt'?Math.abs(x*100).toFixed(1)+' pts':pct(Math.abs(x))}`)}
const AGE=n=>[...({2:[1],3:[0,3],4:[0,2,4],5:[0,1,3,4]}[n]||[0,1,2,3,4]).map(i=>`var(--a${i})`),'var(--hot)'];   // blue, newest to older; the oldest in the accent
function card(title,sub,legend,...kids){
  return el('section',{class:'card'},el('header',{},el('div',{},el('h2',{},title),sub?el('p',{},sub):null),
    legend?el('div',{class:'legend'},...legend.map(([c,t,dot])=>el('span',{class:dot?'dot':null,style:`--c:${c}`},t))):null),...kids)}
// the first `top` items (or all, after "Show all"), always including the focused one
function topList(all,top){
  const more=el('button',{class:'more',type:'button',onclick(){UI.all=!UI.all;render()}},UI.all?`Show the top ${top}`:all.length>200?'Show the top 200':`Show all ${all.length}`);more.hidden=all.length<=top;
  const rs=UI.all?all.slice(0,200):all.slice(0,top), f=UI.focus!=null&&!rs.some(r=>r._id===UI.focus)&&all.find(r=>r._id===UI.focus);
  return{more,rs:f?[...rs,f]:rs}}

// ---------------------------------------------------------------- headline, track, tiles
function hero(){
  const rs=focused(),m=M(),f=UI.focus!=null?items(rs)[0]:null,b=num(m.now,rs),l=m.before?num(m.before,rs):null,c=m.before?chg(b,l):null,is=m.verb||'is',h=CFG.headline;
  $('ctx').textContent=tx(CFG.context);$('chip').hidden=!f;$('chip').textContent=f?`${clip(f._n,230)}  ✕`:'';if(f)$('chip').setAttribute('aria-label',`Stop focusing on ${f._n}`);
  const subj=f?`${f._n} ${m.label.toLowerCase()}`:m.label, than=tx(CFG.beforeText);
  let t;
  if(h?.share&&!UI.measure){const x=calc(h.share,rs);t=`${f?f._n+': ':''}${pct(x,0)} ${tx(h.text)}`}
  else if(m.before)t=c==null?`${subj} ${is} ${fmt(b,m.type,true)}, with nothing to compare`:Math.abs(c)<.0005?`${subj} ${is} level with ${than.replace(/^at /,'')}`:`${subj} ${is} ${pct(Math.abs(c))} ${c<0?'lower':'higher'} than ${than}`;
  else if(m.whole&&num(m.whole,rs)>0)t=`${subj} ${is} ${part(b/num(m.whole,rs))} of ${tx(m.wholeText)}`;
  else{const n=items(rs).length;t=`${subj} ${is} ${fmt(b,m.type,true)}`+(f||!ITEM?'':` across ${full(n)} ${n===1?one():many()}`)}
  $('say').textContent=t;$('big').textContent=fmt(b,m.type,true);
  $('bigsub').textContent=[m.label.toLowerCase(),CFG.now?`in ${tx(CFG.now)}`:null].filter(Boolean).join(' ')+(m.type==='money'?`, ${tx(CFG.currency)||'company currency'}`:'');
  $('seg').hidden=MEAS.length<2;$('seg').replaceChildren(...MEAS.map((x,i)=>el('button',{type:'button','aria-pressed':String(i===UI.measure),onclick(){UI.measure=i;render()}},x.label)));
  const age=CFG.blocks.find(b=>b.type==='ageing');
  if(m.before)track(rs,b,l,m);else if(age&&(!UI.measure||Array.isArray(age.buckets[0].value)))segments(age.buckets.map(k=>[tx(k.label),num(bucket(k),rs)]),CFG.data.main.columns[bucket(age.buckets[0])].type);else if(m.whole)track(rs,b,null,m);else $('track').replaceChildren()}
const onNavy=(at,t,o=1)=>{const e=el('text',at,t);e.style.fill=`rgba(255,255,255,${o})`;e.style.fontSize='13px';return e};
function track(rs,b,l,m){            // the whole previous period is the track, now is the fill, the same point before is the pin
  const a=m.whole?num(m.whole,rs):null,box=$('track'),W=box.clientWidth,y=m.before?26:4,H=y+44,top=Math.max(a||0,b,l,1),x=v=>Math.max(0,v/top)*W,h=16,right=x(l)>W*.6,f=v=>fmt(v,m.type,true),small=W<480,whole=tx(m.wholeText)||'the whole period before';
  const s=el('svg',{height:H,viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':m.before?`${f(b)} now, ${f(l)} ${tx(CFG.before)}`:`${f(b)} of ${f(a)}`});
  s.append(el('rect',{x:0,y,width:a!=null?x(a):W,height:h,rx:8,fill:'rgba(255,255,255,.17)'}),el('rect',{x:0,y,width:Math.max(x(b),b>0?8:0),height:h,rx:8,fill:warm()?'#f47a3d':'#519ced'}));
  if(l>0)s.append(el('rect',{x:Math.min(W-2.5,Math.max(0,x(l)-1.25)),y:y-8,width:2.5,height:h+16,rx:1,fill:'#fff'}),onNavy({x:Math.min(W,Math.max(0,x(l)+(right?-8:8))),y:y-10,'text-anchor':right?'end':'start'},`${f(l)} ${tx(CFG.before)}`));
  if(a!=null){s.append(onNavy({x:0,y:y+h+22},a>0?`${part(b/a)} of ${whole}`:f(b),.95));if(!small)s.append(onNavy({x:W,y:y+h+22,'text-anchor':'end'},`${cap(whole)}: ${f(a)}`,.75))}
  box.replaceChildren(s)}
function segments(parts,type){       // one whole split into ordered parts, light (first) to dark (last)
  const box=$('track'),W=box.clientWidth,tot=parts.reduce((t,p)=>t+Math.max(0,p[1]),0)||1,cols=[...({2:['#b6d5f8'],3:['#d3e5fb','#84b9f3'],4:['#d3e5fb','#84b9f3','#3f86dd']}[parts.length]||['#e3effd','#b6d5f8','#84b9f3','#519ced','#2f7fe0'].slice(0,parts.length-1)),'#f47a3d'];
  const s=el('svg',{role:'img','aria-label':parts.map(p=>`${p[0]} ${pct(p[1]/tot,0)}`).join(', ')});let x=0,lx=0,ly=54;
  parts.forEach(([n,v],i)=>{const w=Math.max(0,v)/tot*W,c=cols[i%cols.length],t=pct(Math.max(0,v)/tot,0);
    if(w>.5){const g=el('g',{},el('rect',{x,y:2,width:Math.max(1,w-2),height:28,rx:4,fill:c}));if(w>t.length*8+14){const e=el('text',{x:x+8,y:21,class:'seglabel'},t);e.style.fill='#10203c';g.append(e)}
      g.addEventListener('pointermove',e=>tipAt(n,[['Amount',fmt(v,type)],['Share',pct(v/tot)]],e.clientX,e.clientY));g.addEventListener('pointerleave',hideTip);s.append(g)}
    x+=w;const lw=n.length*6.8+34;if(lx&&lx+lw>W){lx=0;ly+=20}const e=onNavy({x:lx+15,y:ly},n,.85);s.append(el('rect',{x:lx,y:ly-9,width:9,height:9,rx:3,fill:c}),e);lx+=lw});
  s.setAttribute('height',ly+8);s.setAttribute('viewBox',`0 0 ${W} ${ly+8}`);box.replaceChildren(s)}
function tiles(){
  const rs0=focused();$('tiles').hidden=!CFG.tiles.length;$('tiles').style.setProperty('--n',CFG.tiles.length);
  $('tiles').replaceChildren(...CFG.tiles.map(t=>{
    const rs=t.only?rs0.filter(r=>r[t.only]!=null):rs0,v=rs.length?calc(t.value,rs):null,p=t.type==='percent',out=[];
    if(v==null)out.push(tx(t.none)||'Not available for this selection');
    else{
      if(t.before){const o=calc(t.before,rs);out.push(delta(p?(o==null?null:v-o):chg(v,o),t.goodWhen,p?'pt':''),` from ${fmt(o,t.type,true)}`)}
      else if(t.target!=null)out.push(el('span',{class:(v>=t.target)===(t.goodWhen!=='down')?'good':'bad'},v>=t.target?'▲ above':'▼ below'),` the target of ${fmt(t.target,t.type,true)}`);
      if(t.of){const w=calc(t.of,rs),q=w>0?v/w:null;out.push(`${q==null?'–':part(q)} ${tx(t.ofText)||'of the total'}`,el('i',{class:'meter'},el('i',{style:`width:${Math.max(0,Math.min(1,q||0))*100}%;background:var(--${t.goodWhen==='down'?'hot':'now'})`})))}
      if(t.only&&rs.length<rs0.length)out.push(`${out.length?', ':''}${items(rs).length} of ${items(rs0).length} ${many()}`);
      if(t.note)out.push((out.length?'. ':'')+tx(t.note))}
    return el('div',{class:'tile'},el('small',{},tx(t.label)),el('b',{},fmt(v,t.type,true)),el('p',{},...out))}))}

// ---------------------------------------------------------------- blocks: each returns {node, draw, half}
const bar=(x,y,w,h,end)=>{const r=Math.min(4,h,w/2);return end==='top'?`M${x} ${y+h}V${y+r}Q${x} ${y} ${x+r} ${y}H${x+w-r}Q${x+w} ${y} ${x+w} ${y+r}V${y+h}Z`:`M${x} ${y}H${x+w}V${y+h-r}Q${x+w} ${y+h} ${x+w-r} ${y+h}H${x+r}Q${x} ${y+h} ${x} ${y+h-r}Z`};
const gridX=(s,ts,x,h,f)=>{for(const t of ts)s.append(el('line',{class:'grid',x1:x(t),x2:x(t),y1:0,y2:h-22}),el('text',{x:x(t),y:h-6,'text-anchor':'middle'},f(t)))};
const gridY=(s,ts,y,a,b,f)=>{for(const t of ts)s.append(el('line',{class:'grid',x1:a,x2:b,y1:y(t),y2:y(t)}),el('text',{x:a-10,y:y(t)+4,'text-anchor':'end'},f(t)))};
const rowHit=(cy,W)=>el('rect',{class:'hit',x:0,y:cy-14,width:W,height:28,rx:7}), nameText=(r,cy,w)=>el('text',{x:0,y:cy+4,style:'fill:var(--ink)'},clip(nick(r),w));
function waterfall(box,title,steps,f,join=true){      // steps: {n name, a from, b to, c colour, t total, r item, v amount}
  const m=M(),W=box.clientWidth,H=PRINT?235:300,pad={t:22,r:4,b:40,l:52},ends=steps.flatMap(s=>[s.a,s.b]),hi=Math.max(...ends,1)*1.04,lo=Math.min(0,...ends),y=v=>pad.t+(hi-v)/(hi-lo)*(H-pad.t-pad.b),bw=(W-pad.l-pad.r)/steps.length,th=Math.min(m.before?24:34,bw*.5),s=el('svg',{width:W,height:H,role:'group','aria-label':title});
  gridY(s,ticks(lo,hi),y,pad.l,W,axis);
  steps.forEach((p,i)=>{const cx=pad.l+bw*(i+.5),y0=y(Math.max(p.a,p.b)),h=Math.max(2,Math.abs(y(p.a)-y(p.b))),up=p.b>=p.a;
    const kids=[el('rect',{class:'hit',x:cx-bw/2+2,y:4,width:bw-4,height:H-6,rx:8}),el('path',{d:bar(cx-th/2,y0,th,h,p.t||up?'top':'bottom'),fill:p.c}),
      el('text',{class:'v',x:cx,y:p.t||up?y0-7:y0+h+15,'text-anchor':'middle'},p.t?fmt(p.b,m.type,true):f(p.v)),...wrapText(p.n,bw-8).map((t,j)=>el('text',{x:cx,y:H-pad.b+20+j*15,'text-anchor':'middle'},t))];
    if(join&&i<steps.length-1)s.append(el('line',{class:'grid',style:'stroke:var(--then)',x1:cx+th/2+2,x2:cx+bw-th/2-2,y1:y(p.b),y2:y(p.b)}));
    s.append(p.r?mark(p.r,aria(p.r),m.before?tipOf:r=>[...tipOf(r),['Share of total',pct(now(r)/num(m.now,ROWS))]],...kids):el('g',{class:UI.focus!=null?'dim':null},...kids))});
  box.replaceChildren(s)}
const stepsFor=box=>Math.max(3,Math.min(10,Math.floor((box.clientWidth-52)/112)-(M().before?3:2)));
function buildup(b){                  // no comparison: the biggest items stack up to the total
  const box=el('div'),m=M(),all=items(ROWS).filter(r=>Math.abs(now(r))>=.5).sort((p,q)=>now(q)-now(p)),tot=num(m.now,ROWS),title=tx(b.title)||`What makes up ${m.label.toLowerCase()}`;
  let k=0,acc=0;if(tot>0)while(k<all.length&&acc<tot/2)acc+=now(all[k++]);
  const spread=tot>0&&all.slice(0,9).reduce((t,r)=>t+now(r),0)<tot*.4&&all.length>9;      // many small ones: a step called "691 others" would bury the rest
  const sub=spread?`Spread out: it takes ${k} of ${all.length} ${many()} to make up half. These are the biggest`:!k?'':k===1?`${nick(all[0])} alone makes up ${pct(acc/tot,0)}`:`${k} of ${all.length} ${many()} make up ${pct(acc/tot,0)} of it`;
  return{node:card(spread&&!b.title?`Biggest ${many()} by ${m.label.toLowerCase()}`:title,sub,!spread&&k&&k<all.length?[[tone(),k===1?'The biggest':`The top ${k}`],[tone2(),'The rest'],['var(--total)','Total']]:null,box),draw(){
    const N=stepsFor(box)+(spread?2:0),top=all.slice(0,N),rest=all.slice(N),steps=[];let cur=0;
    if(spread)return waterfall(box,title,top.map(r=>({n:nick(r),a:0,b:now(r),r,v:now(r),c:tone()})),v=>fmt(v,m.type,true),false);
    top.forEach((r,i)=>{const v=now(r);steps.push({n:nick(r),a:cur,b:cur+v,r,v,c:i<k?tone():tone2()});cur+=v});
    if(rest.length)steps.push({n:`${rest.length} other${rest.length>1?'s':''}`,a:cur,b:tot,v:tot-cur,c:tone2()});
    steps.push({n:'Total',a:0,b:tot,t:1,c:'var(--total)'});waterfall(box,title,steps,v=>fmt(v,m.type,true))}}}
const BLOCKS={
  bridge(b){                          // from the total before to the total now, one step per item
    if(!M().before)return buildup(b);
    const box=el('div'),m=M(),d=items(ROWS).map(r=>({r,v:now(r)-bef(r)})).filter(x=>Math.abs(x.v)>=.5).sort((p,q)=>Math.abs(q.v)-Math.abs(p.v)),f=v=>(v>0?'+':'')+fmt(v,m.type,true),nm=m.label.toLowerCase(),title=tx(b.title)||`What moved ${nm}`;
    const worst=d.find(x=>x.v<0),best=d.find(x=>x.v>0),sub=[worst?`${nick(worst.r)} took away the most (${f(worst.v)})`:null,best?`${nick(best.r)} added the most (${f(best.v)})`:null].filter(Boolean).join('. ');
    const G=['var(--up)','var(--down)'];if(!upGood(m))G.reverse();
    return{node:card(title,sub?sub+'.':'No change.',[[G[0],'Increase'],[G[1],'Decrease'],['var(--total)','Total']],box),draw(){
      const N=stepsFor(box),top=d.slice(0,N).sort((p,q)=>p.v-q.v),rest=d.slice(N),l=num(m.before,ROWS),e=num(m.now,ROWS),o=rest.reduce((t,x)=>t+x.v,0),c=v=>G[v>=0?0:1];
      const steps=[{n:cap(tx(CFG.before)),a:0,b:l,t:1,c:'var(--total)'}];let cur=l;
      for(const x of top){steps.push({n:nick(x.r),a:cur,b:cur+x.v,r:x.r,v:x.v,c:c(x.v)});cur+=x.v}
      if(rest.length)steps.push({n:`${rest.length} others`,a:cur,b:cur+o,v:o,c:c(o)});
      steps.push({n:cap(tx(CFG.now))||'Now',a:0,b:e,t:1,c:'var(--total)'});waterfall(box,title,steps,f)}}},

  compare(b){                         // now against before (or a part against its whole), one line per item
    if(!M().before)return BLOCKS.part(b);
    const box=el('div'),m=M(),all=[...items(ROWS)].sort((p,q)=>now(q)-now(p)),{rs,more}=topList(all,b.top||12),title=tx(b.title)||`${m.label} by ${one()}`,ahead=all.filter(r=>now(r)>bef(r)).length;
    return{half:true,node:card(title,`${ahead} of ${all.length} ${many()} are above ${tx(CFG.before)}`,[['var(--then)',cap(tx(CFG.before)),1],['var(--now)',cap(tx(CFG.now))||'Now',1]],box,more),draw(){
      const W=box.clientWidth,nm=Math.min(165,W*.3),pr=66,rh=30,H=rs.length*rh+26,v=rs.flatMap(r=>[now(r),bef(r)]),hi=Math.max(...v,1),lo=Math.min(0,...v),x=v=>nm+10+(v-lo)/(hi-lo)*(W-nm-pr-22),s=el('svg',{width:W,height:H,role:'group','aria-label':title});
      gridX(s,ticks(lo,hi,W<480?3:4),x,H,axis);
      rs.forEach((r,i)=>{const cy=i*rh+rh/2,n=now(r),l=bef(r),c=chg(n,l),pc=el('text',{x:W,y:cy+4,'text-anchor':'end',class:'v'},c==null?(n>0?'new':'–'):(c>0?'+':'')+pct(c,Math.abs(c)>=1?0:1));
        if(c!=null&&Math.abs(c)>.0005&&(c>0)!==upGood(m))pc.style.fill='var(--bad)';
        s.append(mark(r,aria(r),tipOf,rowHit(cy,W),nameText(r,cy,nm),el('line',{x1:x(l),x2:x(n),y1:cy,y2:cy,stroke:'var(--then)','stroke-width':3,'stroke-linecap':'round',opacity:.5}),
          el('circle',{cx:x(l),cy,r:4.5,fill:'var(--then)',stroke:'var(--surface)','stroke-width':2}),el('circle',{cx:x(n),cy,r:6.5,fill:'var(--now)',stroke:'var(--surface)','stroke-width':2}),pc))});
      box.replaceChildren(s)}}},

  part(b){
    const box=el('div'),m=M(),of=r=>r[m.whole]||0,q=r=>of(r)>0?now(r)/of(r):null,all=[...items(ROWS)].sort((p,q)=>now(q)-now(p)),{rs,more}=topList(all,b.top||12),whole=tx(m.wholeText),title=tx(b.title)||`${m.label} against ${whole}`,worst=[...rs].sort((x,y)=>(q(y)??-1)-(q(x)??-1))[0];
    return{half:true,node:card(title,worst&&q(worst)!=null?`${nick(worst)} has the highest share: ${part(q(worst))}`:'',[['var(--then)',cap(whole),1],[tone(),m.label,1]],box,more),draw(){
      const W=box.clientWidth,nm=Math.min(190,W*.32),rh=30,H=rs.length*rh+26,v=rs.flatMap(r=>[now(r),of(r)]),hi=Math.max(...v,1),lo=Math.min(0,...v),x=v=>nm+10+(v-lo)/(hi-lo)*(W-nm-78),s=el('svg',{width:W,height:H,role:'group','aria-label':title,'data-flat':flat(rs.map(of))});
      gridX(s,ticks(lo,hi,W<480?3:4),x,H,axis);
      rs.forEach((r,i)=>{const cy=i*rh+rh/2,n=now(r),l=of(r);
        s.append(mark(r,`${aria(r)}, ${pct(q(r))} of ${whole}`,tipOf,rowHit(cy,W),nameText(r,cy,nm),el('line',{x1:x(l),x2:x(n),y1:cy,y2:cy,stroke:'var(--then)','stroke-width':3,'stroke-linecap':'round',opacity:.5}),
          el('circle',{cx:x(l),cy,r:4.5,fill:'var(--then)',stroke:'var(--surface)','stroke-width':2}),el('circle',{cx:x(n),cy,r:6.5,fill:tone(),stroke:'var(--surface)','stroke-width':2}),el('text',{x:W,y:cy+4,'text-anchor':'end',class:'v'},q(r)==null?'–':part(q(r)))))});
      box.replaceChildren(s)}}},

  rank(b){                            // the biggest items
    const box=el('div'),m=M(),all=[...items(ROWS)].sort((p,q)=>now(q)-now(p)),{rs,more}=topList(all,b.top||12),tot=num(m.now,ROWS),title=tx(b.title)||`${m.label} by ${one()}`,t3=all.slice(0,3).reduce((t,r)=>t+now(r),0);
    const sub=all.length>5&&tot>0?`The top 3 make up ${pct(t3/tot,0)} of the total`:`${all.length} ${all.length===1?one():many()}`;
    return{half:true,node:card(title,sub,null,box,more),draw(){
      const W=box.clientWidth,nm=Math.min(190,W*.34),rh=30,H=rs.length*rh,hi=Math.max(...rs.map(now),1),lo=Math.min(0,...rs.map(now)),x=v=>nm+10+(v-lo)/(hi-lo)*(W-nm-84),s=el('svg',{width:W,height:H,role:'group','aria-label':title,'data-flat':flat(rs.map(now))});
      rs.forEach((r,i)=>{const cy=i*rh+rh/2,v=now(r),a=x(Math.min(0,v)),w=Math.max(2,Math.abs(x(v)-x(0)));
        s.append(mark(r,aria(r),r=>[...tipOf(r),['Share of total',tot>0?pct(now(r)/tot):'–']],rowHit(cy,W),nameText(r,cy,nm),el('rect',{x:a,y:cy-8,width:w,height:16,rx:4,fill:v<0?'var(--down)':tone()}),el('text',{class:'v',x:a+w+7,y:cy+4},fmt(v,m.type,true))))});
      box.replaceChildren(s)}}},

  ageing(b){                          // ordered buckets per item, light (newest) to dark (oldest)
    const box=el('div'),B=b.buckets.map(k=>({k:bucket(k),n:tx(k.label)})),old=B.at(-1),t=r=>B.reduce((a,x)=>a+Math.max(0,r[x.k]||0),0),by=b.sort==='total'?t:r=>r[old.k]||0,all=[...items(ROWS)].sort((p,q)=>by(q)-by(p)||t(q)-t(p)),{rs,more}=topList(all,b.top||12),cols=AGE(B.length),share=b.show==='share',ty=CFG.data.main.columns[B[0].k].type,title=tx(b.title)||`Age by ${one()}`,aged=r=>t(r)>0?Math.max(0,r[old.k]||0)/t(r):0,top=[...rs].sort((p,q)=>aged(q)-aged(p))[0];
    return{half:true,node:card(title,(b.sort==='total'?'Largest first. ':'')+(top&&aged(top)>0?`${nick(top)} is the oldest: ${part(aged(top))} in “${old.n}”`:`Nothing in “${old.n}”`),B.map((x,i)=>[cols[i],x.n]),box,more),draw(){
      const W=box.clientWidth,nm=Math.min(230,W*.3),rh=30,H=rs.length*rh+26,hi=share?1:Math.max(...rs.map(t),1),x=v=>nm+10+v/hi*(W-nm-84),s=el('svg',{width:W,height:H,role:'group','aria-label':title,'data-flat':share?null:flat(rs.map(t))});
      gridX(s,share?[0,.25,.5,.75,1]:ticks(0,hi,W<480?3:5),x,H,share?v=>pct(v,0):axis);
      rs.forEach((r,i)=>{const cy=i*rh+rh/2;let a=0;const segs=B.map((c,j)=>{const v=Math.max(0,r[c.k]||0)/(share?t(r)||1:1),w=x(a+v)-x(a),q=el('rect',{x:x(a),y:cy-8,width:Math.max(0,w>3?w-2:w),height:16,rx:w>6?2:0,fill:cols[j]});a+=v;return q});
        s.append(mark(r,`${r._n}: ${B.map(c=>`${c.n} ${fmt(r[c.k]||0,ty,true)}`).join(', ')}`,r=>[...B.map(c=>[c.n,fmt(r[c.k]||0,ty)]),['Total',fmt(t(r),ty)]],rowHit(cy,W),nameText(r,cy,nm),...segs,el('text',{class:'v',x:x(a)+6,y:cy+4},share?part(aged(r)):fmt(t(r),ty,true))))});
      box.replaceChildren(s)}}},

  trend(b){                           // up to four lines over time
    const box=el('div'),T=b.data||'main',D=CFG.data[T],src=T==='main'?ROWS:data[T].rows,link=ITEM&&ITEM.id in D.columns,rows=UI.focus!=null&&link?src.filter(r=>String(r[ITEM.id]??'')===UI.focus):src,xt=D.columns[b.x].type,title=tx(b.title)||'Over time';
    const keys=[...new Set(rows.map(r=>r[b.x]).filter(v=>v!=null))];if(xt!=='text')keys.sort((p,q)=>xt==='date'?p.localeCompare(q):p-q);
    const groups=new Map(keys.map(k=>[k,[]]));for(const r of rows)groups.get(r[b.x])?.push(r);
    const at=(src,rs)=>compile(src)(k=>sum(rs,k)), L=b.lines.map((l,i)=>({n:tx(l.label),c:l.role==='before'?'var(--then)':['var(--now)','#f47230','#00a888','#9887ef'][i%4],v:keys.map(k=>at(l.value,groups.get(k))),ty:l.type||D.columns[l.value]?.type||'number'}));
    const lab=k=>xt==='date'?new Date(+k.slice(0,4),k.slice(5,7)-1,+k.slice(8,10)).toLocaleDateString('en-GB',b.step==='day'?{day:'numeric',month:'short'}:{month:'short',year:'2-digit'}):String(k);
    return{node:card(title,UI.focus!=null&&!link?`Whole selection, not only this ${one()}`:tx(b.subtitle),L.length>1?L.map(l=>[l.c,l.n]):null,box),draw(){
      const W=box.clientWidth,H=PRINT?230:290,pad={t:16,r:18,b:30,l:56},vs=L.flatMap(l=>l.v).filter(v=>v!=null),hi=Math.max(...vs,0)*1.06||1,lo=Math.min(0,...vs),n=keys.length,x=i=>n<2?(pad.l+W-pad.r)/2:pad.l+i/(n-1)*(W-pad.l-pad.r),y=v=>pad.t+(hi-v)/(hi-lo)*(H-pad.t-pad.b);
      const s=el('svg',{width:W,height:H,role:'img',tabindex:0,'aria-label':`${title}: ${L.map(l=>l.n).join(', ')}`});
      gridY(s,ticks(lo,hi),y,pad.l,W-pad.r,t=>L[0].ty==='percent'?pct(t,0):axis(t));
      const each=Math.max(1,Math.ceil(n/Math.max(2,Math.floor((W-pad.l)/74))));
      keys.forEach((k,i)=>{if(i%each===0)s.append(el('text',{x:x(i),y:H-8,'text-anchor':n>1&&i===0?'start':n>1&&i===n-1?'end':'middle'},clip(lab(k),70)))});
      for(const l of[...L].reverse()){let d='',on=false;l.v.forEach((v,i)=>{if(v==null){on=false;return}d+=`${on?'L':'M'}${x(i)} ${y(v)}`;on=true});s.append(el('path',{class:'ln',d,style:`stroke:${l.c}`}));
        const e=l.v.findLastIndex(v=>v!=null);if(e>=0)s.append(el('circle',{cx:x(e),cy:y(l.v[e]),r:4.5,fill:l.c,stroke:'var(--surface)','stroke-width':2}))}
      const cross=el('line',{class:'cross',y1:pad.t,y2:H-pad.b,x1:0,x2:0,visibility:'hidden'});s.append(cross);let cur=n-1;
      const show=(i,cx,cy)=>{cur=i;cross.setAttribute('x1',x(i));cross.setAttribute('x2',x(i));cross.setAttribute('visibility','visible');tipAt(lab(keys[i]),L.map(l=>[l.n,fmt(l.v[i],l.ty)]),cx,cy)},hide=()=>{cross.setAttribute('visibility','hidden');hideTip()},lim=i=>Math.max(0,Math.min(n-1,i));
      if(n){s.addEventListener('pointermove',e=>show(lim(Math.round((e.clientX-s.getBoundingClientRect().left-pad.l)/(W-pad.l-pad.r)*(n-1))),e.clientX,e.clientY));s.addEventListener('pointerleave',hide);s.addEventListener('blur',hide);
        s.addEventListener('keydown',e=>{const d=e.key==='ArrowRight'?1:e.key==='ArrowLeft'?-1:0;if(d){e.preventDefault();const i=lim(cur+d),r=s.getBoundingClientRect();show(i,r.left+x(i),r.top+40)}})}
      box.replaceChildren(s)}}},

  scatter(b){                         // two rates against each other, bubble = amount
    const each=o=>Object.fromEntries(Object.entries(o).map(([k,v])=>[k,own(v)]));b={...each(b),x:each(b.x),y:each(b.y)};
    const box=el('div'),note=el('p',{class:'note'}),X=r=>calcRow(b.x.value,r),Y=r=>calcRow(b.y.value,r),Z=r=>calcRow(b.size,r),all=items(ROWS),fit=all.filter(r=>X(r)!=null&&Y(r)!=null&&Z(r)>0).sort((p,q)=>Z(q)-Z(p)),px=b.x.type==='percent',py=b.y.type==='percent',rs=fit.slice(0,100);
    const fx=v=>px?(v>0&&/\bchange\b/.test(b.x.value)?'+':'')+pct(v,0):axis(v),fy=v=>py?pct(v,0):axis(v),xl=tx(b.x.label),yl=tx(b.y.label),zl=tx(b.sizeLabel)||'amount',mean=py&&b.y.goodWhen==='down'?calc(b.y.value,ROWS):null;
    return{half:true,node:card(tx(b.title)||`${yl} against ${xl.toLowerCase()}`,`Each bubble is ${an(one())}. Height: ${yl.toLowerCase()}`+(b.size===b.x.value?'':`. Size: ${zl.toLowerCase()}`),mean==null?null:[['var(--hot)','Above overall',1],['var(--now)','Below',1]],box,note),draw(){
      const W=box.clientWidth,H=414,pad={t:14,r:24,b:44,l:50},cl=(v,a,c)=>Math.min(c,Math.max(a,v)),max=Math.max(...rs.map(Z),1);
      const range=(f,p)=>{const v=rs.map(f),lo=Math.min(0,...v),hi=Math.max(0,...v);return p?[lo<0?Math.max(-1,Math.floor(lo*4)/4):0,Math.max(.25,Math.min(1,Math.ceil(hi*4)/4))]:[lo,hi*1.05||1]};
      const log=!px&&!!flat(rs.map(X))&&rs.every(r=>X(r)>0),L10=v=>Math.log10(Math.max(v,1)),big=Math.max(...rs.map(X)),small=Math.min(...rs.map(X));      // one giant: steps of ten, so the others don't pile up at the edge
      const[x0,x1]=log?[10**Math.floor(L10(Math.max(small,big/1e6))),big*1.6]:range(X,px),[y0,y1]=range(Y,py),sx=log?L10:v=>v,x=v=>pad.l+(sx(cl(v,x0,x1))-sx(x0))/(sx(x1)-sx(x0))*(W-pad.l-pad.r),y=v=>H-pad.b-(cl(v,y0,y1)-y0)/(y1-y0)*(H-pad.t-pad.b),s=el('svg',{width:W,height:H,role:'group','aria-label':`${yl} against ${xl}`});
      gridY(s,ticks(y0,y1,4),y,pad.l,W-pad.r,fy);const tens=[];if(log)for(let t=x0;t<=x1;t*=10)tens.push(t);const skip=Math.ceil(tens.length/(W<480?4:7));
      for(const t of log?tens.filter((t,i)=>i%skip===0):ticks(x0,x1,W<480?3:4))s.append(log?el('line',{class:'grid',x1:x(t),x2:x(t),y1:pad.t,y2:H-pad.b}):'',el('text',{x:x(t),y:H-pad.b+18,'text-anchor':'middle'},fx(t)));
      if(x0<0)s.append(el('line',{class:'grid',style:'stroke:var(--then)',x1:x(0),x2:x(0),y1:pad.t,y2:H-pad.b}));s.append(el('text',{x:(pad.l+W-pad.r)/2,y:H-6,'text-anchor':'middle'},log?`${xl} (each line is ${10**skip} times more)`:xl));
      const placed=[],pts=rs.map(r=>({r,cx:x(X(r)),cy:y(Y(r)),rad:4+22*Math.min(1,Math.sqrt(30/rs.length))*Math.sqrt(Z(r)/max)})),avg=py?calc(b.y.value,ROWS):null,f=UI.focus;
      if(avg!=null){s.append(el('line',{class:'ref',x1:pad.l,x2:W-pad.r,y1:y(avg),y2:y(avg)}));placed.push([pad.l,y(avg)-1,W,y(avg)+1])}
      for(const p of[...pts.filter(p=>p.r._id!==f),...pts.filter(p=>p.r._id===f)])s.append(mark(p.r,`${p.r._n}: ${xl} ${fx(X(p.r))}, ${yl} ${fy(Y(p.r))}`,r=>[[xl,fmt(X(r),b.x.type)],[yl,fmt(Y(r),b.y.type)],[cap(zl),full(Z(r))]],
        el('circle',{class:'hit',cx:p.cx,cy:p.cy,r:Math.max(12,p.rad+2)}),el('circle',{cx:p.cx,cy:p.cy,r:p.rad,fill:mean!=null&&Y(p.r)>mean?'var(--hot)':'var(--now)','fill-opacity':.62,stroke:'var(--surface)','stroke-width':2})));
      if(avg!=null){const t=`Overall ${pct(avg)}`,w=t.length*6.6,yy=y(avg),R=W-pad.r-w,hits=([a,d])=>pts.filter(p=>p.cx+p.rad>a&&p.cx-p.rad<a+w&&p.cy+p.rad>yy+d-13&&p.cy-p.rad<yy+d+4).length,[a,d]=[[R,-7],[pad.l+4,-7],[R,17],[pad.l+4,17],[(pad.l+R)/2,-7],[(pad.l+R)/2,17]].map(o=>[hits(o),o]).sort((p,q)=>p[0]-q[0])[0][1];
        s.append(el('text',{x:a,y:yy+d,style:'fill:var(--ink);stroke:var(--surface);stroke-width:4px;paint-order:stroke;pointer-events:none'},t));placed.push([a,yy+d-13,a+w,yy+d+4])}
      for(const p of f!=null?pts.filter(p=>p.r._id===f):pts.slice(0,9)){const n=clip(nick(p.r),170),w=n.length*6.6;
        for(const[lx,ly]of[[p.cx+p.rad+5,p.cy+4],[p.cx-p.rad-5-w,p.cy+4],[Math.min(p.cx-w/2,W-w),p.cy-p.rad-6],[Math.min(p.cx-w/2,W-w),p.cy+p.rad+15]]){const q=[lx,ly-12,lx+w,ly+4];
          if(q[0]<pad.l||q[2]>W||q[1]<0||q[3]>H-pad.b||placed.some(o=>q[0]<o[2]&&q[2]>o[0]&&q[1]<o[3]&&q[3]>o[1])||(f==null&&pts.some(o=>o!==p&&o.cx+o.rad>q[0]&&o.cx-o.rad<q[2]&&o.cy+o.rad>q[1]&&o.cy-o.rad<q[3])))continue;
          placed.push(q);s.append(el('text',{x:lx,y:ly,style:'fill:var(--ink);pointer-events:none'},n));break}}
      box.replaceChildren(s);const off=rs.filter(r=>X(r)>x1||X(r)<x0||Y(r)>y1||Y(r)<y0).length,miss=all.length-fit.length;
      note.textContent=[fit.length>rs.length?`The ${rs.length} largest of ${fit.length}`:null,off?`${off} shown at the edge because ${off>1?'they fall':'it falls'} outside the scale`:null,miss?`${miss} ${miss>1?many():one()} left out: ${all.every(r=>fit.includes(r)||!(Z(r)>0))?`no ${zl.toLowerCase()}`:`not enough figures to place ${miss>1?'them':'it'}`}`:null].filter(Boolean).join('. ')}}},

  table(){
    const t=el('table',{id:'tbl'}),scroll=el('div',{class:'scroll'},t),more=el('button',{class:'more',type:'button',onclick(){UI.page++;fillTable(t,more)}}),groups=el('span',{class:'tools'}),G=TABLE.groups.map((g,i)=>({g,i})).filter(({g})=>hasData(g));
    const draw=()=>{groups.replaceChildren(...(G.length<2?[]:G.map(({g,i})=>el('button',{class:'tog',type:'button','aria-pressed':String(UI.open.has(i)),onclick(){UI.open.has(i)?UI.open.delete(i):UI.open.add(i);draw()}},tx(g.label)))));const at=scroll.scrollTop;fillTable(t,more);scroll.scrollTop=at};
    const q=el('input',{type:'search',id:'q',value:UI.q,placeholder:`Find ${an(one())}`,'aria-label':`Find ${an(one())}`,oninput(){UI.q=this.value;UI.page=1;fillTable(t,more)}});
    const node=card(tx(TABLE.title)||`All ${many()}`,ITEM&&!PRINT?'Select a row to focus the whole page on it':null,null,scroll,more);node.classList.add('tbl');
    node.querySelector('header').append(el('div',{class:'tools'},groups,q,el('button',{class:'tog',type:'button',id:'csv',onclick:saveCsv},'Save as CSV')));return{node,draw}}};

// ---------------------------------------------------------------- table
const cellOf=(c,r)=>c.calc?calcRow(c.calc,r):r[c.value], isText=c=>c.type==='text'||c.type==='date';
const hasData=g=>g.columns.some(c=>isText(c)||ROWS.some(r=>r[c.value]!=null))||g.columns.every(c=>c.calc);
const openGroups=()=>TABLE.groups.filter((g,i)=>UI.open.has(i)&&hasData(g));
const totalOf=c=>isText(c)||c.total===false?null:c.calc?calc(c.calc,c.only?ROWS.filter(r=>r[c.only]!=null):ROWS):c.type==='percent'?null:sum(ROWS,c.value);
function sorted(){
  const q=UI.q.trim().toLowerCase(),T=TABLE.groups.flatMap(g=>g.columns).filter(isText),rs=q?ROWS.filter(r=>(r._id+' '+r._n+' '+T.map(c=>cellOf(c,r)??'').join(' ')).toLowerCase().includes(q)):[...ROWS],[k,d]=UI.sort||[null,-1],m=M();
  if(k==null)return ITEM?rs.sort((a,b)=>(b[m.now]??-Infinity)-(a[m.now]??-Infinity)):rs;
  const f=k==='_n'?r=>r._n:r=>cellOf(k,r);return rs.sort((a,b)=>{const x=f(a),y=f(b);return x==null?(y==null?0:1):y==null?-1:typeof x==='string'?d*x.localeCompare(y):d*(x-y)})}
function fillTable(t,more){
  const G=openGroups(),cols=G.flatMap(g=>g.columns.map((c,i)=>({c,first:!i}))),all=sorted(),rows=all.slice(0,PRINT?1000:UI.page*300),m=M(),cls=(...a)=>a.filter(Boolean).join(' ')||null;
  const on=k=>UI.sort?UI.sort[0]===k:ITEM&&k!=='_n'&&k.value===m.now,dir=()=>UI.sort?UI.sort[1]:-1;
  const hd=(k,n,first,text)=>el('th',{class:cls(first&&'gs',text&&'t'),scope:'col','aria-sort':on(k)?(dir()<0?'descending':'ascending'):null},el('button',{type:'button',onclick(){UI.sort=[k,on(k)?-dir():text?1:-1];fillTable(t,more)}},n+(on(k)?(dir()<0?' ↓':' ↑'):'')));
  const cell=(c,v,first,total)=>{const neg=typeof v==='number'&&v<0,chart=c.bar&&!total,td=el('td',{class:cls(first&&'gs',isText(c)&&'t',neg&&'neg',v==null&&'nil',chart&&'pc'),title:c.type==='text'&&v?v:null},total&&v==null?'':fmt(v,c.type));
    if(chart&&v!=null&&!/\bchange\b/.test(c.calc||''))td.append(el('i',{style:`background:${tone()};left:14px;width:${Math.max(0,Math.min(1,v))*82}px`}));
    else if(chart&&v!=null){const w=Math.min(1,Math.abs(v))*42;td.append(el('i',{style:`background:var(--${neg?'down':'up'});width:${w}px;right:${neg?51:51-w}px`}))}return td};
  t.replaceChildren(el('thead',{},el('tr',{},ITEM?el('th',{}):null,...G.map(g=>el('th',{class:'gs',colspan:g.columns.length},tx(g.label)))),el('tr',{},ITEM?hd('_n',cap(one()),false,true):null,...cols.map(({c,first})=>hd(c,tx(c.label),first,isText(c))))),
    el('tbody',{},...rows.map(r=>el('tr',{class:UI.focus!=null&&UI.focus===r._id?'on':null,tabindex:ITEM?0:null,onclick:()=>setFocus(r._id),onkeydown(e){if(e.key==='Enter')setFocus(r._id)}},
      ITEM?el('td',{title:r._n},codeOf(r)?el('small',{},codeOf(r)):null,r._n):null,...cols.map(({c,first})=>cell(c,cellOf(c,r),first))))),
    el('tfoot',{},el('tr',{},ITEM?el('td',{},'Total'+(UI.q?` (all ${many()})`:'')):null,...cols.map(({c,first},i)=>{const v=totalOf(c);return!ITEM&&!i&&v==null?el('td',{},'Total'):cell(c,v,first,true)}))));
  more.hidden=rows.length>=all.length;more.textContent=`Show more (${full(all.length-rows.length)} left)`}
function saveCsv(){
  const cols=openGroups().flatMap(g=>g.columns.map(c=>({c,n:`${tx(g.label)} ${tx(c.label)}`.trim()}))),Q=s=>`"${String(s).replace(/^([=+@-])/,"'$1").replace(/"/g,'""')}"`,n=(c,v)=>v==null?'':isText(c)?Q(c.type==='date'?String(v).slice(0,10):v):+v.toFixed(4);
  const out=[[...(ITEM?['Code',cap(one())]:[]),...cols.map(c=>c.n)].map(Q).join(','),...sorted().map(r=>[...(ITEM?[Q(r._id),Q(r._n)]:[]),...cols.map(({c})=>n(c,cellOf(c,r)))].join(',')),
    [...(ITEM?['""',Q(`Total, all ${many()}`)]:[]),...cols.map(({c})=>n(c,totalOf(c)))].join(',')];
  const a=el('a',{href:URL.createObjectURL(new Blob(['﻿'+out.join('\r\n')],{type:'text/csv'})),download:`${CFG.title}.csv`});a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000)}

// ---------------------------------------------------------------- the page
function render(){
  hero();tiles();const old=document.querySelector('.scroll'),at=old?.scrollTop||0,side=old?.scrollLeft||0;
  const bs=CFG.blocks.filter(b=>b.type!=='compare'||M().before||M().whole).map(b=>BLOCKS[b.type](b)),out=[];
  for(let i=0;i<bs.length;i++){if(bs[i].half&&bs[i+1]?.half){out.push(el('div',{class:'two'},bs[i].node,bs[i+1].node));i++}else out.push(bs[i].node)}
  $('blocks').replaceChildren(...out);bs.forEach(b=>b.draw());const sc=document.querySelector('.scroll');sc.scrollTop=at;sc.scrollLeft=side;
  // the page adds its own rows up again and compares with the report's totals
  const bad=[],okd=[];for(const[n,t]of Object.entries(data))for(const[k,v]of Object.entries(t.totals)){const s=sum(t.rows,k)??0;(Math.abs(s-v)>Math.max(1,Math.abs(v)*1e-7)?bad:okd).push(n==='main'?k:`${n}.${k}`)}
  REP.checked=okd;REP.mismatch=bad;
  $('notes').textContent=tx(CFG.notes);$('fL').textContent=`Live from the report server, ${CTX.at.toLocaleString('en-GB',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})}, in ${CTX.secs.toFixed(1)}s.`;
  $('fR').replaceChildren(bad.length?el('span',{class:'bad'},'⚠ Totals differ from the report’s own totals'):okd.length?el('span',{class:'good'},'✓ Totals match the report’s own totals'):'')}
function theme(t){document.documentElement.dataset.theme=t;$('bTheme').textContent=t==='dark'?'Light':'Dark'}
theme(store.get('html-report-theme')||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light'));
$('bTheme').onclick=()=>{theme(document.documentElement.dataset.theme==='dark'?'light':'dark');store.set('html-report-theme',document.documentElement.dataset.theme)};
$('bPrint').onclick=()=>print();$('chip').onclick=()=>setFocus(UI.focus);
addEventListener('keydown',e=>{if(e.key==='Escape'){if(document.querySelector('.pop'))closePops();else if(UI.focus!=null)setFocus(UI.focus)}});
addEventListener('scroll',hideTip,{passive:true});
let was='';
addEventListener('beforeprint',()=>{if(!data)return;was=document.documentElement.dataset.theme;theme('light');$('main').style.width='1060px';PRINT=true;render()});
addEventListener('afterprint',()=>{if(!data)return;theme(was);$('main').style.width='';PRINT=false;render()});
let rz,lastW=0;
new ResizeObserver(()=>{clearTimeout(rz);rz=setTimeout(()=>{const w=$('main').clientWidth;if(data&&ROWS.length&&w&&w!==lastW){lastW=w;render()}},80)}).observe($('main'));
// Layout check used by the platform before a person sees the page: cut-off or overlapping chart texts, sideways scrolling
window.__audit=()=>{
  const o=[],main=document.querySelector('main').innerText;if(document.documentElement.scrollWidth>innerWidth+1)o.push(`the page is ${document.documentElement.scrollWidth-innerWidth}px wider than the window`);
  for(const s of document.querySelectorAll('main svg')){
    const b=s.getBoundingClientRect(),n=(s.getAttribute('aria-label')||'chart').slice(0,60),ts=[...s.querySelectorAll('text')].map(t=>({t:t.textContent,r:t.getBoundingClientRect()})).filter(x=>x.r.width);
    for(const x of ts)if(x.r.left<b.left-4||x.r.right>b.right+4)o.push(`"${x.t}" is cut off in "${n}"`);
    for(let i=0;i<ts.length;i++)for(let j=i+1;j<ts.length;j++){const p=ts[i].r,q=ts[j].r,w=Math.min(p.right,q.right)-Math.max(p.left,q.left),h=Math.min(p.bottom,q.bottom)-Math.max(p.top,q.top);if(w>3&&h>6)o.push(`"${ts[i].t}" overlaps "${ts[j].t}" in "${n}"`)}}
  for(const s of document.querySelectorAll('svg[data-flat]'))o.push(`"${s.getAttribute('aria-label')}": one bar is so big that the others can't be read. Use "show": "share" (ageing), another figure, or leave this chart out`);
  const hole=main.match(/.{0,30}(\{\w+(:\w+)?\}|undefined|\bNaN\b).{0,20}/);if(hole)o.push(`a text was not filled in: ${hole[0]}`);
  return o.slice(0,20)};

readHash();
if(await params()){if(ready())run();else ask()}
