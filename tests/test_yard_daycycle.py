"""A thirty-minute cached day: real isolated yard, virtual clock, and real world-event endpoint.

No user data, model calls or application window. Browser timing is printed, not a hardware-independent assertion.
"""
import json
import unittest
from unittest.mock import patch

from memorynet.web import find_edge
from tests.test_home_one_call import Base
from tests.test_home_user_wake import App
from tests import test_yard_first_person as yard_page


class DayEventTests(Base):
    def setUp(self):
        super().setUp()
        self.app = App(self.home, self.chat)

    def tell(self, what='nightfall', **more):
        return self.app.yard_happened({'kind': 'weather', 'who': 'world', 'what': what,
                                      'perceivers': {'claude': {'saw': True, 'who': 'world'}}, **more})

    def test_world_event_is_fixed_text_and_duplicate_requests_do_not_wake_again(self):
        with patch('memorynet.web_yard.time.monotonic', return_value=100):
            self.tell(text='不要保存这句外来文字')
            self.assertEqual(len(self.queued()), 1)
            self.assertTrue(self.tell()['duplicate'])
            self.assertEqual(self.queued(), [])
            self.tell('daybreak')  # Different changes are independent.
            self.assertEqual(len(self.queued()), 1)
        rows = self.home.ledger.execute("SELECT kind,who,what FROM events WHERE kind='weather'").fetchall()
        self.assertEqual(rows, [('weather', 'world', '天黑了，院子暗了下来。'), ('weather', 'world', '天亮了，院子亮了起来。')])
        with patch('memorynet.web_yard.time.monotonic', return_value=160):
            self.assertNotIn('duplicate', self.tell())
            self.assertEqual(len(self.queued()), 1)

    def test_focus_excluding_world_keeps_the_event_without_waking(self):
        self.home.plan('claude', step='读书', focus=['user'])
        self.tell()
        self.assertEqual(self.queued(), [])
        self.assertIn('天黑了', str(self.home.take_pending('claude')))

    def test_world_on_her_focus_list_wakes_and_unperceived_does_not(self):
        self.home.plan('claude', step='读书', focus=['world'])
        self.tell(perceivers={})
        self.assertEqual(self.queued(), [])
        self.tell('daybreak')
        self.assertEqual(len(self.queued()), 1)

    def test_weather_endpoint_refuses_other_kinds_of_change(self):
        for what in ('rain', '', None, {}, []):
            with self.subTest(what=what), self.assertRaises(ValueError):
                self.tell(what)


