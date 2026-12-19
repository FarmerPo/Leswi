"""Frame fallback, steady first-person eyes and real skinned lamp pixels."""
import pathlib
import re
import shutil
import unittest
from unittest.mock import patch

from memorynet.paths import find_edge
from tests import test_yard_first_person as yard


class YardLiveRegressionTests(unittest.TestCase):
    def run_page(self, script, marker, hooks='', **kwargs):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查院子页面')
        copytree = shutil.copytree

        def instrument(src, dst, *args, **options):
            result = copytree(src, dst, *args, **options)
            if pathlib.Path(src) == yard.YARD and hooks:
                path = pathlib.Path(dst) / 'dyn.html'
                text = path.read_text(encoding='utf-8')
                anchor = 'Object.assign(window, { __cam:'
                self.assertEqual(text.count(anchor), 1)
                path.write_text(text.replace(anchor, hooks + '\n' + anchor), encoding='utf-8')
            return result

        with patch.object(yard.shutil, 'copytree', instrument):
            return yard.YardFirstPersonTests.run_page(self, edge, script, marker, **kwargs)

    def test_timer_waits_for_frame_completion_and_covered_pages_keep_moving(self):
        page = (yard.YARD / 'dyn.html').read_text(encoding='utf-8')
        timer = re.search(r'setInterval\(\(\) => \{\n(  if \(!window.__pause && !frameRunning[^\n]+)\n\}, 100\);', page)
        self.assertIsNotNone(timer)
        hooks = r'''
        window.__checkFrameTimer = () => {
          const originalNow=performance.now.bind(performance), originalMove=moveOn, render=renderer.render;
          const saved={simAt,frameEndedAt,frameRunning,pause:window.__pause};
          let now=1000, calls=[];
          const check=(ok,why)=>{if(!ok)throw Error(why);};
          const tick=()=>{ TIMER_BODY };
          try {
            performance.now=()=>now;moveOn=(dt,at,display)=>calls.push({dt,display});
            window.__pause=false;frameEndedAt=now;simAt=800;frameRunning=false;
            tick();check(!calls.length,'a long completed frame must not trigger a timer catch-up');
            frameRunning=true;now=1201;tick();check(!calls.length,'a frame owns simulation until it completes');
            frameRunning=false;frameEndedAt=1201;now=1300;tick();check(!calls.length,'wait the full 100 ms after frame completion');
            now=1302;tick();check(calls.length===3 && calls.every(c=>!c.display),'no frames: at most three steps, no visual writes, including covered visible pages');
            check(calls.reduce((s,c)=>s+c.dt,0)<=0.05+1e-9,'background catch-up stays bounded');
            calls=[];tick();check(!calls.length,'the same elapsed time cannot run twice');
            window.__pause=true;renderer.render=()=>{now+=219;};frame();
            check(frameEndedAt===now && !frameRunning,'even an early-return slow frame records its completion');
            window.__pause=false;now++;tick();check(!calls.length,'a timer queued during a slow render stays out');
          } finally {
            performance.now=originalNow;moveOn=originalMove;renderer.render=render;
            simAt=saved.simAt;frameEndedAt=saved.frameEndedAt;frameRunning=saved.frameRunning;window.__pause=saved.pause;
          }
        };
        '''.replace('TIMER_BODY', timer[1])
        self.run_page(r'''
        try {await window.__waitForYardReady();__checkFrameTimer();document.body.textContent='YARD_TIMER_OK';}
        catch(e){document.body.textContent='FAILED: '+e.stack;}
        ''', 'YARD_TIMER_OK', hooks=hooks, yard=False)

    def test_idle_does_not_move_first_person_eyes_and_back_hug_clears_head(self):
        hooks=r'''
        window.__checkTightRelease=()=>{
          const p=avatar,q=people[0],floor=WALK_WORLD.standAt;
          actors.forEach((a,i)=>a.wrap.position.set(200+i*30,0,150));
          p.wrap.position.set(0,0,0);q.wrap.position.set(0,0,-8.5);
          p.manual.pos.copy(p.wrap.position);q.manual={pos:q.wrap.position.clone(),yaw:0,walking:false};
          p.inter={kind:'back',role:'init',other:q,phase:'together'};
          q.inter={kind:'back',role:'recv',other:p,phase:'together'};
          WALK_WORLD.standAt=(x,z)=>({ok:Math.abs(x)<0.1 && z>=-13 && z<=0.1,y:0});
          try {
            releasePair(p,qt(p));
            if(p.inter||q.inter||p.manual.pos.distanceTo(q.manual.pos)<12)throw Error('release must move the partner when the initiator has no free exit');
          }finally{WALK_WORLD.standAt=floor;}
        };
        '''
        script = r'''
        import * as THREE from 'three';
        try {
          await window.__waitForYardReady();window.__pause=true;
          const check=(ok,why)=>{if(!ok)throw Error(why);}, input=__yardInput, p=__avatar, m=__YARD.metersPerUnit;
          __people.forEach((q,i)=>q.manual={pos:new THREE.Vector3(120+i*25,0,120),yaw:0,walking:false});
          document.querySelector('#yard-input [data-mode]').click();__bench(1,undefined,undefined,false);
          const at=__cam.position.clone(), look=__cam.quaternion.clone();let maxMove=0,maxTurn=0;
          for(let i=0;i<180;i++){
            __bench(1,undefined,undefined,false);
            maxMove=Math.max(maxMove,__cam.position.distanceTo(at)*m);maxTurn=Math.max(maxTurn,__cam.quaternion.angleTo(look));
          }
          check(maxMove<0.001 && maxTurn<0.001,'idle body sway reaches the lens: '+JSON.stringify({maxMove,maxTurn}));
          const oldLook=__cam.quaternion.clone();input.lookAt(__cam.position.clone().add(new THREE.Vector3(20,3,-50)));__bench(1,undefined,undefined,false);
          check(__cam.quaternion.angleTo(oldLook)>0.1,'user look still turns the lens');
          const old=p.manual.pos.clone();dispatchEvent(new KeyboardEvent('keydown',{code:'KeyW',bubbles:true}));__bench(30,undefined,undefined,false);
          dispatchEvent(new KeyboardEvent('keyup',{code:'KeyW',bubbles:true}));
          check(p.manual.pos.distanceTo(old)*m>0.1,'user walking still moves the lens');
          const {runYardPersonChecks}=await import('./yard_input.js');
          runYardPersonChecks([0]);
          document.querySelector('#yard-input [data-mode]').click();__bench(1,undefined,undefined,false);
          check(p.byName.Head.position.distanceTo(p.rig.rest.Head.p)<1e-8,'leaving first person restores the authored head attachment');
          __checkTightRelease();
          document.body.textContent='YARD_STEADY_HUG_OK '+JSON.stringify({maxMove,maxTurn});
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        self.run_page(script, 'YARD_STEADY_HUG_OK ', hooks=hooks, yard=False, timeout=120)

    def test_night_desk_lamp_lights_skinned_body_and_both_cloth_variants(self):
        script = r'''
        import * as THREE from 'three';
        import {lightForWorld} from './yard_world.js';
        try {
          await window.__waitForYardReady();window.__pause=true;await __world.props.ready;
          const check=(ok,why)=>{if(!ok)throw Error(why);}, lights=__world.dynamicLights;
          const scene=__people[0].wrap.parent, p=__people[0];lightForWorld(scene,'night');scene.background=null;scene.fog=null;
          const lamps=__world.props.snapshot().fixtures.filter(f=>f.kind==='lamp').map(f=>lights.get(f.id)).filter(Boolean);
          check(lamps.length,'actual room lamps are registered');
          const lamp=lamps.find(l=>/desk|lamp/.test(l.id));check(lamp,'actual desk lamp exists');
          const states=lamps.map(l=>l.enabled);lamps.forEach(l=>l.enabled=false);lamp.enabled=true;
          const at=new THREE.Vector3(...lamp.p);if(lamp.object)lamp.object.localToWorld(at);
          let spot;
          for(const distance of [18,26,35])for(const [x,z]of [[1,0],[-1,0],[0,1],[0,-1]]){
            const floor=__world.standAt(at.x+x*distance,at.z+z*distance,6);
            if(floor.ok && !spot)spot=new THREE.Vector3(at.x+x*distance,floor.y,at.z+z*distance);
          }
          check(spot,'a free standing point beside the desk lamp');
          p.manual={pos:spot,yaw:0,walking:false};p.nav=null;p.stay=true;
          __bench(2,undefined,undefined,false);
          const renderer=new THREE.WebGLRenderer(), target=new THREE.WebGLRenderTarget(48,48), pixels=new Uint8Array(48*48*4);
          const camera=new THREE.OrthographicCamera(-8,8,10,-10,0.1,200);
          scene.traverse(o=>{if(o.isLight)o.layers.enable(30);});
          camera.layers.set(30);p.mesh.layers.enable(30);renderer.setRenderTarget(target);
          const errors=[];renderer.debug.onShaderError=()=>errors.push('body shader failed');
          const center=p.wrap.position.clone().add(new THREE.Vector3(0,27,0));
          const axis=center.clone().sub(at).setY(0).normalize();
          const pixel=(side,on)=>{
            lamp.enabled=on;camera.position.copy(center).addScaledVector(axis,side*60);camera.lookAt(center);
            renderer.render(scene,camera);renderer.readRenderTargetPixels(target,0,0,48,48,pixels);
            let sum=0,hits=0;for(let i=0;i<pixels.length;i+=4)if(pixels[i+3]){sum+=pixels[i]+pixels[i+1]+pixels[i+2];hits++;}
            check(hits>10,'body must be drawn: '+JSON.stringify({calls:renderer.info.render.calls,hits,at:at.toArray(),center:center.toArray(),body:p.wrap.position.toArray(),head:p.byName.Head.getWorldPosition(new THREE.Vector3()).toArray(),count:p.mesh.material.userData.lampCount?.value,errors}));return sum;
          };
          renderer.setClearColor(0,0);const rows=[];
          for(const mat of [p.bodyMaterial,p.furnitureMaterial]){
            p.mesh.material=mat;
            const frontDark=pixel(-1,false),frontLit=pixel(-1,true),backDark=pixel(1,false),backLit=pixel(1,true);
            const front=frontLit-frontDark,back=backLit-backDark;
            rows.push({frontDark,frontLit,backDark,backLit,front,back,count:mat.userData.lampCount?.value,lamp:{id:lamp.id,at:at.toArray(),world:lamp.world.toArray(),r:lamp.r,k:lamp.k},center:center.toArray(),errors});
            check(front>frontDark*0.15 && front>Math.max(100,back*2),'lamp-facing skin is brighter than the back: '+JSON.stringify(rows));
            check(mat.userData.capU && mat.userData.lampCount.value>0,'cloth push and room lights coexist');
          }
          check(!errors.length,errors.join(';'));p.mesh.layers.disable(30);lamps.forEach((l,i)=>l.enabled=states[i]);
          target.dispose();renderer.dispose();document.body.textContent='YARD_BODY_LAMP_OK '+JSON.stringify(rows);
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        out=self.run_page(script, 'YARD_BODY_LAMP_OK ',timeout=180,bake=False)
        print(re.search(r'YARD_BODY_LAMP_OK [^<]*',out).group(0))

    def test_two_and_four_walkers_measure_each_frame_without_resampling_the_whole_route(self):
        script = r'''
        import * as THREE from 'three';
        try {
          await window.__waitForYardReady();window.__pause=true;
          const check=(ok,why)=>{if(!ok)throw Error(why);}, H=__YARD.house, m=__YARD.metersPerUnit, nav=__yardNav;
          const near=(x,z)=>nav.nearest(new THREE.Vector3(x,H.floor,z),false).pos.clone(), rows=[];
          __avatar.manual.pos.copy(near(H.west.x0+20,H.west.z1-30));
          const stand=__world.standAt, clear=nav.clearFor;let sampling=false,queries=0,calls=0,longCalls=0,smallCalls=0;
          __world.standAt=(...args)=>{if(sampling)queries++;return stand(...args);};
          nav.clearFor=(...args)=>{calls++;if(args[0].distanceTo(args[1])*m>0.5)longCalls++;else smallCalls++;sampling=true;try{return clear(...args);}finally{sampling=false;}};
          for(const count of [2,4]){
            __people.forEach((p,i)=>{p.stay=true;p.nav=null;p.manual={pos:near(H.doors[i]-15,(H.gallery.z0+H.gallery.z1)/2),yaw:0,walking:false};});
            __bench(2,undefined,undefined,false);
            const origins=__people.map(p=>p.wrap.position.clone());
            __people.slice(0,count).forEach((p,i)=>{
              p.manual=null;p.nav={kind:'cmd',job:{kind:'go',p,member:p.member,id:`measure-${count}-${i}`},phase:'walk',pos:p.wrap.position.clone(),yaw:0,stand:near(H.doors[i]-8,H.z1-H.doorIn-30),t0:p.lastT};
            });
            queries=calls=longCalls=smallCalls=0;const samples=[];
            for(let frame=0;frame<80;frame++){
              const at=performance.now();__bench(1,undefined,undefined,false);samples.push(performance.now()-at);
              await new Promise(r=>setTimeout(r,0));
            }
            const distances=__people.slice(0,count).map((p,i)=>p.wrap.position.distanceTo(origins[i])*m);
            check(distances.every(d=>d>0.5),'all simultaneous walkers actually advance: '+distances);
            check(calls>=count*70 && smallCalls>=count*80 && longCalls<=count*5,'terminal checks occur every 0.3 seconds while every small step stays checked: '+JSON.stringify({calls,queries,longCalls,smallCalls}));
            samples.sort((a,b)=>a-b);rows.push({count,frames:samples.length,meanMs:samples.reduce((a,b)=>a+b)/samples.length,p95Ms:samples[75],maxMs:samples.at(-1),distances,calls,queries,longCalls,smallCalls});
            if(count===4)check(rows.at(-1).meanMs<20,'four walkers must average below 20 ms: '+JSON.stringify(rows.at(-1)));
          }
          nav.clearFor=clear;__world.standAt=stand;document.body.textContent='YARD_MULTI_WALK_OK '+JSON.stringify(rows);
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        out=self.run_page(script,'YARD_MULTI_WALK_OK ',timeout=180,bake=False)
        print(re.search(r'YARD_MULTI_WALK_OK [^<]*',out).group(0))

    def test_four_walkers_measure_normal_rendered_frames_including_catchup(self):
        hooks=r'''
        window.__walkingFrames=[];let frameSteps=0;const actualMove=moveOn;
        moveOn=(...args)=>{frameSteps++;return actualMove(...args);};
        renderer.setAnimationLoop(()=>{
          frameSteps=0;frame();
          if(window.__measuringWalk)window.__walkingFrames.push({moveMs:lastMove,drawMs:lastDraw,steps:frameSteps});
        });
        '''
        script=r'''
        import * as THREE from 'three';
        try{
          await window.__waitForYardReady();window.__pause=true;
          const H=__YARD.house,m=__YARD.metersPerUnit,nav=__yardNav,hall=(H.gallery.z0+H.gallery.z1)/2;
          const near=(x,z)=>nav.nearest(new THREE.Vector3(x,H.floor,z),false).pos.clone();
          __avatar.manual.pos.copy(near(H.west.x0+20,H.west.z1-30));
          __people.forEach((p,i)=>{p.stay=true;p.manual={pos:near(H.doors[i]-15,hall),yaw:0,walking:false};});
          __bench(2,undefined,undefined,false);const origins=__people.map(p=>p.wrap.position.clone());
          __people.forEach((p,i)=>{
            p.manual=null;p.nav={kind:'cmd',job:{kind:'go',p,member:p.member,id:'real-frame-'+i},phase:'walk',pos:p.wrap.position.clone(),yaw:0,stand:near(H.doors[i]-8,H.z1-H.doorIn-30),t0:p.lastT};
          });
          __controls.target.set((H.doors[0]+H.doors[3])/2,H.floor+25,hall-30);
          __cam.position.copy(__controls.target).add(new THREE.Vector3(0,200,550));__controls.update();
          window.__measuringWalk=true;window.__pause=false;
          while(__walkingFrames.length<120)await new Promise(r=>setTimeout(r,10));
          window.__pause=true;window.__measuringWalk=false;
          const frames=__walkingFrames, times=frames.map(f=>f.moveMs).sort((a,b)=>a-b),distances=__people.map((p,i)=>p.wrap.position.distanceTo(origins[i])*m);
          if(frames.some(f=>f.steps>3)||!distances.every(d=>d>0.1))throw Error('not four bounded simultaneous walkers: '+JSON.stringify({distances,frames}));
          const report={frames:frames.length,meanMoveMs:times.reduce((a,b)=>a+b)/times.length,p95MoveMs:times[Math.floor(times.length*.95)],maxMoveMs:times.at(-1),meanDrawMs:frames.reduce((s,f)=>s+f.drawMs,0)/frames.length,maxSteps:Math.max(...frames.map(f=>f.steps)),distances};
          if(!(report.meanMoveMs<20))throw Error('four walkers must average below 20 ms: '+JSON.stringify(report));
          document.body.textContent='YARD_FOUR_FRAMES_OK '+JSON.stringify(report);
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        # The instrumented dyn.html has a different hash. Keep its bake out of the shared cache.
        out=self.run_page(script,'YARD_FOUR_FRAMES_OK ',hooks=hooks,cold=True,timeout=180)
        print(re.search(r'YARD_FOUR_FRAMES_OK [^<]*',out).group(0))
