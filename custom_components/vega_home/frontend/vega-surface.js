/* One viewport backdrop and one modal/idle owner.
 * The dialog modules retain their own content, commands, focus and zoom.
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
  const ios=/iPhone|iPad|iPod/i.test(navigator.userAgent)||
    (navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
  function clearDashboardBlur(){
    const app=root.querySelector('.app');
    if(app){app.removeAttribute('data-modal-filter');app.style.removeProperty('--vega-dashboard-blur');}
    backdrop.removeAttribute('data-mode');
  }
  let epoch=0, raf=0, hideTimer=0, disposed=false,focusAfterClose=null;
  function syncIdle(updateInert=true){
    const app=root.querySelector('.app');if(updateInert&&app)app.inert=active.size>0||!backdrop.hidden;
    if(hasPopup()){
      if(!panel._musicPage?.isOpen?.())panel._screensaver?.suspend?.();
    }else if(!panel._musicPage?.isOpen?.()&&!panel._v41?.isResizing?.())panel._screensaver?.resume?.();
  }
  // A single stationary viewport backdrop remains mounted while modal
  // content updates. No per-pointer backdrop style changes are permitted.
  function syncBackdrop(){
    const {blur}=[...active.values()].at(-1)||{blur:18};
    backdrop.style.setProperty('--vega-modal-blur',`${blur}px`);
    const direct=ios&&[...active.values()].some(item=>item.dashboardBlur);
    const app=root.querySelector('.app');
    if(direct&&app){
      app.style.setProperty('--vega-dashboard-blur',`${blur}px`);
      app.setAttribute('data-modal-filter','');
      backdrop.dataset.mode='dashboard';
    }else clearDashboardBlur();
  }
  function open(id, blur=18, {dashboardBlur=false,dismiss=null,canDismiss=null}={}){
    if(disposed) return;
    const alreadyActive=active.size>0;focusAfterClose=null;
    active.delete(id);active.set(id, {blur,dashboardBlur,dismiss,canDismiss});
    panel.setRoomMenu?.(false);
    panel.closeDeviceFilter?.();
    panel._v41?.endTileResize();
    armPopupIdle();
    ++epoch;clearTimeout(hideTimer);cancelAnimationFrame(raf);
    const first=backdrop.hidden;
    backdrop.hidden=false;
    syncBackdrop();
    if(first){
      backdrop.classList.remove('is-visible');
      void backdrop.offsetWidth;
      const current=epoch;
      raf=requestAnimationFrame(()=>{if(!disposed&&current===epoch)backdrop.classList.add('is-visible');});
    }else backdrop.classList.add('is-visible');
    if(!alreadyActive)syncIdle();
  }
  function close(id){
    if(disposed||!active.has(id))return;
    active.delete(id);
    if(!active.size&&!transient.size){clearTimeout(idleTimer);++idleEpoch;}
    ++epoch;cancelAnimationFrame(raf);clearTimeout(hideTimer);
    if(active.size){syncBackdrop();return;}
    backdrop.classList.remove('is-visible');
    const current=epoch;
    const duration=window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?0:235;
    hideTimer=setTimeout(()=>{
      if(disposed||epoch!==current||active.size)return;
      backdrop.hidden=true;clearDashboardBlur();panel.updateHomeStates?.();syncIdle();
      if(focusAfterClose?.isConnected)focusAfterClose.focus({preventScroll:true});focusAfterClose=null;
    },duration);
  }
  function hasModal(){return active.size>0 || !backdrop.hidden;}
  function restoreFocus(target){
    if(!target?.isConnected)return;
    if(!active.size&&!backdrop.hidden)focusAfterClose=target;
    else target.focus({preventScroll:true});
  }
  function destroy(){disposed=true;++epoch;active.clear();transient.clear();clearTimeout(idleTimer);++idleEpoch;for(const type of activityEvents)root.removeEventListener(type,activity,{capture:true});cancelAnimationFrame(raf);clearTimeout(hideTimer);const app=root.querySelector('.app');if(app)app.inert=false;clearDashboardBlur();backdrop.remove();if(panel._surface===api)panel._surface=null;}
  const api={open,close,track,untrack,hasPopup,hasModal,armPopupIdle,destroy,restoreFocus,activeNames:()=>[...active.keys()]};
  return api;
}