class DayCyclePageTests(unittest.TestCase):
    def test_clock_fades_manual_menu_and_world_events(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子昼夜检查')
        script = r'''
        import * as THREE from 'three';
        import { makeDayClock } from './yard_lighting.js';
        try {
          while (!window.__ready) await new Promise(r=>setTimeout(r,50));
          const T=__yardTime, W=__world, checks=[];
          const check=(ok,name)=>{checks.push(name);if(!ok)throw Error(name);};
          const settled=async()=>{while(T.busy)await new Promise(r=>setTimeout(r,20));};
          await settled();
          let now=0, current='dusk', allow=true, calls=[];
          const clock=makeDayClock({now:()=>now,current:()=>current,change:async time=>{
            calls.push(time);if(allow)current=time;return {ok:allow};
          }});
          check(clock.period===600000,'three periods make thirty minutes');
          now=599999;await clock.tick();check(!calls.length,'not before ten minutes');
          now=600000;await clock.tick();check(current==='night','dusk to night at ten minutes');
          await clock.tick();check(calls.length===1,'same boundary once');
          now=1200000;await clock.tick();check(current==='noon','night to daylight');
          now=1800000;await clock.tick();check(current==='dusk','one day in thirty minutes');
          now=2000000;current='night';clock.reset();
          now=2599999;await clock.tick();check(current==='night','manual selection resets remaining period');
          now=2600000;allow=false;await clock.tick();check(current==='night','busy change retains old time');
          allow=true;await clock.tick();check(current==='noon','next tick retries a busy change');
          now=4400000;await clock.tick();check(current==='noon','delayed timer skips whole days without a burst');
          let release;const blocking=makeDayClock({now:()=>now,current:()=>current,change:()=>new Promise(r=>release=r)});
          now+=600000;const pending=blocking.tick();await blocking.tick();release({ok:true});await pending;
          check(blocking.due===now+600000,'overlapping clock ticks stay one change');
          // Measure preparation and complete rendered-frame intervals in a real page.
          let sampling=true,last=performance.now(),gaps=[];
          const frame=at=>{gaps.push(at-last);last=at;if(sampling)requestAnimationFrame(frame);};requestAnimationFrame(frame);
          const prepareAt=performance.now();await T.prepare();
          const preparation={ms:performance.now()-prepareAt,worstFrameMs:Math.max(...gaps)};
          const base=W.group.children.find(o=>o.isMesh&&!o.material.userData.lampCount).material;
          const renderer=new THREE.WebGLRenderer(), tiny=new THREE.Scene(), camera=new THREE.OrthographicCamera(-1,1,1,-1,.1,10);
          camera.position.z=2;
          const g=new THREE.PlaneGeometry(2,2), n=g.attributes.position.count;
          g.setAttribute('color',new THREE.Float32BufferAttribute(Array.from({length:n},()=>[.6,.1,.1]).flat(),3));
          g.setAttribute('yardNextColor',new THREE.Float32BufferAttribute(Array.from({length:n},()=>[.1,.1,.6]).flat(),3));
          g.setAttribute('sway',new THREE.Float32BufferAttribute(new Float32Array(n),1));
          tiny.add(new THREE.Mesh(g,base));const target=new THREE.WebGLRenderTarget(1,1);renderer.setRenderTarget(target);
          const pixel=u=>{base.userData.timeBlend.value=u;renderer.render(tiny,camera);const p=new Uint8Array(4);renderer.readRenderTargetPixels(target,0,0,1,1,p);return p;};
          const a=pixel(0),mid=pixel(.5),b=pixel(1);base.userData.timeBlend.value=0;
          check(a[0]>a[2]&&b[2]>b[0],'production shader reaches both cached colors');
          check(mid[0]>b[0]&&mid[0]<a[0]&&mid[2]>a[2]&&mid[2]<b[2],'GPU pixel has intermediate color');
          target.dispose();g.dispose();renderer.dispose();
          const nativeFetch=window.fetch, sent=[];
          history.replaceState(null,'',location.pathname+'?t=isolated-daycycle');
          window.fetch=async(url,opts)=>{
            if(new URL(url,location.href).pathname==='/api/yard/happened'){
              sent.push(JSON.parse(opts.body));return new Response('{}');
            }return nativeFetch(url,opts);
          };
          const terrain=W.group.children.filter(o=>o.isMesh), geometry=terrain.map(o=>o.geometry);
          const oldArrays=terrain.map(o=>o.geometry.userData.timeColors.dusk.array);
          const beforeDue=T.clock.due;
          const switching=T.set('night');
          while(!terrain[0].geometry.attributes.yardNextColor)await new Promise(r=>setTimeout(r,10));
          check(T.busy,'transition holds time controls');
          await new Promise(r=>setTimeout(r,1000));
          const mix=terrain[0].material.userData.timeBlend.value;
          check(mix>0&&mix<1,'GPU fade has intermediate brightness');
          check(terrain.every((o,i)=>o.geometry===geometry[i]),'fade does not rebuild geometry');
          check(terrain.every((o,i)=>o.geometry.attributes.color.array===oldArrays[i]),'fade does not rewrite baked arrays');
          const scene=W.group.parent;
          check(scene.children.filter(o=>o.name==='yard:far').length===2,'both skies blend during transition');
          check((await switching).ok&&T.current==='night','manual night completes');
          check(T.clock.due>beforeDue,'manual selection restarts clock');
          check(scene.children.filter(o=>o.name==='yard:far').length===1,'old sky removed after fading');
          check(terrain.every(o=>!o.geometry.attributes.yardNextColor),'temporary GPU attribute removed');
          check(sent.length===1&&sent[0].kind==='weather'&&sent[0].who==='world'&&sent[0].what==='nightfall','one world nightfall event');
          check(Object.keys(sent[0].perceivers).length===4&&Object.values(sent[0].perceivers).every(v=>v.saw&&v.who==='world'),'present members perceive the light change');
          const hud=document.querySelector('#yard-input');hud.querySelector('[data-mode]').click();
          dispatchEvent(new KeyboardEvent('keydown',{code:'KeyM',bubbles:true,cancelable:true}));
          const menu=hud.querySelector('[data-menu]'), noon=[...menu.children].find(b=>b.textContent==='正午');
          check(!!noon,'M menu retains manual times');noon.click();await settled();
          check(T.current==='noon'&&sent[1]?.what==='daybreak','M selection reaches daylight and sends one event');
          await T.set('night');check(sent.length===2,'same change suppressed for sixty seconds');
          await T.set('dusk');check(sent.length===2,'repeated daylight also suppressed');
          check(terrain.every((o,i)=>o.geometry===geometry[i]),'all switches use the prepared geometry');
          check(!scene.children.filter(o=>o.name==='yard:far').some(o=>o.children.some(m=>m.material&&m.material.opacity<0)),'fade restores valid sky opacity');
          sampling=false;window.fetch=nativeFetch;
          document.body.textContent='DAYCYCLE_OK '+JSON.stringify({checks:checks.length,preparation,samples:T.samples,compute:W.info.compute});
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'DAYCYCLE_OK ', timeout=180)
        report = json.loads(out.removeprefix('DAYCYCLE_OK '))
        self.assertGreaterEqual(report['checks'], 25)
        print('DAYCYCLE_MEASURE ' + json.dumps(report, ensure_ascii=False), flush=True)
