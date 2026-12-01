"""Browser regression: blurred backdrop, stable brightness fill, queued HA ACKs.

Run from repository root:
    python -m pip install playwright pillow
    python -m playwright install chromium webkit
    python tests/test_popup_stability.py
"""
from __future__ import annotations

import contextlib
import io
from PIL import Image, ImageChops, ImageStat
import http.server
import os
import re
from pathlib import Path
import threading
import time
import unittest

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / 'custom_components' / 'vega_home' / 'frontend'
BROWSERS = tuple(x.strip() for x in os.getenv('VEGA_TEST_BROWSERS', 'chromium,webkit').split(',') if x.strip())
if not BROWSERS: raise RuntimeError('No browser engines selected')
OFFLINE = os.getenv('VEGA_TEST_OFFLINE') == '1'

# Natural-time sampling on shared/headless runners is a performance observation,
# not a deterministic clock. 100 ms is already six 60 Hz refresh intervals;
# a gap this large can conceal most of the useful intermediate blur range.
NATURAL_MAX_GAP_MS = 100
NATURAL_ATTEMPTS = 3
STRICT_NATURAL_MOTION = os.getenv('VEGA_STRICT_NATURAL_MOTION') == '1'


def natural_coverage(frames):
    # visibility is the historical normalized 0..18 scale, not the
    # CSS filter radius in 2.1.2. Retain original sample classifier.
    middle = [f for f in frames if .5 < f['visibility'] < 17.5]
    count = len({round(f['visibility'], 1) for f in middle})
    gap = max((b['ms'] - a['ms'] for a, b in zip(frames, frames[1:])), default=0)
    return count, gap


class NaturalCoverageTests(unittest.TestCase):
    def test_sparse_ci_trace_is_not_evidence_of_a_snap(self):
        # Observed WebKit CI trace, not fabricated browser output.
        frames = [{'ms':0, 'visibility':0}, {'ms':61, 'visibility':.207336}, {'ms':504, 'visibility':18}]
        count, gap = natural_coverage(frames)
        self.assertEqual((count, gap), (0, 443))
        self.assertGreater(gap, NATURAL_MAX_GAP_MS)

    def test_well_sampled_snap_is_not_inconclusive(self):
        frames = [{'ms':t, 'visibility':0 if t < 200 else 18} for t in range(0, 401, 20)]
        count, gap = natural_coverage(frames)
        self.assertEqual(count, 0)
        self.assertLessEqual(gap, NATURAL_MAX_GAP_MS)

    def test_intermediate_values_are_detected(self):
        frames = [{'ms':t, 'visibility':r} for t,r in [(0,0),(40,2),(80,7),(120,13),(160,18)]]
        self.assertEqual(natural_coverage(frames), (3,40))

class Handler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        if path.split('?')[0].startswith('/vega_home_static/'):
            return str(FRONT / path.split('?')[0].removeprefix('/vega_home_static/'))
        return str(ROOT / path.split('?')[0].lstrip('/'))
    def log_message(self, *args):
        pass

class BrowserPopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f'http://127.0.0.1:{cls.server.server_port}/tests/popup_fixture.html'
        cls.pw = sync_playwright().start()
        cls.engines={}
        for name in BROWSERS:
            if not name: continue
            browser_type = getattr(cls.pw,name)
            executable_path = os.getenv('VEGA_CHROMIUM_EXECUTABLE') if name=='chromium' else None
            cls.engines[name] = browser_type.launch(headless=True,
                executable_path=executable_path or None,
                args=['--no-sandbox'] if name=='chromium' else [])
    @classmethod
    def tearDownClass(cls):
        for b in cls.engines.values(): b.close()
        cls.pw.stop();cls.server.shutdown();cls.server.server_close()

    def fixture(self, browser_name, viewport=(390,844), touch=False, ios=False):
        b=self.engines[browser_name]
        context=b.new_context(viewport={'width':viewport[0], 'height':viewport[1]},
                              has_touch=touch, is_mobile=touch,
                              **({"user_agent":"Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"} if ios else {}))
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda err: errors.append(str(err)))
        if OFFLINE:
            # Some restricted local sandboxes block all URL navigation.
            # Load the identical frontend JS and CSS into about:blank instead.
            fixture = (ROOT / 'tests/popup_fixture.html').read_text()
            html = fixture.split('<script type="module">')[0] + '</body></html>'
            page.set_content(html)
            scripts = []
            for name in ('vega-device-model.js', 'vega-surface.js', 'vega-popup.js'):
                source = (FRONT / name).read_text()
                source = re.sub(r'^import .*?;\s*$', '', source, flags=re.MULTILINE)
                source = re.sub(r'\bexport\s+(?=(?:function|const|class|async))', '', source)
                scripts.append(source)
            app = fixture.split('<script type="module">')[1].split('</script>')[0]
            app = re.sub(r'^import .*?;\s*$', '', app, flags=re.MULTILINE)
            page.evaluate('(source) => (new Function(source))()', '\n'.join([*scripts, app]))
            base=(FRONT/'vega-panel.js').read_text().split('  styles() {',1)[1].split('return `',1)[1].split('`;',1)[0]
            page.evaluate('''(styles) => {
              const root = document.querySelector('#host').shadowRoot;
              root.querySelector('style').textContent=styles[0][1];
              for (const [name,css] of styles.slice(1)) {
                const el = document.createElement('style'); el.dataset.vegaStylesheet=name;el.textContent = css;
                root.append(el);
              }
            }''', [('base',base), *[(name,(FRONT/name).read_text()) for name in ('vega-style.css','vega-v41.css','vega-setup.css','vega-popup.css','vega-media.css')]])
        else:
            page.goto(self.url,wait_until='networkidle')
        page.wait_for_function('Boolean(window.vegaFixture?.popup)')
        return context,page,errors

    def settled(self,page):
        page.wait_for_function('!vegaFixture.panel._surface.isAnimating()',timeout=3000)

    def test_popup_ignores_resize_with_unchanged_viewport(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,ios=True)
                try:
                    self.assertEqual([True,True,False],page.evaluate('''()=>{
                      const f=vegaFixture,s=f.panel._surface;
                      f.open('light');
                      dispatchEvent(new Event('resize'));
                      const opening=s.isAnimating();
                      f.popup.close();
                      dispatchEvent(new Event('resize'));
                      const closing=s.isAnimating();
                      // Exercise a different size in the same task, before
                      // the browser can advance or finish the motion.
                      const originalWidth=Object.getOwnPropertyDescriptor(window,'innerWidth');
                      Object.defineProperty(window,'innerWidth',{configurable:true,value:innerWidth-1});
                      try {
                        dispatchEvent(new Event('resize'));
                        return [opening,closing,s.isAnimating()];
                      } finally {
                        if(originalWidth)Object.defineProperty(window,'innerWidth',originalWidth);
                        else delete window.innerWidth;
                      }
                    }'''))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_color_wheel_uses_release_position_without_waiting_for_a_frame(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.evaluate("vegaFixture.open('color')");self.settled(page)
                    page.locator('[data-action="open-color"]').click()
                    result=page.evaluate('''()=>{
                      const f=vegaFixture,w=f.root.querySelector('[data-wheel]');
                      const measure=w.getBoundingClientRect.bind(w),r=measure();
                      let reads=0;
                      w.getBoundingClientRect=()=>{++reads;return measure();};
                      const x=r.left+r.width/2,y=r.top+r.height/2;
                      const send=(type,clientX,clientY)=>w.dispatchEvent(new PointerEvent(type,{
                        pointerId:1,bubbles:true,cancelable:true,button:0,buttons:type==='pointerup'?0:1,clientX,clientY
                      }));
                      send('pointerdown',x,y);
                      for(let i=0;i<240;i++)send('pointermove',x,y-i/2);
                      send('pointermove',x+Math.min(r.width,r.height)/4,y);
                      const beforeRelease=reads;
                      send('pointerup',x,y+Math.min(r.width,r.height)/4);
                      f.root.querySelector('[data-action="apply-color"]').click();
                      return {beforeRelease,reads,calls:f.data.calls};
                    }''')
                    self.assertEqual(1,result['beforeRelease'])
                    self.assertEqual(2,result['reads'])
                    self.assertEqual([{'domain':'light','action':'turn_on',
                                      'payload':{'entity_id':'light.color','hs_color':[180,50]}}],result['calls'])
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_color_wheel_cancel_and_lost_capture(self):
        for engine in self.engines:
            for terminal,hue,saturation in (('pointercancel',110,100),('lostpointercapture',90,50)):
                with self.subTest(engine=engine,terminal=terminal):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        page.evaluate("vegaFixture.open('color')");self.settled(page)
                        page.locator('[data-action="open-color"]').click()
                        result=page.evaluate('''terminal=>{
                          const f=vegaFixture,w=f.root.querySelector('[data-wheel]'),r=w.getBoundingClientRect();
                          const x=r.left+r.width/2,y=r.top+r.height/2;
                          const send=(type,clientX,clientY)=>w.dispatchEvent(new PointerEvent(type,{
                            pointerId:1,bubbles:true,cancelable:true,button:0,clientX,clientY
                          }));
                          send('pointerdown',x,y);
                          send('pointermove',x+Math.min(r.width,r.height)/4,y);
                          send(terminal,0,0);
                          send('pointerup',0,0);
                          const before=f.data.calls.length;
                          f.root.querySelector('[data-action="apply-color"]').click();
                          return {before,calls:f.data.calls};
                        }''',terminal)
                        self.assertEqual(0,result['before'])
                        self.assertEqual([{'domain':'light','action':'turn_on',
                                          'payload':{'entity_id':'light.color','hs_color':[hue,saturation]}}],result['calls'])
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_brightness_drag_ignores_resize_until_track_geometry_changes(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,ios=True)
                try:
                    page.evaluate("vegaFixture.open('light')");self.settled(page)
                    result=page.evaluate('''()=>{
                      const f=vegaFixture,s=f.root.querySelector('.ap-brightness-shell'),r=s.getBoundingClientRect();
                      const send=(type,pointerId,clientY)=>s.dispatchEvent(new PointerEvent(type,{
                        pointerId,bubbles:true,cancelable:true,button:0,clientY
                      }));
                      send('pointerdown',1,r.top+10);
                      dispatchEvent(new Event('resize'));
                      send('pointerup',1,r.top+r.height*.4);
                      send('pointerdown',2,r.top+10);
                      s.getBoundingClientRect=()=>new DOMRect(r.left,r.top+12,r.width,r.height);
                      dispatchEvent(new Event('resize'));
                      send('pointerup',2,r.top+10);
                      return f.data.calls;
                    }''')
                    self.assertEqual([{'domain':'light','action':'turn_on',
                                      'payload':{'entity_id':'light.dimmer','brightness_pct':60}}],result)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_home_updates_only_changed_tiles_and_refreshes_returned_card(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-panel.js','',"""
const f=vegaFixture,p=f.panel,r=f.root,proto=VegaHomePanel.prototype;
const first={name:'Dimmer',entity_id:'light.dimmer'},second={name:'Other',entity_id:'light.color'};
const grid=r.querySelector('.tiles'),content=document.createElement('div');
grid.id='';grid.classList.add('v41-device-wrap');content.id='content';grid.before(content);content.append(grid);
for(const [i,device] of [first,second].entries()){
  const card=grid.children[i];
  Object.assign(card.dataset,{vegaEntity:device.entity_id,vegaRoom:'A',vegaArea:'a'});
  card.querySelector('small').classList.add('device-status');
}
while(grid.children.length>2)grid.lastChild.remove();
Object.assign(p,{ready:true,room:-1,rooms:[{name:'A',area_id:'a',devices:[first,second]}],pending:new Set(),
  _deviceMemoryFields:new Map(),_deviceCards:null, _lastDevices:{},updateHeaderNowPlaying(){},
  _configOwner:{},_configEpoch:0,rememberRoom(){},captureHomeView:()=>({home:true})});
p._screensaver.onHass=()=>{};
p._v41.showHomeTab=()=>true;
for(const name of ['findRoom','deviceEntries','stateOf','stateInfo','tileStatus','pruneFanRotors','updateStates',
  'collectDeviceCards','updateDeviceCard','resolveCardDevice','prepareMorphReturn','updateHomeStates','watchSharedConfiguration',
  'syncDeviceMemory','recordDeviceState','persistDeviceMemory','applyConfiguration','onCardRestored'])
  p[name]=proto[name];
Object.defineProperty(p,'hass',Object.getOwnPropertyDescriptor(proto,'hass'));
window.paints=[];
p.paintDeviceCard=(card,device,age)=>{paints.push(device.entity_id);proto.paintDeviceCard.call(p,card,device,age);};
window.firstCard=grid.firstElementChild;window.secondCard=grid.lastElementChild;window.firstDevice=first;
p.updateHomeStates();paints.length=0;
""")
                    result=page.evaluate('''()=>{
                      const f=vegaFixture,p=f.panel;
                      for(let i=0;i<50;i++)p.hass={...p._hass,states:{...p._hass.states,'sensor.unrelated':{state:String(i)}}};
                      const unrelated=paints.splice(0);
                      // Even the same object and mutated array must repaint.
                      f.state['light.dimmer'].attributes.supported_color_modes[0]='onoff';
                      p.hass=p._hass;
                      const changed=paints.splice(0);
                      p.pending.add('light.color');p.updateStates();
                      const local=paints.splice(0);
                      const caption=firstCard.querySelector('small').textContent;
                      return {unrelated,changed,local,caption};
                    }''')
                    self.assertEqual([],result['unrelated'])
                    self.assertEqual(['light.dimmer'],result['changed'])
                    self.assertEqual(['light.color'],result['local'])
                    self.assertEqual('tile.on',result['caption'])
                    page.evaluate('vegaFixture.popup.open(firstDevice,firstCard)');self.settled(page)
                    handoff=page.evaluate('''()=>{
                      const f=vegaFixture;
                      const p=f.panel,room=p.rooms[0];
                      f.state['light.dimmer'].state='off';
                      f.state['light.color'].attributes.brightness=204;
                      // Update config while the first card is lifted and
                      // deliberately leave the second card at its old index.
                      p.applyConfiguration({rooms:[{...room,devices:room.devices.slice().reverse()}]},'new',{render:false});
                      p._homeRenderPending=false;
                      p.updateStates({underCover:true});
                      const correctSecond=secondCard.classList.contains('on')&&
                        secondCard.getAttribute('aria-label').startsWith('light.color ·')&&
                        secondCard.querySelector('.device-status').textContent==='80%';
                      f.popup.close();
                      const paintedOff=!firstCard.classList.contains('on');
                      f.state['light.dimmer'].state='on';
                      f.panel.hass=f.panel._hass;
                      return {paintedOff,correctSecond};
                    }''')
                    self.assertEqual({'paintedOff':True,'correctSecond':True},handoff)
                    self.settled(page)
                    self.assertTrue(page.evaluate('firstCard.classList.contains("on") && firstCard.parentElement===vegaFixture.root.querySelector("#content > .v41-device-wrap")'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_device_memory_tracks_in_place_changes_and_keeps_last_on_value(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-panel.js','',"""
window.readDeviceMemory=()=>{
  const p=document.createElement('vega-home');
  const state={state:'on',attributes:{brightness:120,hs_color:[30,60]}};
  p._hass={states:{'light.test':state}};
  p._lastDevices={};
  p._deviceMemoryFields.set('light.test',DEVICE_MEMORY_FIELDS.light);
  let writes=0;p.persistDeviceMemory=()=>{++writes;};
  p.syncDeviceMemory();
  for(let i=0;i<50;i++)p.syncDeviceMemory();
  state.attributes.brightness=166;state.attributes.hs_color[0]=90;
  p.syncDeviceMemory();
  state.state='off';delete state.attributes.brightness;
  p.syncDeviceMemory();
  return {writes,saved:p.lastDeviceSettings('light.test')};
};
""")
                    self.assertEqual({'writes':2,'saved':{'state':'on','attributes':{'brightness':166,'hs_color':[90,60]}}},
                                     page.evaluate('readDeviceMemory()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_config_draft_keeps_room_icon_while_catalog_loads(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-config.js',"""
const PALETTE_KINDS=[],ROOM_ENTITY_DOMAINS={devices:['light'],scenes:['scene'],cameras:['camera'],automations:['automation']};
let loaded=false;
const normalizeIcon=key=>loaded?key:'';
const MDI_READY=new Promise(resolve=>{window.finishCatalog=()=>{loaded=true;resolve(true);};});
const vegaRequest=async()=>[];
""","""
const p=vegaFixture.panel;
p._hass.user={id:'admin',is_admin:true};p._v41.close=()=>{};
Object.assign(p,{room:0,_sharedConfig:{rooms:[{name:'Living',icon:'mdi:sofa-outline',devices:[]}]},
  _configRevision:'r1',_panelInfo:{config:{entry_id:'entry'}},escape:String,refreshChangedConfiguration(){},
  saveSharedConfiguration:async devices=>{window.savedRoomIcon=devices.rooms[0].icon;return {devices,revision:'r2'};},
  applyConfiguration(){}});
p._configuration=installVegaConfiguration(p);
""")
                    page.evaluate('vegaFixture.panel._configuration.open({mode:"colors"})')
                    page.evaluate('finishCatalog()')
                    page.locator('[data-config-save]').click()
                    self.assertEqual('mdi:sofa-outline',page.evaluate('window.savedRoomIcon'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_screen_power_sync_keeps_pending_deadline(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-screen-power.js','',"""
window.checkScreenDeadline=()=>{
  let now=0,calls=0,scheduled=0,cancelled=0,playback=false;
  const timers=new Map();
  const p={isConnected:true,_v41:{screenPowerSettings:()=>({minutes:5,keepWhileMusic:true})},
    _sharedConfig:{settings:{screen_entity:'switch.screen'}},screenState:()=> 'on',
    mediaActive:()=>playback,sendScreenService(){++calls;}};
  const clock={now:()=>now,schedule(fn,delay){timers.set(++scheduled,{fn,at:now+delay});return scheduled;},
    cancel(id){++cancelled;timers.delete(id);}};
  const power=installLockScreenPower(p,()=>true,clock);
  const advance=ms=>{now+=ms;for(const [i,timer] of timers){if(timer.at<=now){timers.delete(i);timer.fn();}}};
  power.sync();
  for(let i=0;i<50;i++){++now;power.sync();}
  const beforeActivity=[scheduled,cancelled];
  power.activity();
  advance(300000-50);
  const stillOn=calls===0;
  playback=true;
  advance(50);
  const keptOnForMusic=calls===0;
  playback=false;power.sync();
  advance(300000);power.sync();advance(300000);
  power.destroy();
  return {beforeActivity,stillOn,keptOnForMusic,calls,timers:timers.size};
};
""")
                    self.assertEqual({'beforeActivity':[1,0],'stillOn':True,'keptOnForMusic':True,
                                      'calls':1,'timers':0},page.evaluate('checkScreenDeadline()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def real_mdi_fixture(self,page):
        # Actual shipped MDI renderer and vector data, including offline runs.
        if OFFLINE:
            data=(FRONT/'vega-mdi-data.js').read_text()
            data=re.sub(r'\bexport\s+(?=(?:function|const|class|async))','',data)
            icons=(FRONT/'vega-icons.js').read_text()
            icons=re.sub(r'^import .*?;\s*$', '', icons, flags=re.MULTILINE)
            icons=re.sub(r'\bexport\s+(?=(?:function|const|class|async))','',icons)
            page.evaluate('(src)=>new Function(src)()',data+'\nconst DATA_READY=MDI_READY;\n'+icons.replace('const MDI_READY = DATA_READY','const ICON_READY = DATA_READY')+'\nwindow.testMDI=mdiIconMarkup;')
        else:
            page.evaluate("async()=>{window.testMDI=(await import('/vega_home_static/vega-icons.js')).mdiIconMarkup;}")
        page.evaluate("""()=>{const p=vegaFixture.panel;p.deviceIconName=d=>'mdi:'+({'switch':'television','light':'lightbulb','fan':'fan','media_player':'speaker'}[d.entity_id.split('.')[0]]||'television');p.deviceIcon=d=>testMDI(p.deviceIconName(d),{rotor:d.entity_id.startsWith('fan.')});}""")
        if OFFLINE:
            self.load_editor_module(page,'vega-panel.js','',"""window.testPanelPrototype=customElements.get('vega-home').prototype;""")
        else:
            page.evaluate("window.testPanelPrototype=customElements.get('vega-home').prototype")
        page.evaluate("""()=>{const p=vegaFixture.panel;p.tapDevice=testPanelPrototype.tapDevice;p.openDevicePopup=testPanelPrototype.openDevicePopup;p.getDevice=()=>window.testDevice;}""")

    def glyph_card(self,page,entity,on=True):
        page.evaluate("""([id,on])=>{const f=vegaFixture,p=f.panel,r=f.root;window.testDevice={entity_id:id};
          if(!f.state[id])f.state[id]={entity_id:id,state:on?'on':'off',attributes:{supported_features:0}};
          f.state[id].state=on?'on':'off';const card=r.querySelector('.tiles .v41-card');card.classList.toggle('on',on);card.classList.add('device-type-'+id.split('.')[0]);
          const button=card.querySelector('.symbol');button.dataset.deviceToggle='0';button.innerHTML=p.deviceIcon(testDevice)+'<span class="vega-icon-warning" aria-hidden="true"></span>';
          window.testCard=card;window.testButton=button;window.testGlyph=button.querySelector('[data-mdi]');window.testRotor=button.querySelector('.vega-fan-rotor');
          if(!testGlyph)throw Error('Missing real MDI icon');window.testGlyphRect=testGlyph.getBoundingClientRect().toJSON();
        }""",[entity,on])

    def test_mdi_glyph_identity_and_path(self):
        """A real MDI node and its native controls survive both directions."""
        for engine in self.engines:
            for on in (True,False):
                with self.subTest(engine=engine,on=on):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        self.real_mdi_fixture(page);self.glyph_card(page,'switch.test',on)
                        page.evaluate("""()=>{const r=vegaFixture.root,p=vegaFixture.panel;for(const id of ['content','room-menu','room-menu-toggle']){if(!r.getElementById(id)){const n=document.createElement('div');n.id=id;n.hidden=true;r.append(n);}}testPanelPrototype.bindEvents.call(p);}""")
                        page.locator('.tiles .v41-card .detail').first.click();self.settled(page)
                        self.assertTrue(page.evaluate('testGlyph===vegaFixture.root.querySelector(".ap-binary-thumb [data-mdi]")'))
                        self.assertTrue(page.evaluate('testCard===vegaFixture.root.querySelector(".vega-morph-card") && testCard.contains(testButton)'))
                        page.evaluate('()=>{vegaFixture.state["switch.test"].state=vegaFixture.state["switch.test"].state==="on"?"off":"on";vegaFixture.popup.onHass()}')
                        self.assertTrue(page.evaluate('testGlyph===vegaFixture.root.querySelector(".ap-binary-thumb [data-mdi]")'))
                        page.wait_for_timeout(190)
                        page.evaluate('vegaFixture.popup.close()');self.settled(page)
                        self.assertTrue(page.evaluate('testGlyph===testButton.querySelector("[data-mdi]") && testButton.firstElementChild===testGlyph'))
                        self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-glyph-flight,.vega-glyph-badge-flight,.vega-glyph-slot,.vega-glyph-clip").length'))
                        self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_mdi_glyph_continuous_frames(self):
        """Seek the Surface group; compare the same glyph center to eased card progress."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'switch.test',False)
                    page.evaluate('()=>{window.nativeRAF=requestAnimationFrame.bind(window)}')
                    page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                    for opening in (True,False):
                        frames=page.evaluate("""async opening=>{const r=vegaFixture.root,aa=[],orig=Element.prototype.animate;
                          Element.prototype.animate=function(...args){const a=orig.apply(this,args);aa.push(a);return a;};
                          try{opening?vegaFixture.panel.tapDevice(0,testCard):vegaFixture.popup.close();}finally{Element.prototype.animate=orig;}
                          aa.forEach(a=>a.pause());await Promise.all(aa.map(a=>a.ready));const out=[];
                          for(const f of [0,.15,.25,.4,.55,.75,1]){aa.forEach(a=>a.currentTime=a.effect.getTiming().duration*f);await new Promise(nativeRAF);
                            const g=testGlyph.getBoundingClientRect(),carrier=r.querySelector('.vega-glyph-flight'),c=testCard.getBoundingClientRect();
                            out.push({same:carrier?.contains(testGlyph)||false,count:r.querySelectorAll('[data-mdi="television"]').length,x:g.x+g.width/2,y:g.y+g.height/2,w:g.width,h:g.height,cx:c.x+c.width/2,cy:c.y+c.height/2});}
                          aa.forEach(a=>a.finish());return out;}""",opening)
                        self.assertTrue(all(f['same'] and f['count']==1 for f in frames),frames)
                        start,end=frames[0],frames[-1]
                        axis='cx' if abs(end['cx']-start['cx'])>abs(end['cy']-start['cy']) else 'cy'
                        for f in frames:
                            p=(f[axis]-start[axis])/(end[axis]-start[axis])
                            self.assertAlmostEqual(f['x'],start['x']+(end['x']-start['x'])*p,delta=2)
                            self.assertAlmostEqual(f['y'],start['y']+(end['y']-start['y'])*p,delta=2)
                            self.assertAlmostEqual(f['w'],f['h'],delta=1)
                        self.settled(page)
                    self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_mdi_glyph_layout_fallbacks(self):
        for engine in self.engines:
            for entity,selector in [('light.color','.ap-header-light-icon'),('light.dimmer','.ap-dimmer-glyph'),('fan.test','.ap-binary-thumb')]:
                with self.subTest(engine=engine,entity=entity):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        self.real_mdi_fixture(page);self.glyph_card(page,entity)
                        page.evaluate('()=>vegaFixture.panel.tapDevice(0,testCard)');self.settled(page)
                        if selector:self.assertTrue(page.evaluate('s=>vegaFixture.root.querySelector(s).contains(testGlyph)',selector))
                        else:self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                        if entity.startswith('fan.'):self.assertTrue(page.evaluate('testRotor.contains(testGlyph)'))
                        page.evaluate('vegaFixture.popup.close()');self.settled(page)
                        self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_mdi_glyph_interrupt_and_color_return(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'switch.test')
                    page.evaluate('vegaFixture.panel.tapDevice(0,testCard)');page.wait_for_timeout(100)
                    page.evaluate('vegaFixture.popup.close()');page.wait_for_timeout(80)
                    page.evaluate('vegaFixture.panel.tapDevice(0,testCard)');self.settled(page)
                    self.assertTrue(page.evaluate('testGlyph===vegaFixture.root.querySelector(".ap-binary-thumb [data-mdi]")'))
                    page.evaluate('vegaFixture.popup.close()');self.settled(page)
                    self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                    page.evaluate('()=>{vegaFixture.panel.tapDevice(0,testCard);vegaFixture.state["switch.test"].state="off";vegaFixture.popup.onHass()}');self.settled(page)
                    self.assertTrue(page.evaluate('testGlyph===vegaFixture.root.querySelector(".ap-binary-thumb [data-mdi]") && vegaFixture.root.querySelector(".ap-binary-toggle").getAttribute("aria-checked")==="false"'))
                    page.evaluate('vegaFixture.popup.close()');self.settled(page)
                    self.glyph_card(page,'light.color');page.evaluate('vegaFixture.panel.tapDevice(0,testCard)');self.settled(page)
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".ap-header-light-icon").contains(testGlyph)'))
                    page.evaluate("""()=>{const r=vegaFixture.root;const btn=r.querySelector('[data-action="open-color"]');if(!btn)throw Error('no color view control');btn.click()}""")
                    self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                    page.evaluate("vegaFixture.root.querySelector('.ap-back').click()")
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".ap-header-light-icon").contains(testGlyph)'))
                    page.evaluate('vegaFixture.popup.close()');self.settled(page)
                    self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                    self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-glyph-slot,.vega-glyph-flight,.vega-glyph-badge-flight").length'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_mdi_fan_phase_and_rotor_batch(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'fan.test')
                    page.evaluate("""()=>{const p=vegaFixture.panel;for(const k of ['syncFanRotor','clearFanMotion','pruneFanRotors'])p[k]=testPanelPrototype[k];p.syncFanRotor(testRotor,'on');window.phase=()=>testRotor.getAnimations().find(a=>a.animationName==='vega-fan-rotor')?.currentTime;window.beforePhase=phase();}""")
                    page.evaluate('vegaFixture.panel.tapDevice(0,testCard)');self.settled(page)
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".ap-binary-thumb").contains(testRotor) && testRotor.contains(testGlyph)'))
                    self.assertGreater(page.evaluate('phase()'),page.evaluate('beforePhase'))
                    page.evaluate('vegaFixture.popup.close()');self.settled(page)
                    self.assertTrue(page.evaluate('testButton.contains(testRotor)'))
                    # Isolate the pruning cost: 40 unchanged rotors, plus one
                    # detached entry. Count root membership checks, not FPS.
                    count=page.evaluate("""()=>{const p=vegaFixture.panel,r=vegaFixture.root;const nodes=Array.from({length:40},()=>document.createElement('span'));r.append(...nodes);p._fanRotors=new Map(nodes.map(n=>[n,{state:'on'}]));const stale=document.createElement('span');let canceled=0;p._fanRotors.set(stale,{state:'off',animation:{cancel(){canceled++}}});let checks=0;const contains=r.contains.bind(r);r.contains=n=>{checks++;return contains(n)};p.pruneFanRotors();for(const n of nodes)p.syncFanRotor(n,'on');const out={checks,canceled,size:p._fanRotors.size};delete r.contains;nodes.forEach(n=>n.remove());p.pruneFanRotors();return out;}""")
                    self.assertEqual({'checks':41,'canceled':1,'size':40},count)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_mdi_fan_coast_and_repeated_cleanup(self):
        """The actual rotor retains a coast effect and repeated zero-motion handoffs clean up."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'fan.test')
                    page.evaluate("""()=>{const p=vegaFixture.panel;for(const k of ['syncFanRotor','clearFanMotion','pruneFanRotors'])p[k]=testPanelPrototype[k];p.syncFanRotor(testRotor,'on');}""")
                    page.wait_for_timeout(100)
                    page.evaluate("""()=>{const p=vegaFixture.panel;p.syncFanRotor(testRotor,'off');testCard.classList.remove('on');vegaFixture.state['fan.test'].state='off';window.coastEffect=p._fanRotors.get(testRotor).animation;window.beforeCoast=coastEffect.currentTime;}""")
                    page.evaluate('vegaFixture.panel.tapDevice(0,testCard)');self.settled(page)
                    self.assertTrue(page.evaluate('testRotor.contains(testGlyph)&&vegaFixture.panel._fanRotors.get(testRotor).animation===coastEffect'))
                    self.assertGreater(page.evaluate('coastEffect.currentTime'),page.evaluate('beforeCoast'))
                    page.evaluate('vegaFixture.popup.close()');self.settled(page)
                    self.assertTrue(page.evaluate('testButton.contains(testRotor) && vegaFixture.panel._fanRotors.get(testRotor).animation===coastEffect'))
                    page.emulate_media(reduced_motion='reduce')
                    page.evaluate("""()=>{const p=vegaFixture.panel;for(let i=0;i<50;i++){p.tapDevice(0,testCard);vegaFixture.popup.close();}p.pruneFanRotors();}""")
                    self.assertTrue(page.evaluate('testButton.contains(testRotor) && testRotor.contains(testGlyph)'))
                    self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-glyph-slot,.vega-glyph-flight,.vega-glyph-badge-flight,.vega-morph-slot,.vega-morph-stage").length'))
                    self.assertEqual(1,page.evaluate('vegaFixture.panel._fanRotors.size'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_mdi_media_fallback_and_artwork(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'media_player.test')
                    self.load_editor_module(page,'vega-media.js','',"""
