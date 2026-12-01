/* A one-shot inactivity timer, only while this browser shows its Lock surface. */
export function installLockScreenPower(panel,visible,{now=()=>Date.now(),schedule=setTimeout,cancel=clearTimeout}={}) {
 let timer=null,disposed=false,lastActivity=now(),context='',blocked=true,attempted=false,lastScreen='';
 let scheduledDeadline=null;
 const clear=()=>{if(timer!==null)cancel(timer);timer=null;};
 function currentDeadline(reset=false){
   const options=panel._v41?.screenPowerSettings?.()||{},id=panel._sharedConfig?.settings?.screen_entity||'';
   const minutes=Number(options.minutes),screen=panel.screenState?.();
   const key=JSON.stringify([panel._hass?.user?.id,panel._panelInfo?.config?.entry_id,id,minutes,!!options.keepWhileMusic]);
   const waiting=!visible()||!panel.isConnected||globalThis.document?.visibilityState==='hidden'||!id||
     ![5,10,30,60,120,180].includes(minutes)||screen!=='on'||(options.keepWhileMusic&&!!panel.mediaActive());
   if(reset||key!==context||waiting!==blocked||(screen==='on'&&lastScreen!=='on')){
     lastActivity=now();attempted=false;
   }
   context=key;blocked=waiting;lastScreen=screen;
   return waiting||attempted?null:lastActivity+minutes*60000;
 }
 function sync(reset=false){
   if(disposed)return;
   const deadline=currentDeadline(reset);
   if(timer!==null&&deadline===scheduledDeadline)return;
   clear();
   if(deadline!==null)arm(deadline);
 }
 function arm(deadline){
   scheduledDeadline=deadline;
   timer=schedule(onDeadline,Math.max(0,deadline-now()));
 }
 function onDeadline(){
   timer=null;
   if(disposed)return;
   // Re-evaluate the owner, screen, playback and surface before acting.
   const deadline=currentDeadline();
   if(deadline===null)return;
   if(now()<deadline){arm(deadline);return;}
   attempted=true;
   void panel.sendScreenService('turn_off');
 }
 return {sync,activity(){sync(true);},destroy(){disposed=true;clear();}};
}
