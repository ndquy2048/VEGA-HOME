/* One viewport backdrop and one modal/idle owner.
 * Modules retain their content and commands. Surface owns visual handoff.
 * A transition can hand ownership to another modal without removing the blur.
 */
export function installVegaSurface(panel) {
  if (panel._surface) return panel._surface;
  const root=panel.shadowRoot;
  const backdrop=document.createElement('div');
  backdrop.className='vega-modal-backdrop';
  backdrop.hidden=true;
  backdrop.setAttribute('aria-hidden','true');
  root.append(backdrop);
  const active=new Map(), transient=new Map();
  const POPUP_IDLE_MS=60_000;
  let idleTimer=null, idleEpoch=0;
  function hasPopup(){return active.size>0||transient.size>0||!backdrop.hidden;}
  function armPopupIdle(delay=POPUP_IDLE_MS){
    clearTimeout(idleTimer);const generation=++idleEpoch;
    if(disposed||(!active.size&&!transient.size))return;
    idleTimer=setTimeout(()=>{
      if(disposed||generation!==idleEpoch)return;
      // One inactivity deadline for the entire stack. Closing a parent also
      // dismisses its nested pickers; a save in flight is allowed to finish.
      for(const [id,item] of [...transient].reverse())if(transient.get(id)===item)item.dismiss?.();
      for(const [id,item] of [...active].reverse())if(active.get(id)===item&&(!item.canDismiss||item.canDismiss()))item.dismiss?.();
      // If a save is still running, check again without granting a new minute.
      armPopupIdle(1000);
    },delay);
  }
  function activity(event){
    if(!active.size&&!transient.size)return;
    if(event.type==='pointermove'&&!event.buttons&&event.pointerType!=='touch')return;
    armPopupIdle();
  }
  const activityEvents=['pointerdown','pointermove','pointerup','pointercancel','touchstart','touchmove','touchend','click','keydown','input','change','wheel'];
  for(const type of activityEvents)root.addEventListener(type,activity,{capture:true,passive:true});
  function track(id,dismiss){
    if(disposed)return;
    transient.set(id,{dismiss});armPopupIdle();
    // The music browser owns its lock/home transition independently.
    if(!panel._musicPage?.isOpen?.())panel._screensaver?.suspend?.();
  }
  function untrack(id){
    if(!transient.delete(id))return;
    if(!active.size&&!transient.size){clearTimeout(idleTimer);++idleEpoch;}
    syncIdle(false);
  }
  // Readiness belongs to the same host as the geometry. A stylesheet may
  // load after the JS module; two RAFs are not a load signal.
  const sheets=new Map();
  const inlineReady=name=>!!root.querySelector(`style[data-vega-stylesheet="${name}"]`);
  const findSheet=name=>[...root.querySelectorAll('link[rel="stylesheet"]')].find(link=>link.getAttribute('href')?.split('?')[0].endsWith('/'+name));
  function registerStylesheet(name,href=null){
    const prior=sheets.get(name);
    let link=findSheet(name);
    if(inlineReady(name)||link?.sheet)return {link,ready:true,promise:Promise.resolve()};
    if(prior&&!prior.failed)return prior;
    const create=!link||prior?.failed;
    if(create){const url=href||link?.getAttribute('href');
      if(!url)return {link:null,failed:true,promise:Promise.resolve(false)};
      const replacement=document.createElement('link');replacement.rel='stylesheet';replacement.href=url;
      const old=link;link=replacement;
      if(old)link._replaceVega=old;
    }
    const record={link,ready:false,failed:false,promise:null,cancel:null};sheets.set(name,record);
    record.promise=new Promise(resolve=>{
      let timer,finished=false;
      const finish=ok=>{if(finished)return;finished=true;clearTimeout(timer);link.removeEventListener('load',loaded);link.removeEventListener('error',failed);record.ready=ok;record.failed=!ok;resolve(ok);};
      const loaded=()=>finish(true),failed=()=>finish(false);
      record.cancel=failed;
      link.addEventListener('load',loaded,{once:true});link.addEventListener('error',failed,{once:true});
      timer=setTimeout(failed,8000);
      if(create){const old=link._replaceVega;delete link._replaceVega;if(old?.isConnected)old.replaceWith(link);else root.append(link);}
      if(link.sheet)loaded();
    });
    return record;
  }
  function awaitStyles(name,href){
    const names=['vega-style.css','vega-v41.css','vega-setup.css',name];
    const records=names.filter(n=>!inlineReady(n)).map(n=>registerStylesheet(n,n===name?href:null));
    if(records.every(r=>r.ready))return null;
    return Promise.all(records.map(r=>r.ready?true:r.promise)).then(values=>values.every(Boolean));
  }
  function releaseStylesheet(name){const record=sheets.get(name);record?.cancel?.();sheets.delete(name);findSheet(name)?.remove();}
  const reduce=()=>window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  function viewportState(){
    const viewport=window.visualViewport;
    return [window.innerWidth,window.innerHeight,window.devicePixelRatio,window.screen?.orientation?.angle??window.orientation,
      viewport?.width,viewport?.height,viewport?.offsetLeft,viewport?.offsetTop,viewport?.scale].join(',');
  }
  let epoch=0, disposed=false, focusAfterClose=null, profile=null, motion=null;
  const app=()=>root.querySelector('.app');
  // The wallpaper is a real, independently filtered plane. No filtered card,
  // rotating fan, text, or camera is a descendant of this plane.
  function wallpaper(){
    const home=app();if(!home)return null;
    let plane=home.querySelector(':scope > .vega-wallpaper-plane');
    if(!plane){plane=document.createElement('div');plane.className='vega-wallpaper-plane';plane.setAttribute('aria-hidden','true');home.prepend(plane);}
    return plane;
  }
  // Persistent, opaque wallpaper cover. Keep its blur radius fixed while
  // visible; fading this layer does not change the backdrop root of any tile.
  function wallpaperCover(){
    const home=app();if(!home)return null;
    wallpaper();
    let cover=home.querySelector(':scope > .vega-wallpaper-cover');
    if(!cover){
      cover=document.createElement('div');cover.className='vega-wallpaper-cover';cover.setAttribute('aria-hidden','true');
      const image=document.createElement('div');image.className='vega-wallpaper-blur';cover.append(image);home.append(cover);
    }
    return cover;
  }
  wallpaperCover();
  const pausedHome=new Set();
  const homeLayers=()=>[...(app()?.children||[])].filter(n=>!n.matches('.vega-wallpaper-plane,.vega-wallpaper-cover'));
  function suspendHome(){
    const home=app();if(!home)return;
    // Pause only after the cover has finished hiding Home. Keep visible
    // rotors moving throughout the outward morph, including the lifted card.
    for(const node of [...homeLayers(),...[...leases.values()].map(l=>l.original)]){
      for(const a of node.getAnimations?.({subtree:true})||[]){if(a.playState==='running'){pausedHome.add(a);a.pause();}}
    }
    home.setAttribute('data-dashboard-suspended','');
    for(const lease of leases.values())lease.original.setAttribute('data-morph-original-suspended','');
  }
  function resumeHome(){
    const home=app();
    // Resume while the opaque cover is still in place, before revealing Home.
    home?.removeAttribute('data-dashboard-suspended');
    for(const lease of leases.values())lease.original.removeAttribute('data-morph-original-suspended');
    for(const a of pausedHome)if(a.effect?.target?.isConnected&&a.playState==='paused')try{a.play();}catch(_){}
    pausedHome.clear();
    home?.removeAttribute('data-dashboard-obscured');
  }
  // The cover and tint combine perceptually: a linear opacity versus shape
  // progress hides/reveals the dashboard too early. Offsets below follow
  // eased geometry progress, on the same timeline. Hold a fully opaque cover
  // briefly at the start of a return to allow resumed rotors to advance.
  function wallpaperFrames(from,to,opening){
    const reveal=opening?[[0,0],[.1,.035],[.25,.15],[.5,.39],[.75,.68],[.9,.88],[1,1]]:
      [[0,0],[.10,from>=.999?0:.035],[.25,.10],[.5,.32],[.75,.65],[.9,.86],[1,1]];
    return reveal.map(([offset,p])=>({offset,opacity:from+(to-from)*p}));
  }
  function clearDashboardBlur(){
    const cover=wallpaperCover();if(cover)cover.style.opacity='0';
    app()?.removeAttribute('data-dashboard-obscured');
    backdrop.removeAttribute('data-mode');resumeHome();
  }
  function syncInert(){
    const home=app(),lock=panel._screensaver?.surfaceState?.();
    if(home)home.inert=hasModal()||!!(lock&&lock!=='home');
    const top=[...active.keys()].at(-1);
    for(const [id,item] of active){const overlay=item.presentation?.overlay;if(overlay)overlay.inert=id!==top||!!motion;}
  }
  function syncIdle(updateInert=true){
    if(updateInert)syncInert();
    if(hasPopup()){
      if(!panel._musicPage?.isOpen?.())panel._screensaver?.suspend?.();
    }else if(!panel._musicPage?.isOpen?.()&&!panel._v41?.isResizing?.())panel._screensaver?.resume?.();
    if(updateInert)syncInert();
  }
  function snapshot(node,rect=null){
    if(!node?.isConnected)return null;
    const r=rect||node.getBoundingClientRect(),s=getComputedStyle(node);
    if(!r.width||!r.height)return null;
    return {left:r.left,top:r.top,width:r.width,height:r.height,...readMaterial(s)};
  }
  function readMaterial(s){
    return {borderRadius:s.borderRadius,backgroundColor:s.backgroundColor,backgroundImage:s.backgroundImage,
      backgroundSize:s.backgroundSize,backgroundPosition:s.backgroundPosition,backgroundRepeat:s.backgroundRepeat,
      glass:s.backdropFilter||s.webkitBackdropFilter||'none',border:s.border,boxShadow:s.boxShadow};
  }
  const shapeStyle=({left,top,width,height,borderRadius,boxShadow,border})=>({left:`${left}px`,top:`${top}px`,width:`${width}px`,height:`${height}px`,borderRadius,boxShadow,border});
  function paintMaterial(node,paint){
    Object.assign(node.style,{backgroundColor:paint.backgroundColor,backgroundImage:paint.backgroundImage,
      backgroundSize:paint.backgroundSize,backgroundPosition:paint.backgroundPosition,backgroundRepeat:paint.backgroundRepeat,
      backdropFilter:paint.glass,webkitBackdropFilter:paint.glass});
  }
  // Preserve the full card geometry; clipping is a separate viewport-space
  // window, not a new (and distorted) source rectangle.
  function visibleGeometry(node){
    if(!node?.isConnected||getComputedStyle(node).visibility==='hidden')return null;
    const r=node.getBoundingClientRect();if(!r.width||!r.height)return null;
    const vv=window.visualViewport;
    const v={left:vv?.offsetLeft||0,top:vv?.offsetTop||0};
    v.right=v.left+(vv?.width||innerWidth);v.bottom=v.top+(vv?.height||innerHeight);
    const intersect=(b,x=true,y=true)=>{if(x){v.left=Math.max(v.left,b.left);v.right=Math.min(v.right,b.right);}if(y){v.top=Math.max(v.top,b.top);v.bottom=Math.min(v.bottom,b.bottom);}};
    const parent=n=>n.parentElement||n.getRootNode()?.host||null;
    for(let p=parent(node);p;p=parent(p)){
      const s=getComputedStyle(p),x=/auto|scroll|hidden|clip|overlay/.test(s.overflowX),y=/auto|scroll|hidden|clip|overlay/.test(s.overflowY);
      if(!x&&!y)continue;
      const b=p.getBoundingClientRect(),sx=p.offsetWidth?b.width/p.offsetWidth:1,sy=p.offsetHeight?b.height/p.offsetHeight:1;
      const left=b.left+p.clientLeft*sx,top=b.top+p.clientTop*sy;
      intersect({left,top,right:left+p.clientWidth*sx,bottom:top+p.clientHeight*sy},x,y);
    }
    const visibleRect={left:Math.max(r.left,v.left),top:Math.max(r.top,v.top),right:Math.min(r.right,v.right),bottom:Math.min(r.bottom,v.bottom)};
    if(visibleRect.right<=visibleRect.left||visibleRect.bottom<=visibleRect.top)return null;
    const clip=[r.top<v.top?Math.max(0,v.top):0,r.right>v.right?Math.max(0,innerWidth-v.right):0,r.bottom>v.bottom?Math.max(0,innerHeight-v.bottom):0,r.left<v.left?Math.max(0,v.left):0];
    // A fixed rectangular CSS clip does not create the Backdrop Root that
    // clip-path creates. That distinction preserves the original glass at
    // the first/last frame of a partially visible OFF card.
    return {fullRect:r,visibleRect,clip:clip.some(Boolean)?`rect(${clip[0]}px, ${innerWidth-clip[1]}px, ${innerHeight-clip[2]}px, ${clip[3]}px)`:null};
  }
  const noClip=()=>`rect(0px, ${innerWidth}px, ${innerHeight}px, 0px)`;
  // A lease keeps the ORIGINAL card node alive as the popup's painted shell.
  // Only a layout placeholder remains in Home. The real popup controls retain
  // their DOM/listeners and are painted over the shell, not a cloned dialog.
  const leases=new Map(),glyphOwners=new WeakMap();
  // Only the decorative glyph travels. The actual button/track remains in its
  // original DOM and keeps its event handlers, accessibility and state.
  const glyphIn=slot=>slot?.querySelector('.vega-device-glyph[data-mdi]');
  function glyphMetrics(slot,glyph=glyphIn(slot)){
    if(!slot?.isConnected||!glyph?.isConnected)return null;
    const r=glyph.getBoundingClientRect(),b=slot.getBoundingClientRect(),c=getComputedStyle(glyph),sc=getComputedStyle(slot);
    if(!r.width||!r.height||!b.width||!b.height||sc.display==='none'||sc.visibility==='hidden'||!glyph.dataset.mdi)return null;
    // A rotating square has a larger bounding box, but its center is unchanged.
    const size=Math.min(parseFloat(c.width)||r.width,parseFloat(c.height)||r.height);
    return {x:r.left+r.width/2,y:r.top+r.height/2,size,color:c.color,opacity:Number(sc.opacity),badge:{left:b.left,top:b.top,width:b.width,height:b.height,borderRadius:sc.borderRadius,backgroundColor:sc.backgroundColor}};
  }
  function targetGlyphMetrics(slot){
    if(!slot)return null;
    if(!slot.matches('.ap-binary-thumb'))return glyphMetrics(slot);
    // An already-used binary popup can have a native thumb transition from
    // its previous state. Measure the settled ON/OFF destination, not its
    // track center or an old intermediate transform.
    const value=slot.style.getPropertyValue('transition'),priority=slot.style.getPropertyPriority('transition');
    slot.style.setProperty('transition','none','important');
    const metrics=glyphMetrics(slot);
    value?slot.style.setProperty('transition',value,priority):slot.style.removeProperty('transition');
    return metrics;
  }
  const glyphNode=g=>g?.parentElement?.classList.contains('vega-fan-rotor')?g.parentElement:g;
  function placeholder(node){const el=document.createElement('span');el.className='vega-glyph-slot';el.setAttribute('aria-hidden','true');const c=getComputedStyle(node);Object.assign(el.style,{display:'block',width:c.width,height:c.height,flex:'none',visibility:'hidden'});return el;}
  function moveGlyph(g,parent,before=null,flight=false){
    const rotor=g.node!==g.glyph?g.node:null;
    const spin=rotor?.getAnimations().find(a=>a.animationName==='vega-fan-rotor');
    const phase=spin?.currentTime;
    const timing=spin?.effect?.getTiming();
    if(flight&&spin){rotor.style.setProperty('animation','vega-fan-rotor '+timing.duration+'ms linear infinite');}
    if(!flight&&rotor)rotor.style.removeProperty('animation');
    // Prefer state-preserving moves when available; restore CSS phase on the
    // Safari-compatible insertBefore path as well.
    if(parent.moveBefore&&g.node.isConnected&&parent.isConnected){try{parent.moveBefore(g.node,before);}catch(_){parent.insertBefore(g.node,before);}}else parent.insertBefore(g.node,before);
    if(rotor&&phase!=null){const next=rotor.getAnimations().find(a=>a.animationName==='vega-fan-rotor');if(next)try{next.currentTime=phase;}catch(_){} }
  }
  function badgePaint(slot,hide,g){
    if(!slot)return;
    if(hide){if(!g.paint.has(slot))g.paint.set(slot,[slot.style.getPropertyValue('background-color'),slot.style.getPropertyPriority('background-color'),slot.style.getPropertyValue('transition'),slot.style.getPropertyPriority('transition')]);slot.style.setProperty('transition','none','important');slot.style.setProperty('background-color','transparent','important');}
    else if(g.paint.has(slot)){const [v,p,t,tp]=g.paint.get(slot);v?slot.style.setProperty('background-color',v,p):slot.style.removeProperty('background-color');getComputedStyle(slot).backgroundColor;t?slot.style.setProperty('transition',t,tp):slot.style.removeProperty('transition');g.paint.delete(slot);}
  }
  function setupGlyph(lease,slot,source,from,to){
    const a=glyphIn(source),b=glyphIn(slot),node=glyphNode(a),native=glyphNode(b);
    if(!a||!b||a.dataset.mdi!==b.dataset.mdi||!from||!to||!node||!native||(node===a)!==(native===b))return null;
    const sourceMark=placeholder(node),targetMark=placeholder(native);
    node.before(sourceMark);native.before(targetMark);native.remove();
    const g={glyph:a,node,native,source,slot,sourceMark,targetMark,from,to,paint:new Map(),carrier:null,badge:null,temporary:null};
    lease.glyph=g;glyphOwners.set(slot,lease);panel.pruneFanRotors?.();return g;
  }
  function clearFlight(g){
    if(g.temporary){for(const [n,props] of g.temporary)for(const [key,value,priority] of props)value?n.style.setProperty(key,value,priority):n.style.removeProperty(key);g.temporary=null;}
    g.carrier?.remove();g.badge?.remove();g.clip?.remove();g.carrier=g.badge=g.clip=null;
    for(const slot of [...g.paint.keys()])badgePaint(slot,false,g);
  }
  function releaseGlyph(lease){
    const g=lease?.glyph;if(!g)return;
    lease.glyph=null;glyphOwners.delete(g.slot);
    if(g.sourceMark.parentNode===g.source)moveGlyph(g,g.source,g.sourceMark);
    else g.node.remove();
    if(g.slot.isConnected){if(g.targetMark.parentNode===g.slot)g.slot.insertBefore(g.native,g.targetMark);else g.slot.append(g.native);}
    g.sourceMark.remove();g.targetMark.remove();clearFlight(g);
  }
  function settleGlyph(lease){
    const g=lease?.glyph;if(!g)return;
    if(g.node.parentNode===g.slot){clearFlight(g);return;}
    if(!g.slot.isConnected||!g.targetMark.isConnected){releaseGlyph(lease);return;}
    moveGlyph(g,g.slot,g.targetMark);g.targetMark.remove();clearFlight(g);
    // Keep a non-painting marker at the source. The original icon is now the
    // popup's actual glyph, rather than a separate cross-faded template.
  }
  function ownsGlyph(slot){return !!slot&&glyphOwners.has(slot);}
  function afterMotion(overlay,callback){
    if(motion?.overlay!==overlay||!motion.opening)return false;
    motion.after.set(overlay,callback);return true;
  }
  function prepareGlyphRender(overlay,slot,anchor,mdi=null,checked=null,deferred=null){
    const l=leases.get(overlay),g=l?.glyph;if(!g)return true;
    const toggle=g.slot.closest('.ap-binary-toggle');
    const changed=(anchor!==undefined&&anchor!==l.node)||slot!==g.slot||(mdi&&g.glyph.dataset.mdi!==mdi);
    const power=g.slot.closest('.ap-dimmer-power');
    const thumbChanged=checked!==null&&((toggle&&toggle.getAttribute('aria-checked')!==String(checked))||(power&&power.getAttribute('aria-pressed')!==String(checked)));
    // Geometry-affecting HA updates during the inert opening phase are painted
    // at its handoff. No new animation group or early completion is needed.
    if((changed||thumbChanged)&&anchor===l.node&&deferred&&afterMotion(overlay,deferred))return false;
    if(changed){motion?.finish?.();releaseGlyph(l);}
    return true;
  }
  function refreshGlyph(overlay,slot,anchor,entity){
    const lease=leases.get(overlay);if(motion||!lease||!lease.allowGlyph||lease.glyph||!slot||(anchor!==undefined&&anchor!==lease.node)||(entity&&lease.node.dataset.vegaEntity&&lease.node.dataset.vegaEntity!==entity))return;
    const source=lease.original.querySelector('.symbol[data-device-toggle]');
    const from=glyphMetrics(source),to=targetGlyphMetrics(slot);
    if(!from||!to)return;
    // A view (e.g. color wheel or artwork) may have temporarily had no matching
    // icon. Reclaim a compatible slot once it is shown again, without replaying
    // the opening animation. Recompute the return geometry at close.
    const card=lease.node.getBoundingClientRect(),origin=lease.slot.getBoundingClientRect();
    const dx=origin.left-card.left,dy=origin.top-card.top;
    from.x+=dx;from.y+=dy;from.badge.left+=dx;from.badge.top+=dy;
    if(setupGlyph(lease,slot,source,from,to))settleGlyph(lease);
  }
  function glyphFrame(m,base){return {transform:`translate(${m.x-base/2}px,${m.y-base/2}px) scale(${m.size/base})`,color:m.color,opacity:m.opacity};}
  function badgeFrame(m){const b=m.badge;return {left:`${b.left}px`,top:`${b.top}px`,width:`${b.width}px`,height:`${b.height}px`,borderRadius:b.borderRadius,backgroundColor:b.backgroundColor,opacity:m.opacity};}
  function currentGlyph(g){
    if(!g?.carrier)return null;
    const r=g.carrier.getBoundingClientRect(),c=getComputedStyle(g.carrier),b=g.badge?.getBoundingClientRect(),bc=g.badge&&getComputedStyle(g.badge);
    return {x:r.left+r.width/2,y:r.top+r.height/2,size:r.width,color:c.color,opacity:Number(c.opacity),badge:b?{left:b.left,top:b.top,width:b.width,height:b.height,borderRadius:bc.borderRadius,backgroundColor:bc.backgroundColor}:g.from.badge};
  }
  function sourceDestination(lease,g,to){
    // Measure the updated source material with transitions disabled, without
    // a painted intermediate frame. The carrier still owns the visible badge.
    const saved=g.paint.get(g.source);
    if(saved){saved[0]?g.source.style.setProperty('background-color',saved[0],saved[1]):g.source.style.removeProperty('background-color');}
    const r=g.sourceMark.getBoundingClientRect(),b=g.source.getBoundingClientRect(),card=lease.node.getBoundingClientRect(),c=getComputedStyle(g.source);
    // Source original retains its grid layout, independent of the lifted shell.
    const dx=to.left-card.left,dy=to.top-card.top;
    const result={...g.from,x:r.left+r.width/2+dx,y:r.top+r.height/2+dy,color:c.color,opacity:Number(c.opacity),badge:{left:b.left+dx,top:b.top+dy,width:b.width,height:b.height,borderRadius:c.borderRadius,backgroundColor:c.backgroundColor}};
    if(saved)g.source.style.setProperty('background-color','transparent','important');
    return result;
  }
  function flyGlyph(lease,opening,start,to,animate){
    const g=lease.glyph;if(!g)return;
    if(!opening&&(!to||lease.returnTile||Math.abs(to.width-lease.from.width)>2||Math.abs(to.height-lease.from.height)>2)){
      // A responsive layout may change the source glyph size/placement. The
      // shell still has a valid return path, but the old glyph metrics do not.
      releaseGlyph(lease);return;
    }
    const from=start.glyph&&start.node===lease.node?start.glyph:opening&&g.source.contains(g.node)?g.from:glyphMetrics(g.slot,g.glyph);
    if(!opening&&g.slot.contains(g.node)&&from)g.to=from;
    const end=opening?g.to:sourceDestination(lease,g,to);
    if(!from||!end){releaseGlyph(lease);return;}
    const base=g.from.size;
    if(!g.carrier){
      g.carrier=document.createElement('div');g.carrier.className='vega-glyph-flight';g.carrier.setAttribute('aria-hidden','true');g.carrier.inert=true;
      Object.assign(g.carrier.style,{width:`${base}px`,height:`${base}px`,zIndex:String((Number(getComputedStyle(lease.overlay).zIndex)||200)+1)});
      g.clip=document.createElement('div');g.clip.className='vega-glyph-clip';g.clip.inert=true;g.clip.setAttribute('aria-hidden','true');g.clip.style.zIndex=g.carrier.style.zIndex;
      root.append(g.clip);g.clip.append(g.carrier);
      const nodes=[...new Set([g.node,g.glyph])];g.temporary=nodes.map(n=>[n,['width','height','display','color'].map(key=>[key,n.style.getPropertyValue(key),n.style.getPropertyPriority(key)])]);
      for(const n of nodes){n.style.setProperty('width',`${base}px`);n.style.setProperty('height',`${base}px`);n.style.setProperty('display','block');n.style.setProperty('color','inherit');}
      // Keep the target's layout while the glyph is outside the slot.
      if(g.node.parentNode===g.slot&&!g.targetMark.isConnected)g.node.before(g.targetMark);
      moveGlyph(g,g.carrier,null,true);
      // Transfer the badge only for two genuine background roles. Media art
      // and transparent HomePod fallback retain their original surfaces.
      if(g.slot.matches('.ap-binary-thumb,.ap-device-icon,.ap-header-light-icon')){
        g.badge=document.createElement('div');g.badge.className='vega-glyph-badge-flight';g.badge.setAttribute('aria-hidden','true');g.badge.inert=true;g.badge.style.zIndex=g.carrier.style.zIndex;
        g.clip.insertBefore(g.badge,g.carrier);
      }
    }
    if(g.badge){badgePaint(g.source,true,g);badgePaint(g.slot,true,g);Object.assign(g.badge.style,badgeFrame(end));animate(g.badge,[badgeFrame(from),badgeFrame(end)]);}
    Object.assign(g.carrier.style,glyphFrame(end,base));animate(g.carrier,[glyphFrame(from,base),glyphFrame(end,base)]);
  }
  function lift(overlay,node,target,glyphSlot,glyphEntity){
    if(!node?.matches('.v41-card')||!app()?.contains(node)||!target)return null;
    const geometry=visibleGeometry(node);if(!geometry)return null;
    const from=snapshot(node,geometry.fullRect),to=snapshot(target);if(!from||!to)return null;from.clip=geometry.clip;
    const allowGlyph=!node.dataset.vegaEntity||node.dataset.vegaEntity===glyphEntity;
    const source=node.querySelector('.symbol[data-device-toggle]'),glyphFrom=allowGlyph?glyphMetrics(source):null,glyphTo=allowGlyph?targetGlyphMetrics(glyphSlot):null;
    const css=getComputedStyle(node),slot=document.createElement('div'),stage=document.createElement('div'),original=document.createElement('div');
    slot.className='vega-morph-slot';slot.setAttribute('aria-hidden','true');
    Object.assign(slot.style,{gridRow:css.gridRow,gridColumn:css.gridColumn,minWidth:'0',minHeight:'0',alignSelf:css.alignSelf,justifySelf:css.justifySelf});
    stage.className='vega-morph-stage v41-grid';stage.setAttribute('aria-hidden','true');stage.inert=true;
    stage.style.zIndex=String((Number(getComputedStyle(overlay).zIndex)||200)-1);
    for(const key of ['tile','row','pad','icon','glyph','title','status','temp'])stage.style.setProperty('--vega-'+key,css.getPropertyValue('--vega-'+key));
    const lease={node,slot,stage,original,overlay,target:null,from,to,allowGlyph,style:node.getAttribute('style'),inert:node.inert,aria:node.getAttribute('aria-hidden'),observer:null};
    // Two paint contributions inside the SAME card, not cloned cards. Preserve
    // the complete source gradient and glass at lift/return. The local glass
    // contribution fades out while the popup material takes over.
    const sourcePaint=document.createElement('div'),targetPaint=document.createElement('div');
    sourcePaint.className='vega-morph-material';targetPaint.className='vega-morph-material';
    sourcePaint.setAttribute('aria-hidden','true');targetPaint.setAttribute('aria-hidden','true');
    paintMaterial(sourcePaint,from);paintMaterial(targetPaint,to);targetPaint.style.opacity='0';
    lease.sourcePaint=sourcePaint;lease.targetPaint=targetPaint;
    original.className='vega-morph-original';
    Object.assign(original.style,{width:`${from.width}px`,height:`${from.height}px`,padding:css.padding,flexDirection:css.flexDirection,alignItems:css.alignItems,justifyContent:css.justifyContent,gap:css.gap,color:css.color});
    node.before(slot);stage.append(node);root.append(stage);
    while(node.firstChild)original.append(node.firstChild);node.append(sourcePaint,targetPaint,original);
    node.classList.add('vega-morph-card');node.inert=true;node.setAttribute('aria-hidden','true');
    Object.assign(node.style,shapeStyle(from));leases.set(overlay,lease);
    bindTarget(lease,target,to);
    if(glyphFrom&&glyphTo)setupGlyph(lease,glyphSlot,source,glyphFrom,glyphTo);
    return lease;
  }
  function bindTarget(lease,target,measured=null){
    if(!target?.isConnected)return false;
    if(lease.target===target&&target.classList.contains('vega-morph-target')){
      if(measured)lease.to=measured;
      return true;
    }
    lease.target?.classList.remove('vega-morph-target');lease.observer?.disconnect();
    const painted=measured||snapshot(target);if(!painted)return false;
    lease.to=painted;paintMaterial(lease.targetPaint,painted);lease.target=target;target.classList.add('vega-morph-target');
    if(typeof ResizeObserver==='function'){
      lease.observer=new ResizeObserver(()=>{if(!motion&&leases.get(lease.overlay)===lease)refreshPresentation(lease.overlay,lease.target,true);});
      lease.observer.observe(target);
    }
    return true;
  }
  function refreshPresentation(overlay,target,geometryChanged=false){
    const lease=leases.get(overlay);if(!lease||!target?.isConnected)return;
    if(motion){lease.pendingTarget=target;return;} // Apply a topology change only at handoff.
    if(!geometryChanged&&lease.target===target&&target.classList.contains('vega-morph-target'))return;
    if(!bindTarget(lease,target))return;
    const r=target.getBoundingClientRect();if(!r.width||!r.height)return;
    const css=getComputedStyle(target);
    const next={...lease.to,left:r.left,top:r.top,width:r.width,height:r.height,borderRadius:css.borderRadius};
    const styles=shapeStyle(next);for(const [key,value] of Object.entries(styles))if(lease.node.style[key]!==value)lease.node.style[key]=value;
    lease.to=next;
  }
  function release(lease){
    if(!lease||leases.get(lease.overlay)!==lease)return;
    releaseGlyph(lease);leases.delete(lease.overlay);lease.observer?.disconnect();lease.target?.classList.remove('vega-morph-target');lease.returnTile?.classList.remove('vega-morph-destination');
    const {node,slot,stage,original}=lease;
    while(original.firstChild)node.insertBefore(original.firstChild,original);original.remove();
    lease.sourcePaint.remove();lease.targetPaint.remove();
    // Suppress only the tile material transition at the synchronous handoff.
    // Do not disable functional transitions of its descendants.
    node.classList.add('vega-morph-handoff');
    node.classList.remove('vega-morph-card');node.inert=lease.inert;
    if(lease.aria===null)node.removeAttribute('aria-hidden');else node.setAttribute('aria-hidden',lease.aria);
    if(lease.style===null)node.removeAttribute('style');else node.setAttribute('style',lease.style);
    // A route/config rerender may remove the slot. Never insert a stale card
    // into a different room or replace an unrelated card at the same index.
    if(slot.isConnected&&app()?.contains(slot)){
      slot.replaceWith(node);
      panel.onCardRestored?.(node);
    }else node.remove();
    stage.remove();lease.overlay.style.removeProperty('clip');
    if(node.isConnected)getComputedStyle(node).backgroundColor;
    node.classList.remove('vega-morph-handoff');
  }
  function returnNode(lease,anchor){
    const geometry=visibleGeometry(anchor===lease.node?lease.slot:anchor);
    if(anchor===lease.node&&geometry){
      const r=geometry.fullRect;
      let material=lease.from;
      if(panel.prepareMorphReturn?.(lease.node)){
        if(lease.glyph?.node.matches('.vega-fan-rotor'))panel.syncFanRotor?.(lease.glyph.node,lease.node.classList.contains('unavailable')?'unavailable':lease.node.classList.contains('on')?'on':'off');
        // Measure original material in its ordinary CSS role, not the
        // transparent lifted shell. Synchronous; the cover is still above
        // Home and the same original node is restored before the next paint.
        const node=lease.node,style=node.getAttribute('style');
        node.classList.add('vega-morph-handoff');node.classList.remove('vega-morph-card');
        if(lease.style===null)node.removeAttribute('style');else node.setAttribute('style',lease.style);
        material=readMaterial(getComputedStyle(node));
        node.classList.add('vega-morph-card');
        if(style===null)node.removeAttribute('style');else node.setAttribute('style',style);
        node.classList.remove('vega-morph-handoff');
      }
      return {...material,left:r.left,top:r.top,width:r.width,height:r.height,clip:geometry.clip};
    }
    if(anchor!==lease.node&&geometry){const painted=snapshot(anchor);if(painted){painted.clip=geometry.clip;lease.returnTile=anchor;anchor.classList.add('vega-morph-destination');}return painted;}
    return null;
  }
  // Read current composited values BEFORE cancelling the previous group.
  function interrupt(nextOverlay=null){
    const old=motion,cover=wallpaperCover();
    const start={opacity:backdrop.hidden?0:Number(getComputedStyle(backdrop).opacity),cover:cover?Number(getComputedStyle(cover).opacity):0,
      overlay:old?.overlay,overlayOpacity:old?.overlay?Number(getComputedStyle(old.overlay).opacity):null,
      clip:old?.lease?getComputedStyle(old.lease.stage).clip:null,
      node:old?.lease?.node,shape:snapshot(old?.lease?.node),glyph:currentGlyph(old?.lease?.glyph),originalOpacity:old?.lease?Number(getComputedStyle(old.lease.original).opacity):null,
      sourceOpacity:old?.lease?Number(getComputedStyle(old.lease.sourcePaint).opacity):null,
      targetOpacity:old?.lease?Number(getComputedStyle(old.lease.targetPaint).opacity):null};
    if(old){motion=null;clearTimeout(old.watchdog);for(const a of old.animations)a.cancel();if(old.overlay!==nextOverlay)old.cleanup?.(true);}
    return start;
  }
  function setProfile(p){
    profile=p;backdrop.style.setProperty('--vega-modal-blur',`${p.blur}px`);
    if(p.wallpaper){backdrop.dataset.mode='wallpaper';wallpaperCover()?.style.setProperty('--vega-cover-radius',`${p.blur}px`);}else backdrop.removeAttribute('data-mode');
  }
  // Keep the real controls INSIDE the traveling card. The control layout is
  // never scaled; translate its center with the shell and use signed insets.
  // Both axes interpolate linearly with the shell even when a side crosses
  // the final target size (the old max(0, inset) endpoints did not).
  // In particular a brightness fill must not appear at the destination while
  // the card is still traveling from the grid.
  function controlFrame(face,final){
    const dx=face.left+face.width/2-final.left-final.width/2;
    const dy=face.top+face.height/2-final.top-final.height/2;
    const x=(final.width-face.width)/2,y=(final.height-face.height)/2;
    return {transform:`translate(${dx}px,${dy}px)`,clipPath:`inset(${y}px ${x}px round ${face.borderRadius})`};
  }
  function transition(opening,{presentation=null,instant=false,done=null,keepBackdrop=false,owner=null}={}){
    const start=interrupt(presentation?.overlay),serial=++epoch;
    const first=backdrop.hidden,item=[...active.values()].at(-1);
    // Retain the visible background across child confirmations and handoffs.
    if(opening&&item&&(!profile||first))setProfile({blur:item.blur,wallpaper:['device','media','confirm'].includes(owner)});
    if(!profile)return;
    backdrop.hidden=false;
    const home=app(),cover=wallpaperCover(),endOpacity=opening||keepBackdrop?1:0;
    const duration=instant||reduce()?0:presentation?(keepBackdrop?180:opening?400:340):235;
    const easing='cubic-bezier(.25,.1,.25,1)';
    const animations=[],group={animations,lease:null,cleanup:null,watchdog:0,owner,opening,viewport:viewportState(),after:new Map(),finish:null};motion=group;
    function animate(node,frames,options={}){
      if(!node||!duration)return;
      const a=node.animate(frames,{duration,easing,fill:'both',...options});animations.push(a);
    }
    backdrop.classList.toggle('is-visible',opening||keepBackdrop);
    if(profile.wallpaper&&cover&&home){
      // Reveal Home beneath an opaque cover before closing. Its opacity and
      // glass rules never change. Hide it only after the cover is fully opaque.
      // State updates deferred while a device was open must be prepared
      // behind the fully opaque cover, not at the visible end of closing.
      if(!opening&&!keepBackdrop&&start.cover>=.999&&panel.updateStates){
        home.setAttribute('data-dashboard-preparing','');
        try{panel.updateStates({underCover:true});home.getBoundingClientRect();}
        finally{home.removeAttribute('data-dashboard-preparing');}
      }
      if((!opening&&!keepBackdrop)||start.cover<.999)resumeHome();
      cover.style.opacity=String(endOpacity);
      if(start.cover!==endOpacity)animate(cover,wallpaperFrames(start.cover,endOpacity,opening||keepBackdrop));
    }
    if(start.opacity!==endOpacity)animate(backdrop,profile.wallpaper?wallpaperFrames(start.opacity,endOpacity,opening||keepBackdrop):[{opacity:start.opacity},{opacity:endOpacity}]);
    if(presentation){
      const {overlay,target,anchor}=presentation;group.overlay=overlay;
      if(opening)overlay.hidden=false;
      let lease=leases.get(overlay);
      if(opening&&lease&&anchor!==lease.node){release(lease);lease=null;}
      if(opening&&!lease&&!instant)lease=lift(overlay,anchor,target,presentation.glyphSlot,presentation.glyphEntity);
      if(lease){
        if(opening){lease.returnTile?.classList.remove('vega-morph-destination');lease.returnTile=null;bindTarget(lease,target);}
        group.lease=lease;
        const from=start.node===lease.node&&start.shape?start.shape:opening?lease.from:snapshot(lease.node);
        if(!opening&&lease.glyph?.slot.matches('.ap-binary-thumb,.ap-device-icon,.ap-header-light-icon'))badgePaint(lease.glyph.source,true,lease.glyph);
        const to=opening?lease.to:returnNode(lease,anchor);
        if(!opening&&to)Object.assign(lease.original.style,{width:`${to.width}px`,height:`${to.height}px`});
        if(lease.glyph)flyGlyph(lease,opening,start,to,animate);
        const initialClip=start.node===lease.node&&start.clip&&start.clip!=='auto'?start.clip:opening?lease.from.clip:null;
        const finalClip=opening?null:to?to.clip:initialClip;
        if(initialClip||finalClip){
          for(const layer of [lease.stage,overlay,lease.glyph?.clip].filter(Boolean)){
            layer.style.clip=finalClip||noClip();
            animate(layer,[{clip:initialClip||noClip()},{clip:finalClip||noClip()}]);
          }
        }else{lease.stage.style.removeProperty('clip');overlay.style.removeProperty('clip');lease.glyph?.clip?.style.removeProperty('clip');}

        const previousOpacity=start.overlay===overlay?start.overlayOpacity:null;
        if(from&&to){
          const beginShape=shapeStyle(from),endShape=shapeStyle(to);
          Object.assign(lease.node.style,endShape);
          const changed=Object.keys(endShape).filter(key=>beginShape[key]!==endShape[key]);
          if(changed.length)animate(lease.node,[Object.fromEntries(changed.map(k=>[k,beginShape[k]])),Object.fromEntries(changed.map(k=>[k,endShape[k]]))]);
          const controls=lease.target,final=lease.to;
          if(controls?.isConnected&&final)animate(controls,[controlFrame(from,final),controlFrame(to,final)]);
          if(!opening)paintMaterial(lease.sourcePaint,to);
          const fromSource=start.node===lease.node&&start.sourceOpacity!==null?start.sourceOpacity:opening?1:0;
          const fromTarget=start.node===lease.node&&start.targetOpacity!==null?start.targetOpacity:opening?0:1;
          lease.sourcePaint.style.opacity=opening?'0':'1';lease.targetPaint.style.opacity=opening?'1':'0';
          animate(lease.sourcePaint,[{opacity:fromSource},{opacity:opening?0:1}]);
          animate(lease.targetPaint,[{opacity:fromTarget},{opacity:opening?1:0}]);
          const contentStart=start.node===lease.node&&start.originalOpacity!==null?start.originalOpacity:opening?1:0;
          const contentEnd=opening?0:1;
          lease.original.style.opacity=String(contentEnd);
          animate(lease.original,opening?[{opacity:contentStart},{opacity:0,offset:.45},{opacity:0}]:[{opacity:contentStart},{opacity:0,offset:.45},{opacity:1}]);
          // Overlay paint is suppressed on the actual target. Only the real
          // controls/text reveal, while the original card remains opaque.
          animate(overlay,opening?[{opacity:previousOpacity??0},{opacity:0,offset:.20},{opacity:1}]:[{opacity:previousOpacity??1},{opacity:0,offset:.55},{opacity:0}]);
        }else{
          // Origin disappeared or is entirely clipped: don't fly to another tile.
          animate(lease.node,[{opacity:1},{opacity:0}]);animate(overlay,[{opacity:previousOpacity??1},{opacity:0}]);
        }
        group.cleanup=()=>{if(!opening){overlay.hidden=true;overlay.inert=true;release(lease);}else{settleGlyph(lease);lease.stage.style.removeProperty('clip');overlay.style.removeProperty('clip');overlay.inert=false;lease.original.style.opacity='0';}};
      }else{
        const previousOpacity=start.overlay===overlay?start.overlayOpacity:null;
        animate(overlay,opening?[{opacity:previousOpacity??0},{opacity:1}]:[{opacity:previousOpacity??1},{opacity:0}]);
        group.cleanup=()=>{if(!opening){overlay.hidden=true;overlay.inert=true;}else overlay.inert=false;};
      }
      overlay.inert=true;
    }
    const finish=()=>{
      if(disposed||serial!==epoch||motion!==group)return;
      motion=null;clearTimeout(group.watchdog);group.cleanup?.();
      if((opening||keepBackdrop)&&profile?.wallpaper){home?.setAttribute('data-dashboard-obscured','');suspendHome();}
      if(!opening&&!active.size){backdrop.hidden=true;clearDashboardBlur();profile=null;panel.updateHomeStates?.();syncIdle();
        const focus=typeof focusAfterClose==='function'?focusAfterClose():focusAfterClose;
        if(focus?.isConnected&&!app()?.inert)focus.focus({preventScroll:true});focusAfterClose=null;
      }
      for(const a of animations)a.cancel();
      if(opening&&group.lease){const target=group.lease.pendingTarget||group.lease.target;group.lease.pendingTarget=null;refreshPresentation(group.overlay,target,true);}
      for(const callback of group.after.values())callback();
      syncInert();done?.();
    };
    group.finish=finish;
    if(!duration||!animations.length){finish();return;}
    // One explicit timeline origin for all WAAPI effects, rather than separate
    // start/finish timers for card, background, and controls.
    const timeline=document.timeline.currentTime;
    if(timeline!==null)for(const a of animations)try{a.startTime=timeline;}catch(_){}
    Promise.all(animations.map(a=>a.finished)).then(finish,()=>{});
    group.watchdog=setTimeout(finish,duration+100);
  }
  function open(id, blur=18, {dismiss=null,canDismiss=null,presentation=null,instant=false,done=null}={}){
    if(disposed)return;
    const alreadyActive=active.size>0;focusAfterClose=null;
    active.delete(id);active.set(id,{blur,dismiss,canDismiss,presentation});
    panel.setRoomMenu?.(false);panel.closeDeviceFilter?.();panel._v41?.endTileResize();armPopupIdle();
    if(!alreadyActive||presentation)transition(true,{presentation,instant,done,owner:id});else done?.();
    syncIdle();
  }
  function close(id,{presentation=null,instant=false,done=null}={}){
    if(disposed||!active.has(id))return;
    const wasTop=[...active.keys()].at(-1)===id;
    const oldPresentation=active.get(id)?.presentation;
    if(!presentation&&oldPresentation){presentation=oldPresentation;instant=true;}
    active.delete(id);
    if(!active.size&&!transient.size){clearTimeout(idleTimer);++idleEpoch;}
    if(active.size){
      if(presentation&&wasTop&&!instant){transition(false,{presentation,done,keepBackdrop:true,owner:id});syncInert();return;}
      if(presentation){
        if(motion?.overlay===presentation.overlay){interrupt();++epoch;backdrop.classList.add('is-visible');if(profile?.wallpaper){wallpaperCover().style.opacity='1';app()?.setAttribute('data-dashboard-obscured','');suspendHome();}}
        release(leases.get(presentation.overlay));
        presentation.overlay.hidden=true;presentation.overlay.inert=true;
      }
      syncInert();done?.();return;
    }
    transition(false,{presentation,instant,done,owner:id});syncInert();
  }
  function hasModal(){return active.size>0||!backdrop.hidden;}
  function restoreFocus(target){
    if(active.size){const top=[...active.values()].at(-1)?.presentation?.overlay;const node=typeof target==='function'?target():target;if(top?.contains(node)&&!top.inert)node.focus({preventScroll:true});return;}
    if(!backdrop.hidden){focusAfterClose=target;return;}
    const node=typeof target==='function'?target():target;if(node?.isConnected&&!app()?.inert)node.focus({preventScroll:true});
  }
  // Handle Escape while the actual overlay is inert during presentation,
  // and standalone confirm. Device/picker keyboard handling remains local.
  const escapeDuringMotion=event=>{
    if(event.key!=='Escape'||event.defaultPrevented)return;
    const id=[...active.keys()].at(-1),item=active.get(id);
    if(!item||(!motion&&id!=='confirm'))return;
    if(item.canDismiss&&!item.canDismiss())return;
    event.preventDefault();event.stopImmediatePropagation();item.dismiss?.();
  };
  window.addEventListener('keydown',escapeDuringMotion,true);
  // A resize or motion-preference change during a transition settles to the
  // valid final surface rather than returning to outdated geometry.
  const settle=()=>{motion?.finish?.();for(const lease of leases.values())refreshPresentation(lease.overlay,lease.target,true);};
  const resize=()=>{
    if(motion&&motion.viewport===viewportState())return;
    settle();
  };
  const visibility=()=>{if(document.hidden)settle();};
  const motionPreference=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  window.addEventListener('resize',resize);document.addEventListener('visibilitychange',visibility);
  motionPreference?.addEventListener?.('change',settle);
  function destroy(){disposed=true;for(const r of sheets.values())r.cancel?.();sheets.clear();window.removeEventListener('keydown',escapeDuringMotion,true);window.removeEventListener('resize',resize);document.removeEventListener('visibilitychange',visibility);motionPreference?.removeEventListener?.('change',settle);++epoch;interrupt();for(const lease of [...leases.values()])release(lease);active.clear();transient.clear();clearTimeout(idleTimer);++idleEpoch;for(const type of activityEvents)root.removeEventListener(type,activity,{capture:true});clearDashboardBlur();app()?.querySelector(':scope > .vega-wallpaper-cover')?.remove();backdrop.hidden=true;backdrop.remove();syncInert();if(panel._surface===api)panel._surface=null;}
  const api={open,close,track,untrack,hasPopup,hasModal,armPopupIdle,destroy,restoreFocus,syncInert,registerStylesheet,awaitStyles,releaseStylesheet,refreshPresentation,refreshGlyph,ownsGlyph,prepareGlyphRender,afterMotion,anchorSlot:node=>[...leases.values()].find(l=>l.node===node)?.slot||null,isAnimating:()=>!!motion,settleMotion:settle,activeNames:()=>[...active.keys()]};
  return api;
}