const p=vegaFixture.panel;
p._hass.states['media_player.test'].state='playing';p._hass.states['media_player.test'].attributes={media_title:'Track',media_duration:100,media_position:10,volume_level:0.5,supported_features:0};
Object.assign(p,{escape:String,mediaEntityID:d=>d.entity_id,mediaLimited:()=>false,deviceKind:()=> 'homepod',mediaArtwork:()=>window.fixtureArt||'',musicAvailable:()=>false});
p._media=installVegaMedia(p);p._media.open(testDevice,testCard);
""")
                    self.settled(page)
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".am-fallback").contains(testGlyph)'))
                    page.evaluate("""()=>{window.fixtureArt='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="50" height="50"><rect width="50" height="50" fill="red"/></svg>');vegaFixture.panel._media.onHass()}""")
                    page.wait_for_function('!vegaFixture.root.querySelector(".am-cover").hidden',timeout=3000)
                    self.assertTrue(page.evaluate('testButton.contains(testGlyph) && vegaFixture.root.querySelector(".am-fallback").hidden'))
                    page.evaluate('window.fixtureArt="";vegaFixture.panel._media.onHass()')
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".am-fallback").contains(testGlyph)'))
                    page.evaluate('vegaFixture.panel._media.close()');self.settled(page)
                    self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_mdi_single_painted_glyph_pixels(self):
        """A-B verifies the traveling glyph paints; B-C detects a second glyph."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'switch.test')
                    page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                    page.evaluate("""async()=>{const aa=[],orig=Element.prototype.animate;Element.prototype.animate=function(...args){const a=orig.apply(this,args);aa.push(a);return a;};try{vegaFixture.panel.tapDevice(0,testCard)}finally{Element.prototype.animate=orig}aa.forEach(a=>a.pause());await Promise.all(aa.map(a=>a.ready));aa.forEach(a=>a.currentTime=a.effect.getTiming().duration*.25);window.glyphTestAnimations=aa;}""")
                    a=Image.open(io.BytesIO(page.screenshot(animations='allow'))).convert('RGB')
                    page.evaluate('testGlyph.style.visibility="hidden"')
                    b=Image.open(io.BytesIO(page.screenshot(animations='allow'))).convert('RGB')
                    page.evaluate('()=>vegaFixture.root.querySelectorAll("[data-mdi=television]").forEach(n=>n.style.visibility="hidden")')
                    c=Image.open(io.BytesIO(page.screenshot(animations='allow'))).convert('RGB')
                    self.assertIsNotNone(ImageChops.difference(a,b).getbbox())
                    self.assertIsNone(ImageChops.difference(b,c).getbbox())
                    page.evaluate('testGlyph.style.removeProperty("visibility");glyphTestAnimations.forEach(a=>a.finish())');self.settled(page)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_original_card_and_fan_background_suspension(self):
        """2.1: one actual card node, no cloned surface, wallpaper-only rest, CSS+WAAPI paused."""
        for engine in self.engines:
            for theme in ('light','dark'):
                with self.subTest(engine=engine,theme=theme):
                    ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                    try:
                        page.evaluate('''theme=>{const r=vegaFixture.root;r.host.dataset.theme=theme;
                          const cards=r.querySelectorAll('.tiles .v41-card');window.originalCard=cards[0];window.originalButton=cards[0].querySelector('button');
                          window.originalRect=cards[0].getBoundingClientRect().toJSON();
                          cards[1].classList.add('on','device-type-fan');cards[1].querySelector('.symbol').innerHTML='<span class="vega-fan-rotor"><span class="vega-device-glyph">Fan</span></span>';
                          window.rotor=cards[1].querySelector('.vega-fan-rotor');
                          window.coast=cards[2].animate([{transform:'rotate(0deg)'},{transform:'rotate(360deg)'}],{duration:5000,iterations:Infinity});
                        }''',theme)
                        page.wait_for_timeout(80)
                        page.evaluate('vegaFixture.open("color")');self.settled(page)
                        state=page.evaluate('''()=>{const r=vegaFixture.root,a=r.querySelector('.app'),card=r.querySelector('.vega-morph-card'),target=r.querySelector('.ap-dialog'),slot=r.querySelector('.vega-morph-slot');return {
                          same:card===originalCard,button:card.contains(originalButton),slots:r.querySelectorAll('.vega-morph-slot').length,faces:r.querySelectorAll('.vega-transition-face').length,
                          backdrop:getComputedStyle(r.querySelector('.vega-modal-backdrop')).backdropFilter,wall:getComputedStyle(r.querySelector('.vega-wallpaper-blur')).filter,app:getComputedStyle(a).filter,
                          layers:[...a.children].filter(n=>!n.matches('.vega-wallpaper-plane,.vega-wallpaper-cover')).map(n=>[getComputedStyle(n).visibility,getComputedStyle(n).opacity]),
                          rotor:getComputedStyle(window.rotor).animationPlayState,coast:window.coast.playState,coastTime:window.coast.currentTime,slot:slot.getBoundingClientRect().toJSON(),rect:card.getBoundingClientRect().toJSON(),target:target.getBoundingClientRect().toJSON(),targetColor:getComputedStyle(target).backgroundColor};}''')
                        self.assertTrue(state['same'] and state['button'],state)
                        self.assertEqual((state['slots'],state['faces']),(1,0))
                        self.assertEqual((state['backdrop'],state['wall'],state['app']),('none','blur(18px)','none'))
                        self.assertTrue(all(x==['hidden','1'] for x in state['layers']),state)
                        self.assertEqual((state['rotor'],state['coast']),('paused','paused'))
                        self.assertEqual(state['targetColor'],'rgba(0, 0, 0, 0)')
                        for edge in ('x','y','width','height'):
                            self.assertAlmostEqual(state['rect'][edge],state['target'][edge],delta=1)
                            self.assertAlmostEqual(state['slot'][edge],page.evaluate('window.originalRect')[edge],delta=1)
                        page.wait_for_timeout(180)
                        self.assertAlmostEqual(state['coastTime'],page.evaluate('window.coast.currentTime'),delta=1)
                        # HA changes must not show dashboard or replace the shell.
                        page.evaluate('vegaFixture.push("light.color",77)')
                        self.assertTrue(page.evaluate('originalCard===vegaFixture.root.querySelector(".vega-morph-card")'))
                        page.evaluate('vegaFixture.popup.close()');self.settled(page)
                        self.assertTrue(page.evaluate('originalCard===vegaFixture.root.querySelector(".tiles .v41-card")&&originalCard.contains(originalButton)'))
                        self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-morph-slot,.vega-morph-stage").length'))
                        self.assertEqual('running',page.evaluate('window.coast.playState'))
                        self.assertEqual('running',page.evaluate('getComputedStyle(window.rotor).animationPlayState'))
                        self.assertEqual('0',page.evaluate('getComputedStyle(vegaFixture.root.querySelector(".vega-wallpaper-cover")).opacity'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_original_media_card_and_missing_slot(self):
        """Media is also the original card; removing its slot cannot resurrect stale tiles."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-media.js','',"""
const p=vegaFixture.panel,r=vegaFixture.root;r.host.dataset.theme='dark';
p._hass.states['media_player.test']={entity_id:'media_player.test',state:'playing',attributes:{media_title:'Track',media_duration:100,media_position:10,volume_level:0.5,supported_features:0}};
Object.assign(p,{escape:String,mediaEntityID:d=>d.entity_id,mediaLimited:()=>false,deviceIconName:()=> 'mdi:speaker',mediaArtwork:()=>'',musicAvailable:()=>false});
p._media=installVegaMedia(p);window.mediaCard=r.querySelector('.tiles .v41-card');p._media.open({entity_id:'media_player.test'},mediaCard);
""")
                    self.settled(page)
                    self.assertTrue(page.evaluate('mediaCard===vegaFixture.root.querySelector(".vega-morph-card")'))
                    self.assertEqual('rgba(0, 0, 0, 0)',page.evaluate('getComputedStyle(vegaFixture.root.querySelector(".am-dialog")).backgroundColor'))
                    self.assertEqual('blur(16px)',page.evaluate('getComputedStyle(vegaFixture.root.querySelector(".vega-wallpaper-blur")).filter'))
                    page.evaluate('vegaFixture.root.querySelector(".vega-morph-slot").remove();vegaFixture.panel._media.close()');self.settled(page)
                    self.assertFalse(page.evaluate('mediaCard.isConnected'))
                    self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-morph-slot,.vega-morph-stage").length'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_tile_operating_values(self):
        """Tile labels use real entity capabilities; icon overrides do not grant capabilities."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-panel.js','',"""
const proto=VegaHomePanel.prototype;
window.labels=()=>{
 const p={t:key=>({'tile.on':'On','tile.off':'Off','tile.playing':'Playing','tile.notPlaying':'Not playing'}[key]||key),deviceKind:d=>d.kind,stateOf:d=>({state:d.on?'on':'off',attributes:d.attrs})};
 const cases=[['light.a','light',true,{brightness:26}],['light.a','light',true,{brightness:128}],['light.a','light',false,{brightness:128}],['light.a','light',true,{}],['light.a','light',true,{brightness:128,supported_color_modes:['onoff']}],['fan.a','fan',true,{percentage:40}],['fan.a','fan',true,{preset_mode:'Low',preset_modes:['Low','High']}],['fan.a','fan',false,{percentage:40}],['fan.a','fan',true,{}],['switch.a','light',true,{brightness:128}],['switch.a','fan',false,{percentage:80}],['light.a','switch',true,{brightness:255}],['media_player.a','homepod',true,{}]];
 return cases.map(([entity_id,kind,on,attrs])=>proto.tileStatus.call(p,{entity_id,kind,on,attrs},{on,unavailable:false}));
};
""")
                    self.assertEqual(['10%','50%','Off','On','On','40%','Low','Off','On','On','Off','100%','Playing'],page.evaluate('labels()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_dimmer_blur_and_fill_are_stable(self):
        for engine in self.engines:
            for light in ('light','color'):
                with self.subTest(engine=engine, light=light):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        page.evaluate('(light)=>vegaFixture.open(light)',light)
                        self.settled(page)
                        b=page.evaluate('vegaFixture.backdrop()')
                        self.assertEqual('none',b['blur'])
                        self.assertEqual('wallpaper',b['mode'])
                        self.assertEqual('blur(18px)',page.evaluate('getComputedStyle(vegaFixture.root.querySelector(".vega-wallpaper-blur")).filter'))
                        overlay=page.locator('div#host').evaluate_handle('el=>el.shadowRoot.querySelector(".vega-modal-backdrop")')
                        background=[]
                        for v in (10,25,40,55,70,85,100):
                            page.evaluate('v=>vegaFixture.drag(v)',v)
                            page.wait_for_timeout(60)
                            # screenshot only an area away from the slider/dialog
                            background.append(page.screenshot(clip={'x':0,'y':0,'width':90,'height':90}))
                            self.assertAlmostEqual(page.evaluate('vegaFixture.value()'),v,delta=1)
                            self.assertTrue(page.evaluate('vegaFixture.fill().startsWith("matrix")'))
                        self.assertTrue(all(s==background[0] for s in background), 'The dimmer changed the background pixels')
                        self.assertFalse(errors,errors)
                    finally: ctx.close()

    def test_two_drags_while_first_service_is_pending(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True)
                try:
                    page.evaluate('vegaFixture.open("light")')
                    self.settled(page)
                    page.evaluate('vegaFixture.data.delay=true')
                    page.evaluate('vegaFixture.drag(30,1)')
                    page.wait_for_function('vegaFixture.data.calls.length === 1')
                    page.evaluate('vegaFixture.drag(81,2)')
                    self.assertEqual(1,page.evaluate('vegaFixture.data.calls.length'))
                    self.assertAlmostEqual(81,page.evaluate('vegaFixture.value()'),delta=1)
                    # Old HA event and ACK must never move the fill back to 30%.
                    page.evaluate('vegaFixture.push("light.dimmer",30)')
                    self.assertAlmostEqual(81,page.evaluate('vegaFixture.value()'),delta=1)
                    page.wait_for_timeout(100)
                    page.evaluate('vegaFixture.resolve()')
                    page.wait_for_function('vegaFixture.data.calls.length===2')
                    self.assertEqual(81,page.evaluate('vegaFixture.data.calls[1].payload.brightness_pct'))
                    page.evaluate('vegaFixture.push("light.dimmer",30)')
                    self.assertAlmostEqual(81,page.evaluate('vegaFixture.value()'),delta=1)
                    page.evaluate('vegaFixture.resolve()')
                    page.evaluate('vegaFixture.push("light.dimmer",81)')
                    page.wait_for_timeout(80)
                    self.assertAlmostEqual(81,page.evaluate('vegaFixture.value()'),delta=1)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_other_device_popups_use_wallpaper_blur(self):
        for engine in self.engines:
            for popup in ('switch','climate'):
                with self.subTest(engine=engine,popup=popup):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        page.evaluate('p=>vegaFixture.open(p)',popup)
                        self.settled(page)
                        state=page.evaluate('vegaFixture.backdrop()')
                        self.assertEqual('none',state['blur'])
                        self.assertEqual('wallpaper',state['mode'])
                        self.assertEqual('blur(18px)',page.evaluate('getComputedStyle(vegaFixture.root.querySelector(".vega-wallpaper-blur")).filter'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_backdrop_owner_handoff_and_unmount(self):
        """Camera, speaker and settings handoffs must not create extra backdrops."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.evaluate('vegaFixture.open("light")')
                    self.settled(page)
                    identity=page.evaluate('''() => {
                      const root=vegaFixture.root;
                      const backdrop=root.querySelector('.vega-modal-backdrop');
                      window._vegaTestBackdrop=backdrop;
                      return root.querySelectorAll('.vega-modal-backdrop').length;
                    }''')
                    self.assertEqual(1,identity)
                    for popup in ('camera','speaker','settings'):
                        page.evaluate('(name) => vegaFixture.panel._surface.open(name,18)',popup)
                        state=page.evaluate('''() => ({
                          same: vegaFixture.root.querySelector('.vega-modal-backdrop') === window._vegaTestBackdrop,
                          count: vegaFixture.root.querySelectorAll('.vega-modal-backdrop').length,
                          filter: getComputedStyle(window._vegaTestBackdrop).backdropFilter,
                          visible: !window._vegaTestBackdrop.hidden,
                        })''')
                        self.assertTrue(state['same'],popup)
                        self.assertEqual(1,state['count'],popup)
                        self.assertEqual('none',state['filter'],popup)
                        self.assertTrue(state['visible'],popup)
                    for popup in ('settings','speaker','camera'):
                        page.evaluate('(name) => vegaFixture.panel._surface.close(name)',popup)
                    self.assertTrue(page.evaluate('!window._vegaTestBackdrop.hidden'))
                    page.evaluate('vegaFixture.popup.close()')
                    self.settled(page)
                    self.assertTrue(page.evaluate('window._vegaTestBackdrop.hidden'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_dimmer_power_and_slider_are_independent(self):
        """Power starts inside the track; a slider gesture crossing it never toggles."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'light.dimmer',False)
                    page.evaluate("""()=>{const f=vegaFixture;f.panel.lastDeviceSettings=()=>({state:'on',attributes:{brightness:166}});f.panel.restoreDevice=testPanelPrototype.restoreDevice;f.panel.tapDevice(0,testCard)}""")
                    self.settled(page)
                    power=page.locator('.ap-dimmer-power');shell=page.locator('.ap-brightness-shell');r=shell.bounding_box();b=power.bounding_box()
                    self.assertTrue(page.evaluate('testGlyph===vegaFixture.root.querySelector(".ap-dimmer-glyph [data-mdi]")'))
                    self.assertGreaterEqual(b['height'],44);self.assertGreaterEqual(b['y'],r['y']);self.assertLessEqual(b['y']+b['height'],r['y']+r['height']+.1)
                    self.assertEqual(65,page.evaluate('vegaFixture.value()'))
                    self.assertEqual(0,page.evaluate('new DOMMatrix(vegaFixture.fill()).d'))
                    self.assertEqual('false',power.get_attribute('aria-pressed'))
                    power.click();page.wait_for_timeout(40)
                    self.assertEqual([{'domain':'light','action':'turn_on','payload':{'entity_id':'light.dimmer','brightness':166}}],page.evaluate('vegaFixture.data.calls'))
                    self.assertEqual('true',power.get_attribute('aria-pressed'))
                    self.assertAlmostEqual(.65,page.evaluate('new DOMMatrix(vegaFixture.fill()).d'),delta=.01)
                    page.evaluate("""()=>{const f=vegaFixture;f.state['light.dimmer'].state='on';f.push('light.dimmer',65);}""")
                    page.mouse.move(r['x']+r['width']/2,r['y']+r['height']*.3);page.mouse.down()
                    page.mouse.move(b['x']+b['width']/2,b['y']+b['height']/2,steps=8);page.mouse.up();page.wait_for_timeout(40)
                    calls=page.evaluate('vegaFixture.data.calls');self.assertEqual(2,len(calls),calls)
                    self.assertEqual('turn_on',calls[-1]['action']);self.assertIn('brightness_pct',calls[-1]['payload'])
                    self.assertTrue(page.evaluate('!vegaFixture.root.querySelector(".ap-overlay").hidden'))
                    power.focus();page.keyboard.press('Space');page.wait_for_timeout(40)
                    calls=page.evaluate('vegaFixture.data.calls');self.assertEqual(3,len(calls),calls);self.assertEqual('turn_off',calls[-1]['action']);self.assertNotIn('brightness_pct',calls[-1]['payload'])
                    self.settled(page);self.assertTrue(page.evaluate('testButton.contains(testGlyph)'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_dimmer_fill_off_preview_and_endpoints(self):
        for engine in self.engines:
            for anchor in (True,False):
                with self.subTest(engine=engine,anchor=anchor):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        page.evaluate("""anchor=>{const f=vegaFixture;f.state['light.dimmer'].state='off';f.panel.lastDeviceSettings=()=>({attributes:{brightness:166}});f.popup.open({entity_id:'light.dimmer'},anchor?f.root.querySelector('.v41-card'):null)}""",anchor);self.settled(page)
                        self.assertEqual(0,page.evaluate('new DOMMatrix(vegaFixture.fill()).d'))
                        self.assertEqual(65,page.evaluate('vegaFixture.value()'))
                        page.evaluate("""()=>{const f=vegaFixture,s=f.root.querySelector('.ap-brightness-shell'),r=s.getBoundingClientRect();s.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:7,button:0,clientY:r.top+10}));}""")
                        self.assertGreater(page.evaluate('new DOMMatrix(vegaFixture.fill()).d'),.8)
                        page.evaluate("""()=>vegaFixture.root.querySelector('.ap-brightness-shell').dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerId:7}))""")
                        self.assertEqual(0,page.evaluate('new DOMMatrix(vegaFixture.fill()).d'))
                        self.assertEqual([],page.evaluate('vegaFixture.data.calls'))
                        page.evaluate("vegaFixture.state['light.dimmer'].state='on'")
                        for v in (1,35,100):
                            page.evaluate('v=>vegaFixture.push("light.dimmer",v)',v)
                            self.assertAlmostEqual(v/100,page.evaluate('new DOMMatrix(vegaFixture.fill()).d'),delta=.01)
                            self.assertEqual('true',page.locator('.ap-dimmer-power').get_attribute('aria-pressed'))
                        page.evaluate("vegaFixture.state['light.dimmer'].state='unavailable';vegaFixture.popup.onHass()")
                        self.assertTrue(page.locator('.ap-dimmer-power').is_disabled())
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_climate_text_handoff_metrics(self):
        """The same text Range must retain tabular figures and its card-relative geometry."""
        for engine in self.engines:
            for compact,theme,value in ((False,'dark','28.0°'),(True,'light','28.0°'),(False,'light','18.1°'),(True,'dark','30.8°'),(False,'dark','—°')):
                with self.subTest(engine=engine,compact=compact,theme=theme,value=value):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        page.evaluate("""([compact,theme,value])=>{const f=vegaFixture,r=f.root;r.host.dataset.theme=theme;window.origin=r.querySelector('.v41-card');origin.classList.add('device-type-climate','on');origin.classList.toggle('is-compact',compact);origin.dataset.hvacMode='heat';origin.querySelector('.symbol').outerHTML='<button type="button" class="vega-icon-toggle vega-climate-toggle"><span class="climate-current">28.0°</span></button>';window.temp=origin.querySelector('.climate-current');temp.textContent=value;if(value==='—°')origin.classList.add('unavailable');window.nativeRAF=requestAnimationFrame.bind(window);window.measureTemp=()=>{const range=document.createRange();range.selectNodeContents(temp);const a=range.getBoundingClientRect(),b=origin.getBoundingClientRect(),s=getComputedStyle(temp);return {width:a.width,x:a.x-b.x,y:a.y-b.y,font:s.fontVariantNumeric,size:s.fontSize,weight:s.fontWeight,spacing:s.letterSpacing};};}""",[compact,theme,value])
                        home=page.evaluate('measureTemp()')
                        page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                        for opening in (True,False):
                            page.evaluate("""async opening=>{const native=Element.prototype.animate;window.handles=[];Element.prototype.animate=function(...args){const a=native.apply(this,args);handles.push(a);return a;};try{opening?vegaFixture.open('climate'):vegaFixture.popup.close();}finally{Element.prototype.animate=native;}handles.forEach(a=>a.pause());await Promise.all(handles.map(a=>a.ready));handles.forEach(a=>a.currentTime=a.effect.getTiming().duration*(opening?0:1));await new Promise(nativeRAF);}""",opening)
                            m=page.evaluate('measureTemp()');self.assertEqual(home['font'],m['font'],m)
                            for key in ('width','x','y'):self.assertAlmostEqual(home[key],m[key],delta=1,msg=str((home,m)))
                            page.evaluate('handles.forEach(a=>a.finish())');self.settled(page)
                        self.assertTrue(page.evaluate('origin.contains(temp) && !origin.classList.contains("vega-morph-card")'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_partial_scroll_card_morph_and_clip(self):
        """Clip is independent of the full card rect, including flying MDI."""
        for engine in self.engines:
            for edge,fraction,on in (('top',.25,False),('top',.75,True),('bottom',.25,True),('bottom',.75,False),('top','one',False),('bottom','one',True)):
                with self.subTest(engine=engine,edge=edge,fraction=fraction,on=on):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        self.real_mdi_fixture(page);self.glyph_card(page,'switch.test',on)
                        geo=page.evaluate("""([edge,fraction])=>{const f=vegaFixture,r=f.root,grid=r.querySelector('.tiles');const port=document.createElement('div');port.style.cssText='position:absolute;left:0;top:100px;width:100%;height:300px;overflow:auto';grid.before(port);port.append(grid);grid.style.height='700px';window.port=port;r.querySelector('.app').style.setProperty('--v41-wallpaper-image','repeating-linear-gradient(45deg,#111 0 8px,#eee 8px 16px)');const a=testCard.getBoundingClientRect(),cut=fraction==='one'?1:a.height*fraction;if(edge==='top')port.scrollTop=a.top-port.getBoundingClientRect().top+cut;else port.style.height=(a.top-port.getBoundingClientRect().top+a.height-cut)+'px';window.nativeRAF=requestAnimationFrame.bind(window);return {card:testCard.getBoundingClientRect().toJSON(),port:port.getBoundingClientRect().toJSON(),scroll:port.scrollTop};}""",[edge,fraction])
                        self.assertGreater(geo['card']['height'],0)
                        page.wait_for_timeout(200)
                        def shot():return Image.open(io.BytesIO(page.screenshot(animations='allow'))).convert('RGB')
                        def diff(a,b,roi):return sum(ImageStat.Stat(ImageChops.difference(a.crop(roi),b.crop(roi))).mean)/3
                        home=shot();r=geo['card'];b=geo['port'];vis=(int(r['left']+8),int(max(r['top'],b['top'])+6),int(r['right']-8),int(min(r['bottom'],b['bottom'])-6))
                        outside=(int(r['left']+2),int(max(0,r['top'])),int(r['right']-2),int(b['top']-1)) if edge=='top' else (int(r['left']+2),int(b['bottom']+1),int(r['right']-2),int(min(844,r['bottom'])))
                        page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                        for opening in (True,False):
                            page.evaluate("""async opening=>{const native=Element.prototype.animate;window.handles=[];Element.prototype.animate=function(...args){const a=native.apply(this,args);handles.push(a);return a;};try{opening?vegaFixture.panel.tapDevice(0,testCard):vegaFixture.popup.close();}finally{Element.prototype.animate=native;}handles.forEach(a=>a.pause());await Promise.all(handles.map(a=>a.ready));handles.forEach(a=>a.currentTime=a.effect.getTiming().duration*(opening?0:1));await new Promise(nativeRAF);}""",opening)
                            d=page.evaluate("""()=>{const r=vegaFixture.root,stage=r.querySelector('.vega-morph-stage'),glyph=r.querySelector('.vega-glyph-clip'),overlay=r.querySelector('.ap-overlay');return {same:stage?.contains(testCard)||false,rect:testCard.getBoundingClientRect().toJSON(),clip:stage&&getComputedStyle(stage).clip,glyph:glyph&&getComputedStyle(glyph).clip,overlay:getComputedStyle(overlay).clip};}""")
                            self.assertTrue(d['same'],d);self.assertIsNotNone(d['clip']);self.assertNotEqual('auto',d['clip']);self.assertEqual(d['clip'],d['glyph']);self.assertEqual(d['clip'],d['overlay'])
                            for k in ('left','top','width','height'):self.assertAlmostEqual(geo['card'][k],d['rect'][k],delta=2,msg=str((geo,d)))
                            frame=shot()
                            if vis[3]>vis[1]:self.assertLess(diff(home,frame,vis),8)
                            if outside[3]>outside[1]:self.assertLess(diff(home,frame,outside),1)
                            page.evaluate('handles.forEach(a=>a.finish())');self.settled(page)
                        self.assertEqual(geo['scroll'],page.evaluate('port.scrollTop'))
                        self.assertTrue(page.evaluate('port.contains(testCard)&&testButton.contains(testGlyph)'))
                        self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-morph-stage,.vega-morph-slot,.vega-glyph-clip").length'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_partial_nested_scroll_and_missing_anchor(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.real_mdi_fixture(page);self.glyph_card(page,'switch.test',False)
                    coords=page.evaluate("""()=>{const r=vegaFixture.root,p=vegaFixture.panel,grid=r.querySelector('.tiles');for(const id of ['content','room-menu','room-menu-toggle']){if(!r.getElementById(id)){const n=document.createElement('div');n.id=id;n.hidden=true;r.append(n);}}testPanelPrototype.bindEvents.call(p);
                    const outer=document.createElement('div'),inner=document.createElement('div');outer.style.cssText='position:absolute;left:0;top:120px;width:100%;height:100px;overflow:hidden';inner.style.cssText='height:280px;overflow:auto';grid.before(outer);outer.append(inner);inner.append(grid);grid.style.height='700px';window.testInner=inner;inner.scrollTop=80;const a=testCard.getBoundingClientRect(),b=outer.getBoundingClientRect();return {x:a.right-8,y:(Math.max(a.top,b.top)+Math.min(a.bottom,b.bottom))/2,scroll:inner.scrollTop};}""")
                    page.mouse.click(coords['x'],coords['y']);self.settled(page)
                    self.assertTrue(page.evaluate('testCard.classList.contains("vega-morph-card")&&testGlyph===vegaFixture.root.querySelector(".ap-binary-thumb [data-mdi]")'))
                    # Change the scroll while the popup is open so the original slot is completely clipped.
                    page.evaluate('testInner.scrollTop=500;vegaFixture.popup.close()');self.settled(page)
                    self.assertTrue(page.evaluate('testInner.contains(testCard)&&testButton.contains(testGlyph)'))
                    self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-morph-stage,.vega-glyph-clip,.vega-morph-slot").length'))
                    page.evaluate('vegaFixture.panel.tapDevice(0,testCard)');self.settled(page)
                    self.assertFalse(page.evaluate('testCard.classList.contains("vega-morph-card")'))
                    page.evaluate('vegaFixture.popup.close()');self.settled(page)
                    self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_delayed_ack_longer_than_preview_timeout(self):
        """A delayed first ACK must not reset an in-flight brightness intent."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True)
                try:
                    page.evaluate('vegaFixture.open("light")')
                    self.settled(page)
                    page.evaluate('vegaFixture.data.delay=true')
                    page.evaluate('vegaFixture.drag(27)')
                    page.wait_for_function('vegaFixture.data.calls.length===1')
                    page.wait_for_timeout(3850)
                    page.evaluate('vegaFixture.push("light.dimmer",10)')
                    self.assertAlmostEqual(27,page.evaluate('vegaFixture.value()'),delta=1)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_rejected_old_command_does_not_discard_latest_drag(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True)
                try:
                    page.evaluate('vegaFixture.open("light")')
                    self.settled(page)
                    page.evaluate('vegaFixture.data.delay=true')
                    page.evaluate('vegaFixture.drag(24)')
                    page.wait_for_function('vegaFixture.data.calls.length===1')
                    page.evaluate('vegaFixture.drag(78)')
                    page.evaluate('vegaFixture.reject()')
                    page.wait_for_function('vegaFixture.data.calls.length===2')
                    self.assertEqual(78,page.evaluate('vegaFixture.data.calls[1].payload.brightness_pct'))
                    self.assertAlmostEqual(78,page.evaluate('vegaFixture.value()'),delta=1)
                    page.evaluate('vegaFixture.resolve()')
                    page.evaluate('vegaFixture.push("light.dimmer",78)')
                    self.assertAlmostEqual(78,page.evaluate('vegaFixture.value()'),delta=1)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_keyboard_brightness_remains_accessible(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.evaluate('vegaFixture.open("light")')
                    self.settled(page)
                    page.evaluate('''() => {
                      const input=vegaFixture.root.querySelector('input[data-range="brightness"]');
                      input.focus();
                    }''')
                    before=page.evaluate('vegaFixture.value()')
                    page.keyboard.press('ArrowUp')
                    page.wait_for_timeout(50)
                    after=page.evaluate('vegaFixture.value()')
                    self.assertGreater(after,before)
                    self.assertTrue(page.evaluate('vegaFixture.data.calls.some(c=>c.domain==="light")'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_touch_drag_does_not_scroll_viewport(self):
        """A browser-generated touch gesture should move the dimmer, not the page."""
        if 'chromium' not in self.engines:
            self.skipTest('Chromium CDP touch injection only')
        ctx,page,errors=self.fixture('chromium',touch=True)
        try:
            page.evaluate('vegaFixture.open("light")')
            self.settled(page)
            rect=page.evaluate('''() => {
              const r=vegaFixture.root.querySelector('.ap-brightness-shell').getBoundingClientRect();
              return {left:r.left,top:r.top,width:r.width,height:r.height};
            }''')
            x=rect['left']+rect['width']/2
            high=rect['top']+rect['height']*.18
            low=rect['top']+rect['height']*.75
            cdp=ctx.new_cdp_session(page)
            for kind,y in (('touchStart',low),('touchMove',high),('touchEnd',high)):
                cdp.send('Input.dispatchTouchEvent',{
                    'type':kind,
                    'touchPoints':[] if kind=='touchEnd' else [{'x':x,'y':y,'id':5}],
                })
                page.wait_for_timeout(25)
            page.wait_for_function('vegaFixture.data.calls.length===1')
            self.assertGreater(page.evaluate('vegaFixture.value()'),75)
            self.assertEqual(0,page.evaluate('window.scrollY'))
            self.assertFalse(errors,errors)
        finally:ctx.close()

    def test_popup_fits_phone_and_wall_display(self):
        for engine in self.engines:
            for viewport in ((390,844),(800,480)):
                for light in ('light','color'):
                    with self.subTest(engine=engine,viewport=viewport,light=light):
                        ctx,page,errors=self.fixture(engine,viewport=viewport)
                        try:
                            page.evaluate('(kind) => vegaFixture.open(kind)',light)
                            self.settled(page)
                            rect=page.evaluate('''() => {
                              const r=vegaFixture.root.querySelector('.ap-dialog').getBoundingClientRect();
                              return {left:r.left,right:r.right,top:r.top,bottom:r.bottom};
                            }''')
                            self.assertGreaterEqual(rect['left'],-1)
                            self.assertLessEqual(rect['right'],viewport[0]+1)
                            self.assertGreaterEqual(rect['top'],-1)
                            self.assertLessEqual(rect['bottom'],viewport[1]+1)
                            self.assertFalse(errors,errors)
                        finally:ctx.close()

    def test_ios_wallpaper_only_blur(self):
        for engine in self.engines:
            for light in ('light','color'):
                with self.subTest(engine=engine, light=light):
                    ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                    try:
                        page.evaluate('(kind)=>vegaFixture.open(kind)',light)
                        self.settled(page)
                        state=lambda:page.evaluate('''()=>{const root=vegaFixture.root,app=root.querySelector('.app'),b=root.querySelector('.vega-modal-backdrop');return {mode:b.dataset.mode||'',blur:Number(getComputedStyle(app.querySelector('.vega-wallpaper-cover')).opacity)>0?getComputedStyle(app.querySelector('.vega-wallpaper-blur')).filter:'none',backdrop:getComputedStyle(b).backdropFilter,nested:getComputedStyle(app.querySelector('.tiles')).visibility}}''')
                        first=state()
                        self.assertEqual(first,{'mode':'wallpaper','blur':'blur(18px)','backdrop':'none','nested':'hidden'})
                        pixels=[]
                        for v in (10,25,40,55,70,85,100):
                            page.evaluate('v=>vegaFixture.drag(v)',v)
                            page.wait_for_timeout(60)
                            self.assertEqual(first,state())
                            pixels.append(page.screenshot(clip={'x':0,'y':0,'width':70,'height':70}))
                        self.assertTrue(all(p==pixels[0] for p in pixels))
                        page.evaluate('vegaFixture.panel._surface.open("confirm",18)')
                        self.assertEqual(first,state())
                        page.evaluate('vegaFixture.panel._surface.close("confirm");vegaFixture.popup.close()')
                        self.settled(page)
                        self.assertEqual(state()['blur'],'none')
                        page.evaluate('vegaFixture.open("switch")')
                        self.settled(page)
                        self.assertEqual(state()['backdrop'],'none')
                        self.assertEqual(state()['blur'],'blur(18px)')
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_wallpaper_intermediate_frames_and_original_card(self):
        """M01: sample actual animation frames, including fixed blur cover opacity, unchanged glass parent and original card."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                try:
                    # The seek experiment must not race the production watchdog.
                    # Save native RAF before freezing the JavaScript clock.
                    page.evaluate('()=>{window.__vegaNativeRAF=requestAnimationFrame.bind(window);window.__vegaNativeTimeout=setTimeout.bind(window);window.__vegaNativeClearTimeout=clearTimeout.bind(window)}')
                    page.clock.install()
                    page.clock.pause_at(page.evaluate('Date.now()+1000'))
                    def sample(opening):
                        return page.evaluate("""async opening=>{
                            const r=vegaFixture.root,app=r.querySelector('.vega-wallpaper-cover');
                            if(opening)window.motionOrigin=r.querySelector('.tiles .v41-card');
                            const animations=[],original=Element.prototype.animate;
                            Element.prototype.animate=function(...args){const a=original.apply(this,args);animations.push(a);return a;};
                            try{if(opening)vegaFixture.open('color');else vegaFixture.popup.close();}
                            finally{Element.prototype.animate=original;}
                            if(!animations.length)throw Error('No Surface animations captured');
                            try{
                                // Pause every handle before yielding, then await pause readiness.
                                animations.forEach(a=>a.pause());
                                let guard;
                                try{await Promise.race([Promise.all(animations.map(a=>a.ready)),new Promise((_,reject)=>{guard=window.__vegaNativeTimeout(()=>reject(Error('Timed out awaiting animation pause readiness')),3000);})]);}
                                finally{window.__vegaNativeClearTimeout(guard);}
                                const results=[];
                                for(const fraction of [0,.25,.5,.75,1]){
                                    animations.forEach(a=>a.currentTime=a.effect.getTiming().duration*fraction);
                                    await new Promise(window.__vegaNativeRAF);
                                    const face=r.querySelector('.vega-morph-card'),rect=face?.getBoundingClientRect();
                                    results.push({same:face===window.motionOrigin,contentOpacity:Number(getComputedStyle(r.querySelector('.tiles')).opacity),visibility:Number(getComputedStyle(app).opacity)*18,rect:rect?[rect.x,rect.y,rect.width,rect.height]:null,transform:getComputedStyle(r.querySelector('.ap-dialog')).transform,scale:((m)=>[m.a,m.b,m.c,m.d])(new DOMMatrix(getComputedStyle(r.querySelector('.ap-dialog')).transform==='none'?undefined:getComputedStyle(r.querySelector('.ap-dialog')).transform)),active:vegaFixture.panel._surface.isAnimating(),times:animations.map(a=>a.currentTime),states:animations.map(a=>a.playState)});
                                }
                                return results;
                            }finally{animations.forEach(a=>a.finish());}
                        }""",opening)
                    opening=sample(True);self.settled(page)
                    self.assertAlmostEqual(opening[0]['visibility'],0,delta=.05)
                    self.assertAlmostEqual(opening[-1]['visibility'],18,delta=.05)
                    self.assertTrue(0<opening[1]['visibility']<opening[2]['visibility']<18,opening)
                    self.assertTrue(all(all(abs(a-b)<.001 for a,b in zip(v['scale'],[1,0,0,1])) for v in opening),opening)
                    self.assertTrue(all(v['rect'] is not None and v['active'] for v in opening),opening)
                    self.assertNotEqual(opening[0]['rect'],opening[-1]['rect'],opening)
                    self.assertTrue(all(v['same'] for v in opening),opening)
                    for v in opening:self.assertAlmostEqual(v['contentOpacity'],1,delta=.001)
                    closing=sample(False);self.settled(page)
                    self.assertAlmostEqual(closing[0]['visibility'],18,delta=.05)
                    self.assertAlmostEqual(closing[-1]['visibility'],0,delta=.05)
                    self.assertTrue(18>closing[1]['visibility']>closing[2]['visibility']>0,closing)
                    self.assertTrue(all(v['rect'] is not None and v['active'] for v in closing),closing)
                    self.assertNotEqual(closing[0]['rect'],closing[-1]['rect'],closing)
                    self.assertTrue(all(v['same'] for v in closing),closing)
                    for v in closing:self.assertAlmostEqual(v['contentOpacity'],1,delta=.001)
                    self.assertTrue(page.evaluate('window.motionOrigin===vegaFixture.root.querySelector(".tiles .v41-card")'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasModal()'))
                    self.assertEqual(0,page.evaluate('vegaFixture.root.querySelectorAll(".vega-morph-card").length'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_wallpaper_natural_motion(self):
        """M01: observe native frames; distinguish sparse sampling from a measured snap."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                try:
                    inconclusive=[]
                    verified=set()
                    for attempt in range(1,NATURAL_ATTEMPTS+1):
                        for opening in (True,False):
                            frames=page.evaluate("""async opening=>{
                                const r=vegaFixture.root,app=r.querySelector('.vega-wallpaper-cover'),surface=vegaFixture.panel._surface;
                                // Warm the frame scheduler before starting. Do not pause, seek,
                                // alter the duration, or disable production animation/watchdog.
                                await new Promise(requestAnimationFrame);
                                await new Promise(requestAnimationFrame);
                                const start=performance.now(),frames=[];
                                const read=()=>({ms:performance.now()-start,visibility:Number(getComputedStyle(app).opacity)*18||0,face:!!r.querySelector('.vega-morph-card'),active:surface.isAnimating()});
                                frames.push(read());
                                if(opening)vegaFixture.open('color');else vegaFixture.popup.close();
                                do{
                                    await new Promise(requestAnimationFrame);
                                    frames.push(read());
                                    if(!surface.isAnimating())break;
                                }while(performance.now()-start<3000);
                                return frames;
                            }""",opening)
                            # These assertions are mandatory even on a slow runner.
                            self.assertFalse(frames[-1]['active'],frames)
                            self.assertAlmostEqual(frames[0]['visibility'],0 if opening else 18,delta=.05)
                            self.assertAlmostEqual(frames[-1]['visibility'],18 if opening else 0,delta=.05)
                            self.assertEqual(opening,frames[-1]['face'],frames)
                            self.assertEqual(opening,page.evaluate('vegaFixture.panel._surface.hasModal()'),frames)
                            middle=[f for f in frames if .5<f['visibility']<17.5]
                            self.assertTrue(all(f['face'] and f['active'] for f in middle),frames)
                            values=[f['visibility'] for f in frames]
                            self.assertTrue(all((b-a if opening else a-b)>=-.25 for a,b in zip(values,values[1:])),frames)
                            self.assertFalse(errors,errors)
                            count,gap=natural_coverage(frames)
                            direction='open' if opening else 'close'
                            if count>=2:
                                verified.add(direction)
                            elif gap>NATURAL_MAX_GAP_MS:
                                info=f'{engine} {direction} attempt {attempt}: {count} distinct intermediate values; max sample gap {gap:.1f} ms; {frames!r}'
                                inconclusive.append(info)
                                print('\nM01 natural motion: insufficient frame samples: '+info,flush=True)
                            else:
                                self.fail(f'{engine} {direction}: well-sampled animation has fewer than two distinct intermediate wallpaper visibility values: {frames!r}')
                        if len(verified)==2:break
                    missing={'open','close'}-verified
                    if missing:
                        reason=f'M01 natural-time observation INCONCLUSIVE on {engine}: missing {sorted(missing)} after {NATURAL_ATTEMPTS} attempts. Large RAF sample gaps; deterministic M01 interpolation remains mandatory. '+ ' | '.join(inconclusive)
                        if STRICT_NATURAL_MOTION:self.fail(reason)
                        self.skipTest(reason)
                finally:ctx.close()

    def test_wallpaper_visual_pacing_relative_to_card(self):
        """Measure actual rendered pixels, not merely duration or CSS endpoints."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,ios=True)
                try:
                    page.evaluate('''()=>{const r=vegaFixture.root;
                        r.querySelector('.app').style.setProperty('--v41-wallpaper-image','repeating-linear-gradient(45deg,#112 0 8px,#dde 8px 16px)');
                        window.pacingOrigin=r.querySelector('.v41-card');window.nativeRAF=requestAnimationFrame.bind(window);
                        window.nativeTimeout=setTimeout.bind(window);window.nativeClear=clearTimeout.bind(window);
                    }''')
                    page.wait_for_timeout(180)
                    def shot():
                        return Image.open(io.BytesIO(page.screenshot(clip=dict(x=8,y=5,width=150,height=25),animations='allow'))).convert('RGB')
                    def diff(a,b):return sum(ImageStat.Stat(ImageChops.difference(a,b)).mean)/3
                    home=shot();page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                    def begin(opening):
                        page.evaluate('''async opening=>{const native=Element.prototype.animate;window.handles=[];
                            Element.prototype.animate=function(...args){const a=native.apply(this,args);handles.push(a);return a;};
                            try{opening?vegaFixture.open('switch'):vegaFixture.popup.close();}finally{Element.prototype.animate=native;}
                            handles.forEach(a=>a.pause());let timer;
                            try{await Promise.race([Promise.all(handles.map(a=>a.ready)),new Promise((_,reject)=>{timer=nativeTimeout(()=>reject(Error('pause timeout')),3000);})]);}finally{nativeClear(timer);}
                        }''',opening)
                    def seek(f):
                        data=page.evaluate('''async f=>{handles.forEach(a=>a.currentTime=a.effect.getTiming().duration*f);await new Promise(nativeRAF);
                            const r=vegaFixture.root,c=r.querySelector('.vega-wallpaper-cover');return {cover:Number(getComputedStyle(c).opacity),progress:handles.find(a=>a.effect.target===pacingOrigin).effect.getComputedTiming().progress};}''',f)
                        return data,shot()
                    def finish():page.evaluate('handles.forEach(a=>a.finish())');self.settled(page)
                    fractions=[0,.2,.3,.45,.6,.8,1]
                    begin(True);op=[seek(f) for f in fractions];full=op[-1][1];finish()
                    begin(False);cl=[seek(f) for f in fractions];finish()
                    amplitude=diff(home,full);self.assertGreater(amplitude,10)
                    for direction,vals in [('open',op),('close',cl)]:
                        measured=[(d['progress'],d['cover'],diff(home,img)/amplitude) for d,img in vals]
                        print(f'\n2.1.4 visual pacing {engine} {direction}: {measured}',flush=True)
                        p,cover,pixels=measured[2]
                        self.assertTrue(.45<p<.58,measured)
                        if direction=='open':
                            self.assertLess(cover,p-.07,measured)
                            self.assertLess(pixels,p+.035,measured)
                        else:
                            self.assertGreater(cover,1-p+.12,measured)
                            self.assertGreater(pixels,1-p+.10,measured)
                            self.assertGreater(measured[4][1],.10,measured)
                        self.assertAlmostEqual(measured[-1][2],1 if direction=='open' else 0,delta=.035)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_fans_move_until_concealed_and_resume_before_reveal(self):
        """CSS and WAAPI move during entry; hidden rest pauses; opaque return wakes them first."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,ios=True)
                try:
                    page.evaluate('''()=>{const r=vegaFixture.root,cards=r.querySelectorAll('.tiles .v41-card');
                        for(const card of [cards[0],cards[1]]){card.classList.add('on','device-type-fan');card.querySelector('.symbol').innerHTML='<span class="vega-fan-rotor"><span class="vega-device-glyph">Fan</span></span>';}
                        window.sourceRotor=cards[0].querySelector('.vega-fan-rotor');window.otherRotor=cards[1].querySelector('.vega-fan-rotor');
                        window.coast=cards[2].animate([{transform:'rotate(0deg)'},{transform:'rotate(360deg)'}],{duration:5000,iterations:Infinity});
                        window.nativeRAF=requestAnimationFrame.bind(window);window.nativeTimeout=setTimeout.bind(window);window.nativeClear=clearTimeout.bind(window);
                    }''')
                    page.wait_for_timeout(100);page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                    def begin(opening):
                        page.evaluate('''async opening=>{const native=Element.prototype.animate;window.handles=[];
                            Element.prototype.animate=function(...args){const a=native.apply(this,args);handles.push(a);return a;};
                            try{opening?vegaFixture.open('switch'):vegaFixture.popup.close();}finally{Element.prototype.animate=native;}
                            handles.forEach(a=>a.pause());let timer;
                            try{await Promise.race([Promise.all(handles.map(a=>a.ready)),new Promise((_,reject)=>{timer=nativeTimeout(()=>reject(Error('pause timeout')),3000);})]);}finally{nativeClear(timer);}
                        }''',opening)
                    def seek(f):page.evaluate('async f=>{handles.forEach(a=>a.currentTime=a.effect.getTiming().duration*f);await new Promise(nativeRAF);}',f)
                    def read():return page.evaluate('''()=>{const r=vegaFixture.root,app=r.querySelector('.app');return {cover:Number(getComputedStyle(r.querySelector('.vega-wallpaper-cover')).opacity),hidden:app.hasAttribute('data-dashboard-obscured'),suspended:app.hasAttribute('data-dashboard-suspended'),source:getComputedStyle(sourceRotor).animationPlayState,other:getComputedStyle(otherRotor).animationPlayState,sourceAngle:getComputedStyle(sourceRotor).transform,otherAngle:getComputedStyle(otherRotor).transform,coast:coast.playState,time:coast.currentTime};}''')
                    def finish():page.evaluate('handles.forEach(a=>a.finish())');self.settled(page)
                    begin(True);seek(.3);a=read();page.wait_for_timeout(110);b=read()
                    self.assertFalse(a['suspended'] or a['hidden'],a)
                    self.assertEqual((a['source'],a['other'],a['coast']),('running','running','running'),a)
                    self.assertGreater(b['time'],a['time']+10,(a,b));self.assertNotEqual(a['otherAngle'],b['otherAngle'])
                    seek(.95);self.assertFalse(read()['suspended']);finish();page.wait_for_timeout(80);a=read()
                    self.assertTrue(a['suspended'] and a['hidden'],a)
                    self.assertEqual((a['source'],a['other'],a['coast']),('paused','paused','paused'),a)
                    page.wait_for_timeout(100);b=read();self.assertAlmostEqual(a['time'],b['time'],delta=1)
                    begin(False);seek(.04);a=read();self.assertAlmostEqual(a['cover'],1,delta=.001)
                    self.assertFalse(a['suspended'] or a['hidden'],a)
                    self.assertEqual((a['source'],a['other'],a['coast']),('running','running','running'),a)
                    page.wait_for_timeout(110);b=read();self.assertAlmostEqual(b['cover'],1,delta=.001)
                    self.assertGreater(b['time'],a['time']+10,(a,b));self.assertNotEqual(a['otherAngle'],b['otherAngle'])
                    seek(.3);self.assertLess(read()['cover'],1);finish();a=read()
                    self.assertEqual((a['cover'],a['source'],a['other'],a['coast']),(0,'running','running','running'),a)
                    self.assertFalse(a['suspended'] or a['hidden']);self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_wallpaper_cover_edge_handoff_pixels(self):
        """A/C: same opaque wallpaper in four edge strips before and after Home is hidden."""
        for engine in self.engines:
            for theme,viewport in [('light',(390,844)),('dark',(800,480))]:
                with self.subTest(engine=engine,theme=theme,viewport=viewport):
                    ctx,page,errors=self.fixture(engine,viewport=viewport,ios=True)
                    try:
                        page.evaluate("""theme=>{const r=vegaFixture.root;r.host.dataset.theme=theme;
                            r.querySelector('.app').style.setProperty('--v41-wallpaper-image','repeating-linear-gradient(47deg,#111 0 8px,#eee 8px 16px)');
                            window.coverNode=r.querySelector('.vega-wallpaper-cover');
                            window.clearNode=r.querySelector('.vega-wallpaper-plane');
                        }""",theme)
                        page.wait_for_timeout(80)
                        page.evaluate('vegaFixture.open("switch")');self.settled(page)
                        state=page.evaluate("""()=>{const r=vegaFixture.root;return [
                            getComputedStyle(coverNode).opacity,getComputedStyle(clearNode).filter,
                            getComputedStyle(coverNode.firstElementChild).filter,getComputedStyle(r.querySelector('.tiles')).opacity,
                            getComputedStyle(r.querySelector('.tiles .v41-card')).backdropFilter];}""")
                        self.assertEqual(state[:4],['1','none','blur(18px)','1'])
                        self.assertIn('blur(15px)',state[4])
                        # No material/pixel change while visibility is toggled beneath the
                        # real production cover at its endpoint; check all four edges.
                        w,h=viewport
                        def edges():
                            return [page.screenshot(clip=dict(x=x,y=y,width=ww,height=hh),animations='allow') for x,y,ww,hh in [(0,0,5,h),(w-5,0,5,h),(0,0,w,5),(0,h-5,w,5)]]
                        before=edges()
                        page.evaluate('vegaFixture.root.querySelector(".app").removeAttribute("data-dashboard-obscured")')
                        self.assertEqual(before,edges())
                        page.evaluate('vegaFixture.root.querySelector(".app").setAttribute("data-dashboard-obscured", "")')
                        self.assertEqual(before,edges())
                        page.evaluate('vegaFixture.popup.close()');self.settled(page)
                        self.assertTrue(page.evaluate('coverNode===vegaFixture.root.querySelector(".vega-wallpaper-cover")&&clearNode===vegaFixture.root.querySelector(".vega-wallpaper-plane")'))
                        self.assertEqual('0',page.evaluate('getComputedStyle(coverNode).opacity'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_card_material_endpoints_and_control_clip(self):
        """B: compare real source material pixels at lift/release and binary clip geometry."""
        for engine in self.engines:
            for theme,on,kind in [('light',False,'switch'),('dark',True,'light')]:
                with self.subTest(engine=engine,theme=theme,on=on,kind=kind):
                    ctx,page,errors=self.fixture(engine,ios=True)
                    try:
                        page.evaluate("""([theme,on])=>{const r=vegaFixture.root;r.host.dataset.theme=theme;
                            r.querySelector('.app').style.setProperty('--v41-wallpaper-image','repeating-linear-gradient(45deg,#111 0 8px,#eee 8px 16px)');
                            window.origin=r.querySelector('.tiles .v41-card');origin.classList.toggle('on',on);
                            window.nativeRAF=requestAnimationFrame.bind(window);
                            window.nativeTimeout=setTimeout.bind(window);window.nativeClear=clearTimeout.bind(window);
                        }""",[theme,on])
                        page.wait_for_timeout(250)
                        rect=page.evaluate('origin.getBoundingClientRect().toJSON()')
                        roi=dict(x=int(rect['left']+8),y=int(rect['top']+12),width=int(rect['width']-16),height=int(rect['height']-24))
                        def shot():return Image.open(io.BytesIO(page.screenshot(clip=roi,animations='allow'))).convert('RGB')
                        def difference(a,b):return sum(ImageStat.Stat(ImageChops.difference(a,b)).mean)/3
                        home=shot()
                        page.clock.install();page.clock.pause_at(page.evaluate('Date.now()+1000'))
                        def begin(opening):
                            page.evaluate("""async ([opening,kind])=>{const native=Element.prototype.animate;window.handles=[];
                                Element.prototype.animate=function(...args){const a=native.apply(this,args);handles.push(a);return a;};
                                try{opening?vegaFixture.open(kind):vegaFixture.popup.close();}finally{Element.prototype.animate=native;}
                                handles.forEach(a=>a.pause());let timer;
                                try{await Promise.race([Promise.all(handles.map(a=>a.ready)),new Promise((_,reject)=>{timer=nativeTimeout(()=>reject(Error('pause timeout')),3000);})]);}finally{nativeClear(timer);}
                            }""",[opening,kind])
                        def seek(f):
                            page.evaluate('async f=>{handles.forEach(a=>a.currentTime=a.effect.getTiming().duration*f);await new Promise(nativeRAF);}',f)
                        def finish():
                            page.evaluate('handles.forEach(a=>a.finish())');self.settled(page)
                        begin(True);seek(0)
                        self.assertFalse(page.evaluate('handles.some(a=>a.effect.getKeyframes().some(k=>"filter" in k||"backdropFilter" in k||"webkitBackdropFilter" in k))'))
                        self.assertTrue(page.evaluate('origin===vegaFixture.root.querySelector(".vega-morph-card")'))
                        # Source paint uses the complete native card material. A small
                        # tolerance covers antialiasing and reparented sampling, not
                        # the ~63 RGB-level jump measured in the old parent fade.
                        self.assertLess(difference(home,shot()),8)
                        for f in [.25,.5,.75]:
                            seek(f)
                            geometry=page.evaluate("""()=>{const r=vegaFixture.root,face=origin.getBoundingClientRect(),node=r.querySelector('.vega-morph-target'),c=node.getBoundingClientRect(),style=getComputedStyle(node);
                                const values=style.clipPath.split(" round ")[0].match(/-?[\\d.]+px/g)?.slice(0,4).map(parseFloat)||[];
                                const n=values.length===2?[values[0],values[1],values[0],values[1]]:values.length===3?[values[0],values[1],values[2],values[1]]:values.length===1?[values[0],values[0],values[0],values[0]]:values;
                                return {face:[face.top,face.right,face.bottom,face.left],clip:n.length===4?[c.top+n[0],c.right-n[1],c.bottom-n[2],c.left+n[3]]:null};}""")
                            self.assertIsNotNone(geometry['clip'],geometry)
                            for a,b in zip(geometry['face'],geometry['clip']):self.assertAlmostEqual(a,b,delta=2,msg=str(geometry))
                        seek(1)
                        edge_before=Image.open(io.BytesIO(page.screenshot(animations='allow'))).convert('RGB')
                        finish()
                        edge_after=Image.open(io.BytesIO(page.screenshot(animations='allow'))).convert('RGB')
                        w,h=edge_before.size
                        for edge in [(0,0,5,h),(w-5,0,w,h),(0,0,w,5),(0,h-5,w,h)]:
                            self.assertLess(difference(edge_before.crop(edge),edge_after.crop(edge)),1)
                        begin(False);seek(1);before=shot();finish();after=shot()
                        self.assertLess(difference(before,after),8)
                        self.assertLess(difference(home,after),1)
                        self.assertTrue(page.evaluate('origin===vegaFixture.root.querySelector(".tiles .v41-card")'))
                        self.assertFalse(page.evaluate('origin.getAnimations().some(a=>a.transitionProperty==="background-color")'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_return_card_refreshes_state_before_reveal(self):
        """Use panel's actual paint path before returning a lifted card whose HA state changed."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,ios=True)
                try:
                    self.load_editor_module(page,'vega-panel.js','',"""
const p=vegaFixture.panel,r=vegaFixture.root,proto=VegaHomePanel.prototype;
const d={entity_id:'switch.test'};
p._hass.user={id:'fixture-user'};p._panelInfo={config:{entry_id:'fixture-entry'}};
Object.assign(p,{room:-1,rooms:[{name:'A',devices:[d]}],pending:new Set(),
 stateOf:d=>p._hass.states[d.entity_id],stateInfo:d=>({on:p._hass.states[d.entity_id]?.state==='on',unavailable:false,text:p._hass.states[d.entity_id]?.state}),tileStatus:(d,info)=>info.on?'On':'Off'});
for(const name of ['findRoom','deviceEntries','resolveCardDevice','prepareMorphReturn','paintDeviceCard'])p[name]=proto[name];
window.original=r.querySelector('.v41-card');Object.assign(original.dataset,{vegaRoom:'A',vegaEntity:'switch.test',originRoom:'0'});
original.querySelector('small').classList.add('device-status');
p._hass.states['switch.test'].state='off';p._popup.open(d,original);
""")
                    self.settled(page)
                    self.assertFalse(page.evaluate('original.classList.contains("on")'))
                    page.evaluate('vegaFixture.state["switch.test"].state="on";vegaFixture.popup.onHass()')
                    result=page.evaluate('''()=>{vegaFixture.popup.close();return {on:original.classList.contains('on'),label:original.querySelector('.device-status').textContent,material:original.querySelector('.vega-morph-material').style.backgroundImage};}''')
                    self.assertTrue(result['on'],result);self.assertEqual('On',result['label'])
                    self.assertIn('linear-gradient',result['material'])
                    self.settled(page)
                    self.assertTrue(page.evaluate('original===vegaFixture.root.querySelector(".tiles .v41-card")&&original.classList.contains("on")'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_raw_ack_does_not_release_brightness_fence(self):
        """S02: optimistic expiry must not act as a real HA acknowledgement."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                try:
                    page.evaluate('vegaFixture.push("light.dimmer",30);vegaFixture.open("light")')
                    self.settled(page);page.clock.install()
                    page.evaluate('vegaFixture.data.delay=true;vegaFixture.drag(83)')
                    page.clock.fast_forward(100);page.evaluate('vegaFixture.resolve()')
                    page.wait_for_timeout(10)
                    for step in (2750,150,350):
                        page.clock.fast_forward(step);self.assertEqual(83,page.evaluate('vegaFixture.value()'))
                    page.clock.fast_forward(500)
                    self.assertEqual(30,page.evaluate('vegaFixture.value()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_close_reopen_does_not_release_new_surface(self):
        """M06/M09: old callbacks cannot hide a new popup or unlock Home."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                try:
                    page.evaluate('vegaFixture.open("color")');page.wait_for_timeout(80)
                    page.evaluate('vegaFixture.popup.close()');page.wait_for_timeout(50)
                    page.evaluate('vegaFixture.open("switch")');self.settled(page)
                    self.assertTrue(page.evaluate('vegaFixture.popup.isOpen()'))
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".app").inert'))
                    self.assertEqual('binary',page.evaluate('vegaFixture.root.querySelector(".ap-dialog").dataset.layout'))
                    page.evaluate('vegaFixture.popup.close();vegaFixture.popup.close()');self.settled(page)
                    self.assertFalse(page.evaluate('vegaFixture.popup.isOpen()'))
                    self.assertFalse(page.evaluate('vegaFixture.root.querySelector(".app").inert'))
                    self.assertEqual(1,page.evaluate('vegaFixture.root.querySelectorAll(".vega-modal-backdrop").length'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_pointer_cancel_and_unavailable(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                try:
                    page.evaluate('vegaFixture.open("light")');self.settled(page)
                    page.evaluate("""()=>{const shell=vegaFixture.root.querySelector('.ap-brightness-shell'),r=shell.getBoundingClientRect();for(const type of ['pointerdown','pointermove','pointercancel'])shell.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:10,button:0,clientY:r.top+10}));}""")
                    self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                    page.evaluate("""()=>{const shell=vegaFixture.root.querySelector('.ap-brightness-shell'),r=shell.getBoundingClientRect();shell.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerId:11,button:0,clientY:r.top+10}));vegaFixture.state['light.dimmer'].state='unavailable';vegaFixture.popup.onHass();shell.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:11,button:0,clientY:r.top+10}));}""")
                    self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector("input[data-range=brightness]").disabled'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_held_pointer_pixels_and_commit(self):
        """S01: sample during a held pointer, not just after release."""
        for engine in self.engines:
            for kind in ('light','color'):
                with self.subTest(engine=engine,kind=kind):
                    ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                    try:
                        page.evaluate('(kind)=>vegaFixture.open(kind)',kind);self.settled(page)
                        r=page.locator('.ap-brightness-shell').bounding_box()
                        x=r['x']+r['width']/2
                        def y(v):return r['y']+r['height']*(100-v)/99
                        roi={'x':0,'y':0,'width':70,'height':70}
                        baseline=page.screenshot(clip=roi)
                        page.mouse.move(r['x']+3,y(10));page.mouse.down()
                        for v in (10,30,60,85,65,40):
                            page.mouse.move(x,y(v));page.wait_for_timeout(35)
                            page.evaluate('id=>vegaFixture.push(id,50)', 'light.dimmer' if kind=='light' else 'light.color')
                            self.assertAlmostEqual(v,page.evaluate('vegaFixture.value()'),delta=2)
                            self.assertEqual(baseline,page.screenshot(clip=roi))
                            self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                        page.mouse.up();page.wait_for_timeout(30)
                        self.assertEqual(1,page.evaluate('vegaFixture.data.calls.length'))
                        self.assertAlmostEqual(40,page.evaluate('vegaFixture.data.calls[0].payload.brightness_pct'),delta=2)
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_confirm_room_identity_and_single_accept(self):
        """I01/I03: actual panel confirmation methods, duplicate room entity and reorder."""
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-panel.js','',"""
const p=vegaFixture.panel,proto=VegaHomePanel.prototype;
const device=msg=>({entity_id:'switch.test',confirm_off:true,confirm_message:msg});
p._hass.user={id:'fixture-user'};p._panelInfo={config:{entry_id:'fixture-entry'}};
Object.assign(p,{room:-1,rooms:[{name:'A',devices:[device('A')]},{name:'B',devices:[device('B')]}],
 stateInfo:d=>({on:p._hass.states[d.entity_id]?.state==='on',unavailable:p._hass.states[d.entity_id]?.state==='unavailable'}),
 sendService:(d,a)=>p._hass.callService(d.entity_id.split('.')[0],a,{entity_id:d.entity_id})});
