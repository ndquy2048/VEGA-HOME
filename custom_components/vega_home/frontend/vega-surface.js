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
  const ios=/iPhone|iPad|iPod/i.test(navigator.userAgent)||
    (navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
  const reduce=()=>window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  let epoch=0, disposed=false, focusAfterClose=null, profile=null, motion=null;
  const app=()=>root.querySelector('.app');
  function clearDashboardBlur(){
    const home=app();
    if(home){home.removeAttribute('data-modal-filter');home.removeAttribute('data-modal-material');home.style.removeProperty('--vega-dashboard-blur');}
    backdrop.removeAttribute('data-mode');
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
  function glyphOf(node){
    const glyph=node?.querySelector?.('.vega-device-glyph');if(!glyph)return null;
    const r=glyph.getBoundingClientRect(),css=getComputedStyle(glyph),mask=css.maskImage||css.webkitMaskImage;
    if(!r.width||!r.height||!mask||mask==='none')return null;
    const rotor=glyph.closest('.vega-fan-rotor');
    return {x:r.x+r.width/2,y:r.y+r.height/2,size:Math.min(r.width,r.height),mask,color:css.backgroundColor,rotation:rotor?getComputedStyle(rotor).transform:'none'};
  }
  function snapshot(node){
    if(!node?.isConnected)return null;
    const r=node.getBoundingClientRect(),s=getComputedStyle(node);
    if(!r.width||!r.height)return null;
    return {left:r.left,top:r.top,width:r.width,height:r.height,borderRadius:s.borderRadius,backgroundColor:s.backgroundColor,border:s.border,boxShadow:s.boxShadow,glyph:glyphOf(node)};
  }
  const shapeStyle=({left,top,width,height,borderRadius,backgroundColor,boxShadow,border})=>({left:`${left}px`,top:`${top}px`,width:`${width}px`,height:`${height}px`,borderRadius,backgroundColor,boxShadow,border});
  function visible(node){
    if(!node?.isConnected)return false;
    const r=node.getBoundingClientRect();if(!r.width||!r.height||r.left<0||r.top<0||r.right>innerWidth||r.bottom>innerHeight)return false;
    for(let p=node.parentElement;p;p=p.parentElement){const s=getComputedStyle(p);if(/auto|scroll|hidden|clip/.test(s.overflow+s.overflowX+s.overflowY)){const b=p.getBoundingClientRect();if(r.left<b.left-1||r.top<b.top-1||r.right>b.right+1||r.bottom>b.bottom+1)return false;}}
    return true;
  }
  // Read current composited values BEFORE cancelling the previous group.
  function interrupt(){
    const old=motion, home=app();
    const start={opacity:backdrop.hidden?0:Number(getComputedStyle(backdrop).opacity),radius:profile?.direct&&home?Number(getComputedStyle(home).filter.match(/blur\(([-.\d]+)px\)/)?.[1]||0):0,shape:snapshot(old?.shape),overlay:old?.overlay,overlayOpacity:old?.overlay?Number(getComputedStyle(old.overlay).opacity):null};
    if(old){motion=null;clearTimeout(old.watchdog);for(const a of old.animations)a.cancel();old.shape?.remove();old.cleanup?.();}
    return start;
  }
  function setProfile(p){
    profile=p;backdrop.style.setProperty('--vega-modal-blur',`${p.blur}px`);
    if(p.direct&&app()){app().setAttribute('data-modal-filter','');backdrop.dataset.mode='dashboard';}
    else clearDashboardBlur();
  }
  function transition(opening,{presentation=null,instant=false,done=null,keepBackdrop=false,owner=null}={}){
    const start=interrupt(),serial=++epoch;
    const first=backdrop.hidden;
    const item=[...active.values()].at(-1);
    // During a modal handoff retain the already visible renderer, including tint.
    if(opening&&item&&(!profile||first||(ios&&item.dashboardBlur&&!profile.direct))){const oldProfile=profile;if(oldProfile&&!oldProfile.direct)start.radius=start.opacity*oldProfile.blur;setProfile({blur:item.blur,direct:ios&&item.dashboardBlur});}
    
    if(!profile)return;
    backdrop.hidden=false;
    const home=app(),endRadius=opening||keepBackdrop?profile.blur:0,endOpacity=opening||keepBackdrop?1:0;
    const duration=instant||reduce()?0:presentation?(keepBackdrop?180:opening?400:340):235;
    const easing='cubic-bezier(.25,.1,.25,1)';
    const animations=[],group={animations,shape:null,cleanup:null,watchdog:0,owner,finish:null};motion=group;
    function animate(node,frames,options={}){
      if(!node||!duration)return;
      const a=node.animate(frames,{duration,easing,fill:'both',...options});animations.push(a);
    }
    backdrop.classList.toggle('is-visible',opening||keepBackdrop);
    if(profile.direct&&home){
      if(!opening&&!keepBackdrop)home.removeAttribute('data-modal-material');
      home.style.setProperty('--vega-dashboard-blur',`${endRadius}px`);
      if(start.radius!==endRadius)animate(home,[{filter:`blur(${start.radius}px)`},{filter:`blur(${endRadius}px)`}]);
    }
    if(start.opacity!==endOpacity)animate(backdrop,[{opacity:start.opacity},{opacity:endOpacity}]);
    if(presentation){
      const {overlay,target,anchor}=presentation;group.overlay=overlay;
      if(opening)overlay.hidden=false;
      const carried=start.overlay===overlay?start.shape:null;
      const from=opening?(carried||(visible(anchor)?snapshot(anchor):null)):(carried||snapshot(target));
      const to=opening?snapshot(target):(visible(anchor)?snapshot(anchor):null);
      const shape=from&&to&&duration?document.createElement('div'):null;
      if(shape){
        shape.className='vega-transition-face';shape.setAttribute('aria-hidden','true');shape.style.zIndex=String((Number(getComputedStyle(overlay).zIndex)||200)+1);root.append(shape);group.shape=shape;
        Object.assign(shape.style,shapeStyle(to));
        // Retain the face until late in opening, instead of dissolving the
        // source at the beginning of the journey. It has no interactive DOM.
        animate(shape,[shapeStyle(from),shapeStyle(to)]);
        animate(shape,opening?[{opacity:1},{opacity:1,offset:.55},{opacity:0}]:[{opacity:0},{opacity:1,offset:.30},{opacity:1}]);
        if(from.glyph&&to.glyph&&from.glyph.mask===to.glyph.mask){
          const g=document.createElement('span');g.className='vega-transition-glyph';g.setAttribute('aria-hidden','true');shape.append(g);
          g.style.setProperty('mask-image',from.glyph.mask);g.style.setProperty('-webkit-mask-image',from.glyph.mask);
          const glyphStyle=(value,face)=>({left:`${value.x-face.left}px`,top:`${value.y-face.top}px`,width:`${value.size}px`,height:`${value.size}px`,backgroundColor:value.color,transform:'translate(-50%,-50%)'});
          Object.assign(g.style,glyphStyle(to.glyph,to));animate(g,[glyphStyle(from.glyph,from),glyphStyle(to.glyph,to)]);
        }
      }
      overlay.inert=true;
      const previousOpacity=start.overlay===overlay?start.overlayOpacity:null;
      // No ancestor scale: the actual controls always use their natural layout.
      // Crossfade the final surface into the traveling face only at handoff.
      animate(overlay,opening?[{opacity:previousOpacity??0},{opacity:previousOpacity??0,offset:shape? .55:.15},{opacity:1}]:[{opacity:previousOpacity??1},{opacity:0,offset:shape? .30:.95},{opacity:0}]);
      group.cleanup=()=>{if(!opening){overlay.hidden=true;overlay.inert=true;}else overlay.inert=false;};
    }
    const finish=()=>{
      if(disposed||serial!==epoch||motion!==group)return;
      motion=null;clearTimeout(group.watchdog);
      group.cleanup?.();group.shape?.remove();
      if((opening||keepBackdrop)&&profile?.direct)home?.setAttribute('data-modal-material','flat');
      if(!opening&&!active.size){backdrop.hidden=true;clearDashboardBlur();profile=null;panel.updateHomeStates?.();syncIdle();
        const focus=typeof focusAfterClose==='function'?focusAfterClose():focusAfterClose;
        if(focus?.isConnected&&!app()?.inert)focus.focus({preventScroll:true});focusAfterClose=null;
      }
      for(const a of animations)a.cancel();
      syncInert();done?.();
    };
    group.finish=finish;
    if(!duration||!animations.length){finish();return;}
    Promise.all(animations.map(a=>a.finished)).then(finish,()=>{});
    // Watchdog only: recovery when a browser/hidden tab never delivers finish.
    group.watchdog=setTimeout(finish,duration+80);
  }
  function open(id, blur=18, {dashboardBlur=false,dismiss=null,canDismiss=null,presentation=null,instant=false,done=null}={}){
    if(disposed)return;
    const alreadyActive=active.size>0;focusAfterClose=null;
    active.delete(id);active.set(id,{blur,dashboardBlur,dismiss,canDismiss,presentation});
    panel.setRoomMenu?.(false);panel.closeDeviceFilter?.();panel._v41?.endTileResize();armPopupIdle();
    if(!alreadyActive||presentation)transition(true,{presentation,instant,done,owner:id});else done?.();
    syncIdle();
  }
  function close(id,{presentation=null,instant=false,done=null}={}){
    if(disposed||!active.has(id))return;
    const wasTop=[...active.keys()].at(-1)===id;
    active.delete(id);
    if(!active.size&&!transient.size){clearTimeout(idleTimer);++idleEpoch;}
    if(active.size){
      if(presentation&&wasTop&&!instant){transition(false,{presentation,done,keepBackdrop:true,owner:id});syncInert();return;}
      if(presentation){
        if(motion?.overlay===presentation.overlay){interrupt();++epoch;backdrop.classList.add('is-visible');if(profile?.direct)app()?.style.setProperty('--vega-dashboard-blur',`${profile.blur}px`);}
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
  const settle=()=>motion?.finish?.();
  const visibility=()=>{if(document.hidden)settle();};
  const motionPreference=window.matchMedia?.('(prefers-reduced-motion: reduce)');
  window.addEventListener('resize',settle);document.addEventListener('visibilitychange',visibility);
  motionPreference?.addEventListener?.('change',settle);
  function destroy(){disposed=true;for(const r of sheets.values())r.cancel?.();sheets.clear();window.removeEventListener('keydown',escapeDuringMotion,true);window.removeEventListener('resize',settle);document.removeEventListener('visibilitychange',visibility);motionPreference?.removeEventListener?.('change',settle);++epoch;interrupt();active.clear();transient.clear();clearTimeout(idleTimer);++idleEpoch;for(const type of activityEvents)root.removeEventListener(type,activity,{capture:true});clearDashboardBlur();backdrop.hidden=true;backdrop.remove();syncInert();if(panel._surface===api)panel._surface=null;}
  const api={open,close,track,untrack,hasPopup,hasModal,armPopupIdle,destroy,restoreFocus,syncInert,registerStylesheet,awaitStyles,releaseStylesheet,isAnimating:()=>!!motion,settleMotion:settle,activeNames:()=>[...active.keys()]};
  return api;
}
