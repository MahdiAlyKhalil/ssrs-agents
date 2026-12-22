/* The team's movement. Kept cheap for a server without a graphics card and for remote desktop: one slow clock,
   only for people who are working; nothing runs while the tab is hidden or movement is switched off. */
const People=(()=>{
  let on=true; try{ on=localStorage.getItem('marcusStill')!=='1' }catch(e){}
  if(matchMedia('(prefers-reduced-motion:reduce)').matches) on=false;
  const subs=[], live=()=>on&&!document.hidden, tell=()=>subs.forEach(f=>f(on));
  document.addEventListener('visibilitychange',tell);
  // now and then someone blinks or looks around, and the manager beside the chat breathes
  (function life(){ setTimeout(()=>{ if(live()){ const all=document.querySelectorAll('.face'), f=all[Math.random()*all.length|0];
      if(f){ const look=f.classList.contains('idle')&&Math.random()<.35, c=look?(Math.random()<.5?'away-l':'away-r'):'blink';
        f.classList.add(c); setTimeout(()=>f.classList.remove(c),look?1500:140) } } life() },700+Math.random()*900) })();
  (function breathe(){ setTimeout(()=>{ const b=document.querySelector('.mk-body'); if(b&&live()) b.classList.toggle('in'); breathe() },2400) })();
  let beat=0; setInterval(()=>{ if(!live()) return; beat=(beat+1)%4;
    document.querySelectorAll('.dots,.thoughts').forEach(g=>{ for(let i=0;i<g.children.length;i++) g.children[i].classList.toggle('lit',i===beat) }) },400);
  return { live, on:()=>on, watch:f=>{ subs.push(f); f(on) },
    toggle(){ on=!on; try{ localStorage.setItem('marcusStill',on?'0':'1') }catch(e){} tell() },
    button(b){ if(!b) return; b.onclick=()=>People.toggle(); subs.push(o=>b.textContent=o?'Turn movement off':'Turn movement on'); b.textContent=on?'Turn movement off':'Turn movement on' } };
})();