for(const name of ['findRoom','deviceEntries','requiresOffConfirmation','confirmOff','resolveConfirmDevice','acceptConfirm','closeConfirm'])p[name]=proto[name];
""")
                    page.evaluate('vegaFixture.panel.confirmOff(1)');self.settled(page)
                    self.assertEqual('B',page.locator('#confirm-title').text_content())
                    page.evaluate('vegaFixture.panel.rooms.reverse();vegaFixture.panel.acceptConfirm();vegaFixture.panel.acceptConfirm()');self.settled(page)
                    self.assertEqual([{'domain':'switch','action':'turn_off','payload':{'entity_id':'switch.test'}}],page.evaluate('vegaFixture.data.calls'))
                    page.evaluate('vegaFixture.panel.confirmOff(0)');self.settled(page)
                    page.evaluate('vegaFixture.panel.rooms[0].devices[0].confirm_message="changed";vegaFixture.panel.acceptConfirm()');self.settled(page)
                    self.assertEqual(1,page.evaluate('vegaFixture.data.calls.length'))
                    page.evaluate('vegaFixture.panel.confirmOff(0)');self.settled(page)
                    page.evaluate('vegaFixture.panel.closeConfirm()');self.settled(page)
                    self.assertEqual(1,page.evaluate('vegaFixture.data.calls.length'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_real_color_confirm_handoff(self):
        """I02: real color power button -> confirm, preserving wallpaper blur."""
        for engine in self.engines:
            for kind,entity,selector in (('color','light.color','.ap-power-button'),('dimmer','light.dimmer','.ap-dimmer-power')):
                with self.subTest(engine=engine,kind=kind):
                    ctx,page,errors=self.fixture(engine,touch=True,ios=True)
                    try:
                        self.load_editor_module(page,'vega-panel.js','',"""
    const p=vegaFixture.panel,r=vegaFixture.root,proto=VegaHomePanel.prototype;
    const d={entity_id:'light.color',confirm_off:true,confirm_message:'Light off?'};
    p._hass.user={id:'fixture-user'};p._panelInfo={config:{entry_id:'fixture-entry'}};
    Object.assign(p,{room:-1,rooms:[{name:'A',devices:[d]}],stateInfo:d=>({on:p._hass.states[d.entity_id]?.state==='on',unavailable:false}),sendService:(d,a)=>p._hass.callService('light',a,{entity_id:d.entity_id})});
    for(const name of ['findRoom','deviceEntries','requiresOffConfirmation','confirmOff','resolveConfirmDevice','acceptConfirm','closeConfirm'])p[name]=proto[name];
    const anchor=r.querySelector('.v41-card');Object.assign(anchor.dataset,{vegaRoom:'A',vegaEntity:'light.color',originRoom:'0'});p._popup.open(d,anchor);
    """.replace("light.color",entity))
                        self.settled(page)
                        before=page.evaluate('vegaFixture.root.querySelector(".vega-modal-backdrop").dataset.mode')
                        self.assertEqual('wallpaper',before)
                        page.locator(selector).click();self.settled(page)
                        self.assertEqual('Light off?',page.locator('#confirm-title').text_content())
                        self.assertEqual(['confirm'],page.evaluate('vegaFixture.panel._surface.activeNames()'))
                        self.assertEqual(before,page.evaluate('vegaFixture.root.querySelector(".vega-modal-backdrop").dataset.mode'))
                        self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                        page.evaluate('vegaFixture.panel.closeConfirm()');self.settled(page)
                        self.assertEqual(0,page.evaluate('vegaFixture.data.calls.length'))
                        self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                        page.evaluate('vegaFixture.popup.open(vegaFixture.panel.rooms[0].devices[0],vegaFixture.root.querySelector(".v41-card"))');self.settled(page)
                        page.locator(selector).click();self.settled(page)
                        page.evaluate('vegaFixture.panel.acceptConfirm();vegaFixture.panel.acceptConfirm()');self.settled(page)
                        self.assertEqual([{'domain':'light','action':'turn_off','payload':{'entity_id':entity}}],page.evaluate('vegaFixture.data.calls'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def load_editor_module(self, page, name, stubs, body):
        source=(FRONT/name).read_text()
        source=re.sub(r'^import .*?;\s*$', '', source, flags=re.MULTILINE)
        source=re.sub(r'\bexport\s+(?=(?:function|const|class|async))','',source)
        page.evaluate('(src)=>(new Function(src))()',stubs+'\n'+source+'\n'+body)

    def test_home_quick_remove_uses_room_and_entity(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    self.load_editor_module(page,'vega-v41.js',"""
