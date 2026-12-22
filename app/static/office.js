/* The office on the dashboard: shows what /office/state reports. */
(()=>{ const room=document.getElementById('room'); if(!room) return;
  const $=id=>document.getElementById(id), set=(e,a,v)=>e.setAttribute(a,v), at=(e,x,y)=>set(e,'transform',`translate(${x} ${y})`);
  const desks=[...room.querySelectorAll('.st')].map(el=>{ const q=s=>el.querySelector(s), qa=s=>[...el.querySelectorAll(s)];
    return {el,id:+el.dataset.id,kind:el.dataset.kind,x:+el.dataset.x,y:+el.dataset.y,state:'',text:'',f:0,act:q('.act'),bub:q('.bub'),hl:q('.hl'),hr:q('.hr'),
      lens:q('.lens'),fo:qa('.fo'),ln:qa('.ln'),cur:q('.cur'),bar:qa('.bar'),ptr:q('.ptr'),ck:qa('.ck'),gl:q('.gl'),gd:q('.gd'),kc:q('.kc')} });
  const by=Object.fromEntries(desks.map(d=>[d.id,d])), PTS=[[16,70],[36,52],[56,60],[76,38],[96,46],[116,24],[134,18]];
  const DRAW={
    scout(s,f){ const n=f%64,i=n>>3,t=Math.min(1,(n%8)/4),c=j=>[25+(j%4)*33,28+(j>3?36:0)],a=c((i+7)%8),b=c(i); at(s.lens,a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t);
      if(n%4===0) s.fo.forEach((e,j)=>set(e,'fill',j===i&&n%8>=4?'#5b9dff':'#4b6796')) },
    typing(s,f){ let n=(f%76)*8; s.ln.forEach(e=>{ const w=+e.dataset.w,v=Math.max(0,Math.min(w,n)); if(e._v!==v){ e._v=v; set(e,'width',v) }
      if(n>0) at(s.cur,+e.dataset.x+v+2,+e.getAttribute('y')-2); n-=w }); set(s.cur,'opacity',f%6<4?1:0) },
    designer(s,f){ const n=f%60, h=i=>+s.bar[i].dataset.h*Math.max(.08,Math.min(1,(n-i*8)/7)), k=Math.min(4,n>>3);
      s.bar.forEach((e,i)=>{ const v=h(i); if(e._v!==v){ e._v=v; set(e,'height',v); set(e,'y',83-v) } }); at(s.ptr,28+k*25,80-h(k)) },
    tester(s,f){ const n=(f%56)>>3; if(s.n!==n){ s.n=n; s.ck.forEach((e,i)=>set(e,'opacity',i<n?1:0)) } },
    analyst(s,f){ const t=Math.min(6,(f%58)/7),i=Math.floor(t),a=PTS[i],b=PTS[Math.min(6,i+1)],p=[a[0]+(b[0]-a[0])*(t-i),a[1]+(b[1]-a[1])*(t-i)];
      set(s.gl,'points',[...PTS.slice(0,i+1),p].join(' ')); at(s.gd,...p) },
    manager(s,f){ const n=f%48,t=n<10?0:n<16?(n-10)/6:n<32?1:n<38?1+(n-32)/6:2; at(s.kc,13+t*46,60) } };
  let timer=null;
  const tick=()=>{ for(const s of desks) if(s.state==='working'){ const f=s.f++, typing=f%26<19; DRAW[s.kind](s,f);
    set(s.hl,'cy',typing&&f%2?178.5:182); set(s.hr,'cy',typing&&f%2===0?178.5:182) } };
  const clock=()=>{ const need=People.live()&&desks.some(s=>s.state==='working');
    if(need&&!timer) timer=setInterval(tick,200); if(!need&&timer){ clearInterval(timer); timer=null } };
  const show=(s,state,text)=>{ if(s.text!==text){ s.text=text; s.act.textContent=text; set(s.el,'aria-label',s.el.dataset.name+': '+text) }
    if(s.state===state) return; s.state=state; s.f=0; s.el.classList.remove('idle','queued','working','done','error','on');
    s.el.classList.add(state); if(!['idle','queued'].includes(state)) s.el.classList.add('on');
    set(s.hl,'cy',182); set(s.hr,'cy',182); if(state==='working') DRAW[s.kind](s,People.live()?0:45) };
  const say=(s,t)=>{ const x=s.bub.querySelector('text'), r=s.bub.querySelector('rect'); x.textContent=t; const w=x.getComputedTextLength()+24, l=Math.max(6,106-w/2);
    set(r,'width',w); set(r,'x',l); set(x,'x',l+12); s.bub.classList.add('show'); clearTimeout(s.bt); s.bt=setTimeout(()=>s.bub.classList.remove('show'),3000) };
  const spot=id=>by[id]?[by[id].x+170,by[id].y+176]:[486,+room.dataset.yours-22];
  async function pass(a,b){ if(!People.live()) return; const p=$('paper').cloneNode(true), [x1,y1]=spot(a), [x2,y2]=spot(b); p.removeAttribute('id'); room.append(p);
    const T=(x,y,r)=>({transform:`translate(${x}px,${y}px) rotate(${r}deg)`});
    try{ await p.animate([T(x1,y1,0),T((x1+x2)/2,Math.min(y1,y2)-46,10),T(x2,y2,0)],{duration:850,easing:'ease-in-out'}).finished }catch(e){} p.remove() }
  const seen=new Set(); let first=true, was='', line=Promise.resolve();
  const known=m=>(m.from===0||by[m.from])&&(m.to===0||by[m.to]);
  function apply(d){ const fresh=d.moves.filter(m=>!seen.has(m.id)); fresh.forEach(m=>seen.add(m.id));
    for(const [id,s] of Object.entries(d.desks)) if(by[id]) show(by[id],s.state,s.text);
    const card=$('deskcard'); card.classList.toggle('show',!!d.card); card.querySelector('text').textContent=d.card;
    // papers fly only for handovers that happened while the page was open, one after another
    if(!first) fresh.filter(known).slice(-6).forEach(m=>{ line=line.then(()=>pass(m.from,m.to)).then(()=>{
      if(m.id[0]==='m') say(by[m.to],'On it!'); else if(m.id[0]==='r') say(by[m.from],by[m.from].state==='error'?'Look at this':'Done!');
      else if(m.id[0]==='a') say(by[m.from],'Ready for you') }) });
    const now=JSON.stringify([d.waiting,d.desks]); if(!first&&(fresh.length||now!==was)) document.body.dispatchEvent(new Event('office-changed')); was=now;
    first=false; clock() }
  let busy=false;
  async function poll(){ if(busy||document.hidden) return; busy=true;
    try{ const r=await fetch('/office/state',{headers:{Accept:'application/json'}}); if(r.ok&&!r.redirected) apply(await r.json()) }catch(e){} busy=false }
  setInterval(poll,3000); document.addEventListener('visibilitychange',poll); poll();
  (function time(){ const d=new Date(), m=d.getMinutes(); set($('mm'),'transform',`rotate(${m*6} 730 52)`); set($('hh'),'transform',`rotate(${d.getHours()%12*30+m/2} 730 52)`);
    setTimeout(time,60000-d%60000) })();
  People.watch(o=>{ room.classList.toggle('calm',!o); clock() });
})();