const noop=()=>{};
const installVegaWallpaper=()=>({apply:noop,sync:noop,destroy:noop});
const installVegaNavigation=()=>({state:()=>({deviceReady:true}),refresh:async()=>{},onHass:noop,destroy:noop});
const installVegaSystemMedia=()=>({open:noop,close:noop,onHass:noop,onLanguageChange:noop,destroy:noop});
""","""
const root=vegaFixture.root, panel=vegaFixture.panel;
root.querySelector('.app').innerHTML='<div class="head-actions"></div><div id="content" style="width:350px;height:650px"></div>';
const item=entity_id=>({entity_id});
const rooms=[{name:'A',devices:[item('light.dimmer'),item('switch.test')]},{name:'B',devices:[item('light.dimmer'),item('light.color')]}];
Object.assign(panel,{room:-1,rooms,_sharedConfig:{rooms},_configRevision:'r1',_hass:{user:{is_admin:true}},
 escape:String,roomName:r=>r.name,deviceEntries(){return this.rooms.flatMap((room,roomIndex)=>room.devices.map(device=>({device,roomIndex}))).map((v,index)=>({...v,index}));},
 filterDevice:()=>true, syncRoomMenu:noop,cancelTabTransition:noop,refreshChangedConfiguration:noop,clearFanMotion:noop,
 openConfiguration:()=>{window.unexpectedEditor=true;},languageOptions:()=>[],languagePreference:()=> 'auto',isLockAllowed:()=>true,isLockSupported:()=>true,
 saveSharedConfiguration:async draft=>({devices:draft,revision:'r2'}),applyConfiguration(result){this._sharedConfig=result;this.rooms=result.rooms;},showError:msg=>{throw new Error(msg);}});
panel._v41=installVegaAppearance(panel);panel._v41.render(root.getElementById('content'));
""")
                    page.clock.install()
                    page.evaluate('''()=>{const root=vegaFixture.root;root.querySelector('[data-device="2"]').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,clientX:50,clientY:50}));}''')
                    self.assertTrue(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasModal()'))
                    page.clock.fast_forward(59_000)
                    self.assertFalse(page.evaluate('vegaFixture.root.querySelector(".vega-home-context").hidden'))
                    page.clock.fast_forward(1200)
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".vega-home-context").hidden'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    page.evaluate('''()=>{const root=vegaFixture.root;root.querySelector('[data-device="2"]').dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,clientX:50,clientY:50}));root.querySelector('[data-home-context-action="remove"]').click();}''')
                    self.assertFalse(page.evaluate('Boolean(window.unexpectedEditor)'))
                    self.assertEqual(page.evaluate('vegaFixture.root.querySelectorAll("[data-room-item-remove]").length'),4)
                    page.evaluate('''()=>vegaFixture.root.querySelector('[data-room-item-room="1"][data-room-item-id="light.dimmer"] [data-room-item-remove]').click()''')
                    page.wait_for_timeout(100)
                    self.assertEqual(page.evaluate('vegaFixture.panel.rooms.map(r=>r.devices.map(d=>d.entity_id))'),[['light.dimmer','switch.test'],['light.color']])
                    self.assertEqual(page.evaluate('vegaFixture.root.querySelector(\'[data-room-item-id="light.color"]\').dataset.device'),'2')
                    page.evaluate('vegaFixture.root.querySelector(".tile-edit-done").click()')
                    self.assertEqual(page.evaluate('vegaFixture.root.querySelectorAll("[data-room-item-remove]").length'),0)
                    page.evaluate('vegaFixture.panel._v41.open()')
                    self.assertTrue(page.evaluate('vegaFixture.panel._surface.activeNames().includes("settings")'))
                    page.clock.fast_forward(59_000)
                    self.assertTrue(page.evaluate('vegaFixture.panel._surface.activeNames().includes("settings")'))
                    page.clock.fast_forward(1200)
                    page.clock.fast_forward(500)
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_device_editor_idle_does_not_save(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.clock.install()
                    self.load_editor_module(page,'vega-config.js',"""
const DEVICE_TYPES=[['switch','switch']], KIND_CHOICES={switch:['switch']};
const ROOM_ENTITY_DOMAINS={devices:['switch'],cameras:['camera'],scenes:['scene'],automations:['automation']};
const normalizeIcon=x=>x||'mdi:home-outline',mdiIconMarkup=()=>'',MDI_READY=Promise.resolve(),vegaRequest=async()=>[];
""","""
const panel=vegaFixture.panel;
Object.assign(panel,{room:0,_sharedConfig:{rooms:[{name:'A',devices:[{entity_id:'switch.test',name:'Original'}]}]},_configRevision:'r1',_panelInfo:{config:{entry_id:'e'}},
 escape:String,roomName:r=>r.name,deviceIconName:()=> 'mdi:power',deviceKind:()=> 'switch',refreshChangedConfiguration(){},saveSharedConfiguration(){window.unexpectedSave=true;}});
panel._hass.user={is_admin:true,id:'u'};panel._v41.close=()=>{};panel._configuration=installVegaConfiguration(panel);
""")
                    page.evaluate('vegaFixture.panel._configuration.open({mode:"device",roomIndex:0,itemID:"switch.test"})')
                    self.assertTrue(page.evaluate('vegaFixture.panel._configuration.isOpen()'))
                    page.clock.fast_forward(20_000)
                    page.evaluate('''()=>{const input=vegaFixture.root.querySelector('[data-config-name]');input.value='Draft';input.dispatchEvent(new Event('input',{bubbles:true}));}''')
                    page.clock.fast_forward(59_000)
                    self.assertTrue(page.evaluate('vegaFixture.panel._configuration.isOpen()'))
                    page.clock.fast_forward(1001)
                    self.assertFalse(page.evaluate('vegaFixture.panel._configuration.isOpen()'))
                    self.assertFalse(page.evaluate('Boolean(window.unexpectedSave)'))
                    self.assertEqual(page.evaluate('vegaFixture.panel._sharedConfig.rooms[0].devices[0].name'),'Original')
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_unified_device_idle(self):
        for engine in self.engines:
            for kind in ('light','color','switch','climate'):
                with self.subTest(engine=engine,kind=kind):
                    ctx,page,errors=self.fixture(engine)
                    try:
                        page.clock.install()
                        page.evaluate('(kind)=>vegaFixture.open(kind)',kind)
                        page.clock.fast_forward(40_000)
                        page.evaluate('vegaFixture.root.dispatchEvent(new KeyboardEvent("keydown",{key:"Shift",bubbles:true}))')
                        page.clock.fast_forward(50_000)
                        page.evaluate('vegaFixture.popup.onHass()')
                        page.clock.fast_forward(9000)
                        self.assertTrue(page.evaluate('vegaFixture.popup.isOpen()'))
                        page.clock.fast_forward(1200)
                        page.clock.fast_forward(500)
                        self.assertFalse(page.evaluate('vegaFixture.popup.isOpen()'))
                        self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                        self.assertFalse(errors,errors)
                    finally:ctx.close()

    def test_popup_stack_and_bg_timer(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.clock.install()
                    page.evaluate("""()=>{const p=vegaFixture.panel;let timer;
                      window.bg={starts:0,resumes:0,closed:[]};
                      p._screensaver={suspend(){clearTimeout(timer);},resume(){clearTimeout(timer);bg.resumes++;timer=setTimeout(()=>bg.starts++,20000);}};
                      p._screensaver.resume();}""")
                    page.clock.fast_forward(10_000)
                    page.evaluate('vegaFixture.open("light")')
                    page.clock.fast_forward(25_000)
                    self.assertEqual(page.evaluate('bg.starts'),0)
                    page.evaluate("""()=>{const s=vegaFixture.panel._surface;s.open('confirm',18,{dismiss:()=>{bg.closed.push('confirm');s.close('confirm');}});}""")
                    page.clock.fast_forward(30_000)
                    page.evaluate('vegaFixture.panel._surface.close("confirm")')
                    page.clock.fast_forward(29_000)
                    self.assertTrue(page.evaluate('vegaFixture.popup.isOpen()'))
                    self.assertEqual(page.evaluate('bg.starts'),0)
                    self.assertEqual(page.evaluate('bg.resumes'),1)
                    page.clock.fast_forward(1200)
                    page.clock.fast_forward(500)
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertEqual(page.evaluate('bg.resumes'),2)
                    page.clock.fast_forward(19_000)
                    self.assertEqual(page.evaluate('bg.starts'),0)
                    page.clock.fast_forward(1200)
                    self.assertEqual(page.evaluate('bg.starts'),1)
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_transient_menu_and_busy_save(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.clock.install()
                    page.evaluate("""()=>{const s=vegaFixture.panel._surface;window.dismissed=[];window.saving=true;
                      s.track('menu',()=>{dismissed.push('menu');s.untrack('menu');});
                      s.open('editor',18,{canDismiss:()=>!saving,dismiss:()=>{dismissed.push('editor');s.close('editor');}});}""")
                    page.clock.fast_forward(61_000)
                    self.assertEqual(page.evaluate('dismissed'),['menu'])
                    self.assertTrue(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    page.evaluate('saving=false')
                    page.clock.fast_forward(1100)
                    page.clock.fast_forward(500)
                    self.assertEqual(page.evaluate('dismissed'),['menu','editor'])
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_media_popup_idle(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.clock.install()
                    self.load_editor_module(page,'vega-media.js','',"""
const p=vegaFixture.panel;
p._hass.states['media_player.test']={entity_id:'media_player.test',state:'playing',attributes:{media_title:'Track',media_duration:100,media_position:10,volume_level:0.5,supported_features:0}};
Object.assign(p,{escape:String,mediaEntityID:d=>d.entity_id,mediaLimited:()=>false,deviceIconName:()=> 'mdi:speaker',mediaArtwork:()=>'',musicAvailable:()=>false});
p._media=installVegaMedia(p);p._media.open({entity_id:'media_player.test'});
""")
                    page.clock.fast_forward(59_000)
                    self.assertTrue(page.evaluate('!vegaFixture.root.querySelector(".am-overlay").hidden'))
                    page.clock.fast_forward(1200)
                    page.clock.fast_forward(500)
                    self.assertFalse(page.evaluate('!vegaFixture.root.querySelector(".am-overlay").hidden'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

    def test_camera_and_room_dropdown_timeout(self):
        for engine in self.engines:
            with self.subTest(engine=engine):
                ctx,page,errors=self.fixture(engine)
                try:
                    page.clock.install()
                    self.load_editor_module(page,'vega-panel.js','',"""
const p=vegaFixture.panel,root=vegaFixture.root, proto=VegaHomePanel.prototype;
root.querySelector('.app').innerHTML='<button id="room-menu-toggle">Room</button><div id="room-menu" hidden></div><div class="room-menu-scrim" hidden></div><div class="vega-camera-shell"><button data-camera-id="camera.test"></button><div class="vega-camera-popover" aria-hidden="true"><span data-camera-modal-title></span><span data-camera-modal-icon></span><button data-camera-command="close">Close</button></div></div>';
Object.assign(p,{compactRooms:true,room:0,rooms:[{name:'A'}],roomName:r=>r.name,escape:String,tab:1,
 categoryEntries:()=>[{item:{entity_id:'camera.test'}}],cancelTabTransition(){},updateCameraView(){},
 setRoomMenu:proto.setRoomMenu, cameraCommand:proto.cameraCommand});
""")
                    page.evaluate('vegaFixture.panel.setRoomMenu(true)')
                    self.assertTrue(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    page.clock.fast_forward(59_000)
                    self.assertFalse(page.evaluate('vegaFixture.root.getElementById("room-menu").hidden'))
                    page.clock.fast_forward(1200)
                    self.assertTrue(page.evaluate('vegaFixture.root.getElementById("room-menu").hidden'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    page.evaluate('vegaFixture.panel.cameraCommand({dataset:{cameraCommand:"expand",cameraId:"camera.test"}})')
                    self.assertTrue(page.evaluate('vegaFixture.root.querySelector(".vega-camera-shell").classList.contains("is-expanded")'))
                    page.clock.fast_forward(59_000)
                    self.assertTrue(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    page.clock.fast_forward(1200)
                    self.assertFalse(page.evaluate('vegaFixture.root.querySelector(".vega-camera-shell").classList.contains("is-expanded")'))
                    self.assertFalse(page.evaluate('vegaFixture.panel._surface.hasPopup()'))
                    self.assertFalse(errors,errors)
                finally:ctx.close()

if __name__=='__main__':
    unittest.main(verbosity=2)
