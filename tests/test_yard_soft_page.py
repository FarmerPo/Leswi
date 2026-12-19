"""The real block renderer uses the common constraints; all state is temporary."""
import unittest
import pathlib
import re
import shutil
from unittest import mock

from memorynet.paths import find_edge
from tests import test_yard_first_person as yard_page


class YardSoftPageTests(unittest.TestCase):
    def test_tail_chair_collision_keeps_local_tip_between_boxes(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查尾巴避椅')
        page = (yard_page.YARD / 'soft_sim.js').read_text(encoding='utf-8')
        collision = page.split("    if (p.chairB && tb.len) {", 1)[1].split("    // (the floor:", 1)[0]
        script = r'''
        import * as THREE from 'three';
        try {
          await window.__waitForYardReady(); window.__pause = true;
          const lfA2 = new THREE.Vector3(), lfV = new THREE.Vector3(), tailTipWorld = new THREE.Vector3();
          const collide = (p, tb, b) => { if (p.chairB && tb.len) {
        ''' + collision + r'''
          };
          const wrap = new THREE.Group(), b = new THREE.Object3D();
          wrap.position.set(12,20,-8); wrap.rotation.y = 0.6;
          wrap.add(b); b.position.set(3,5,1); wrap.updateMatrixWorld(true);
          const box = (a,c) => [new THREE.Vector3(...a), new THREE.Vector3(...c)];
          const p = {wrap, chairB:[box([3.9,4,0],[5,6,2]), box([3.4,4,0.95],[3.8,6,2])]};
          const tb = {len:1, dir:new THREE.Vector3(1,0,0).transformDirection(wrap.matrixWorld), vel:new THREE.Vector3(1,2,3)};
          collide(p,tb,b);
          const tip = new THREE.Vector3(3.6,5,0.65);
          const expected = wrap.localToWorld(tip.clone()).sub(b.getWorldPosition(new THREE.Vector3())).normalize();
          if(lfV.distanceTo(tip)>1e-9) throw Error('local tip was overwritten between chair boxes');
          if(tb.dir.distanceTo(expected)>1e-9 || tb.vel.distanceTo(new THREE.Vector3(0.25,0.5,0.75))>1e-9)
            throw Error('both chair boxes must project the tail in order');
          document.body.textContent='YARD_TAIL_CHAIR_OK';
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_TAIL_CHAIR_OK', yard=False, timeout=90)

    def test_seated_tail_defaults_and_original_live_driver(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查尾巴动作')
        script = r'''
        import { wordsAt } from './motion.js';
        import { MOTIONS, DESK_TYPING } from './motions_lib.js';
        import { measureSoftParts } from './soft_obstacles.js';
        try {
          await window.__waitForYardReady(); window.__pause = true;
          let checks=0; const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
          for(const motion of [MOTIONS.坐下, MOTIONS.坐着看书, MOTIONS.坐垫正坐, DESK_TYPING]) {
            const start=wordsAt(motion,0), end=wordsAt(motion,motion.len);
            check(start.尾巴侧===0 && start.尾巴绕===0,'standing end of a seated action has no wrap');
            check(end.尾巴侧===85 && end.尾巴绕===165,'seated actions inherit the accepted sofa tail');
            check(wordsAt(motion,motion.len/2).尾巴绕<end.尾巴绕,'tail follows the reversible seat progress');
          }
          const sofa=wordsAt(MOTIONS.坐沙发,MOTIONS.坐沙发.len);
          check(sofa.尾巴侧===85 && sofa.尾巴绕===165,'explicit sofa tail remains unchanged');
          const own=wordsAt({chair:true,keys:[{t:0,尾巴侧:12,尾巴绕:34}]},0);
          check(own.尾巴侧===12 && own.尾巴绕===34,'authored tail channels win');
          for(const motion of [MOTIONS.待机,MOTIONS.躺下,MOTIONS.趴地上,MOTIONS.趴着看书]) {
            const words=wordsAt(motion,motion.len);
            check(words.尾巴侧===undefined && words.尾巴绕===undefined,'standing, lying and prone keep their original tail behavior');
          }
          const p=__people[0];
          __bench(5,undefined,undefined,false);
          check(p.tail.length>0 && p.tail.every(tb=>tb.dir && tb.vel),'original standing tail follow is active');
          const before=p.tail.map(tb=>tb.b.quaternion.clone());
          measureSoftParts(p,{metersPerUnit:__YARD.metersPerUnit});
          check(p.tail.every((tb,i)=>tb.b.quaternion.equals(before[i])),'diagnostics never overwrite the original tail');
          const caps=p.caps.map(c=>[c,c.a,c.b]), leg=p.legNow.map(l=>[l,l.q,l.disp]);
          __bench(30,undefined,undefined,false);
          check(p.caps.every((c,i)=>c===caps[i][0] && c.a===caps[i][1] && c.b===caps[i][2]),'leg collision vectors are reused');
          check(p.legNow.every((l,i)=>l===leg[i][0] && l.q===leg[i][1] && l.disp===leg[i][2]),'leg follow vectors and quaternions are reused');
          check(p.tail.every(tb=>tb.b.quaternion.toArray().every(Number.isFinite)),'original tail remains finite');
          document.body.textContent='YARD_TAIL_OK '+checks;
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_TAIL_OK ', yard=False, timeout=90)
        print(re.search(r'YARD_TAIL_OK [^<]*', out).group(0))

    def test_catchup_caps_physics_and_writes_visuals_once(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查院子补步')
        hooks = r'''
        const calls = {};
        const countedMove = moveOn, countedSprings = springs, countedGpu = gpuPush, countedFace = face, countedSoft = softStep;
        moveOn = (...args) => { calls.steps++; return countedMove(...args); };
        springs = (...args) => { calls.springs++; return countedSprings(...args); };
        gpuPush = (...args) => { calls.gpu++; return countedGpu(...args); };
        face = (...args) => { calls.face++; calls.faceDt = args[1]; return countedFace(...args); };
        softStep = (...args) => { calls.soft++; return countedSoft(...args); };
        window.__advanceForTest = (gap, display = true) => {
          for (const key of ['steps','springs','gpu','face','soft']) calls[key] = 0;
          if (gap !== null) simAt = performance.now() - gap;
          const before = t; advance(display);
          return { ...calls, elapsed: t - before, actors: actors.length };
        };
        '''
        copytree = shutil.copytree

        def instrument(src, dst, *args, **kwargs):
            result = copytree(src, dst, *args, **kwargs)
            if pathlib.Path(src) == yard_page.YARD:
                path = pathlib.Path(dst) / 'dyn.html'
                page = path.read_text(encoding='utf-8')
                path.write_text(page.replace('Object.assign(window, { __cam:', hooks + '\nObject.assign(window, { __cam:'), encoding='utf-8')
            return result

        script = r'''
        try {
          await window.__waitForYardReady();
          if(!window.__ready) throw Error('page not ready');
          window.__pause=true;
          const check=(ok,why)=>{if(!ok)throw Error(why);};
          const stall=__advanceForTest(800);
          check(stall.steps===3 && Math.abs(stall.elapsed-0.05)<1e-8,'drop the excess of an 800ms stall');
          check(stall.springs===3*stall.actors,'physics continues on every substep');
          check(stall.gpu===stall.actors && stall.face===stall.actors && stall.soft===stall.actors,'one visual write per actor on the last substep');
          check(Math.abs(stall.faceDt-0.05)<1e-8,'facial smoothing receives the simulated frame duration');
          const recovered=__advanceForTest(null);
          check(recovered.steps<=2,'discarded stall time is not paid back on the next frame');
          const hidden=__advanceForTest(50,false);
          check(hidden.steps===3 && hidden.springs===3*hidden.actors && !hidden.gpu && !hidden.face && !hidden.soft,'hidden simulation performs no visual writes');
          check(__advanceForTest(6000).steps===0,'sleep is not replayed');
          document.body.textContent='YARD_CATCHUP_OK '+JSON.stringify({stall,recovered,hidden});
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        with mock.patch.object(yard_page.shutil, 'copytree', instrument):
            out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_CATCHUP_OK ', yard=False, timeout=90)
        print(re.search(r'YARD_CATCHUP_OK [^<]*', out).group(0))

    def test_cached_furniture_and_four_bodies_at_four_desks(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查院子家具避障')
        script = r'''
        const errors=[]; addEventListener('error',e=>errors.push(e.message));
        addEventListener('unhandledrejection',e=>errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if(!window.__ready) throw Error('page not ready: '+errors.join(';'));
          window.__pause=true;
          let checks=0, maxStep=0, maxTurn=0, maxNearby=0;
          const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
          // Apply the paused page's clock reset before assigning explicit seated actions.
          __bench(1,undefined,undefined,false);
          const desks=[1,2,3,4].map(n=>__world.props.items.find(p=>p.id===`room-${n}-desk`));
          for(let round=0;round<4;round++) {
            __people.forEach((p,i)=>{if(p.chair)p.chair.userData.by=null;p.manual=null;__toDesk(p,desks[(i+round)%4].seats[0],null);});
            __bench(1,undefined,undefined,false);
            const boxes=__people.map(p=>p.furnitureBoxes[0]);
            check(boxes.every(Boolean),'every seated body has nearby furniture');
            for(let frame=0;frame<120;frame++) {
              __bench(1,undefined,undefined,frame%30===0);
              for(const p of __people) {
                maxNearby=Math.max(maxNearby,p.furnitureBoxes.length);
                maxStep=Math.max(maxStep,p.softReport.pushStepMetres);
                maxTurn=Math.max(maxTurn,p.softReport.pushTurnDegrees);
              }
            }
            check(__people.every((p,i)=>p.furnitureBoxes[0]===boxes[i]),'simulation ticks reuse cached furniture transforms');
            check(__people.every((p,i)=>p.chair===desks[(i+round)%4].seats[0]),'all four bodies remain on the assigned desks');
            check(__people.every(p=>p.softReport.gpuOverflow===0),'all nearby desk furniture fits the GPU collider budget');
            check(__avatar.furnitureBoxes.length===0 && __avatar.mesh.material.userData.capU.uSoftCount.value===0,'own body skips furniture springs and GPU boxes');
            dispatchEvent(new Event('yard-layout-changed'));__bench(1,undefined,undefined,false);
            check(__people.every((p,i)=>p.furnitureBoxes[0]!==boxes[i]),'committed layout changes rebuild furniture transforms');
          }
          check(maxStep<=0.02+1e-9 && maxTurn<=2+1e-9,'all desk frames retain smoothness limits');
          check(!errors.length,errors.join(';'));
          document.body.textContent='YARD_SOFT_DESKS_OK '+JSON.stringify({checks,maxStep,maxTurn,maxNearby,combinations:16});
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_SOFT_DESKS_OK ',
                                                      layout={'items': []}, phase_two=True, timeout=240)
        print(re.search(r'YARD_SOFT_DESKS_OK [^<]*', out).group(0))

    def test_real_renderer_soft_bones_and_furniture_shader(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查真实身体渲染')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const { softFurnitureBoxes, nearbyFurniture, measureSoftParts, SOFT_GPU_BOXES } = await import('./soft_obstacles.js');
          let checks=0;
          const check=(ok, why)=>{checks++; if(!ok) throw Error(why);};
          const renderer=new THREE.WebGLRenderer(), camera=new THREE.PerspectiveCamera();
          renderer.debug.onShaderError=()=>errors.push('soft shader compilation failed');
          const m=__YARD.metersPerUnit;
          for(const p of __people) {
            const rigid=Object.values(p.rig.b).map(b=>[b,b.position.clone(),b.quaternion.clone(),b.scale.clone()]);
            const at=p.wrap.position.clone().multiplyScalar(m);
            const boxes=softFurnitureBoxes([{kind:'chair',id:'test-chair',at:{x:at.x,y:at.y,z:at.z}}],m);
            p.furnitureBoxes=nearbyFurniture(p,boxes,m);
            const report=measureSoftParts(p,{metersPerUnit:m,seconds:1});
            check(report.nearby.length===6 && report.nearby.every(b=>b.name==='test-chair') && report.nearby.some(b=>b.seat),'live renderer reads seat, back and four chair legs, including the occupied seat');
            check(rigid.every(([b,v,q,s])=>b.position.equals(v)&&b.quaternion.equals(q)&&b.scale.equals(s)), 'soft pass never changes body/hands/legs');
            const U=p.mesh.material.userData.capU;
            check(U.uSoftMin.value.length===SOFT_GPU_BOXES && U.uSoftWorld.value.isMatrix4,'real cloth material has furniture uniforms');
            U.uSoftWorld.value.copy(p.mesh.matrixWorld); U.uSoftLocal.value.copy(p.mesh.matrixWorld).invert();
            U.uSoftMin.value[0].copy(boxes[0].min); U.uSoftMax.value[0].copy(boxes[0].max);
            U.uSoftCount.value=1; U.uSoftFloor.value=at.y/m;
            renderer.compile(p.wrap,camera);
            const material=p.mesh.material;
            p.mesh.material=p.furnitureMaterial;renderer.compile(p.wrap,camera);p.mesh.material=material;
            const suffix=window.__world?.dynamicLights?'-body-lamps-4-occlusion':'';
            check(p.bodyMaterial.customProgramCacheKey()==='clothpush'+suffix && p.furnitureMaterial.customProgramCacheKey()==='clothpush-furniture'+suffix,'both cloth variants retain distinct programs and share the room lamps');
          }
          __bench(2, undefined, undefined, false);
          check(__people.every(p => p.softReport.pushStepMetres <= 0.02 + 1e-9 && p.softReport.pushTurnDegrees <= 2 + 1e-9), 'real frame driver shares the bounded soft budget');
          renderer.dispose();
          check(!errors.length,errors.join(';'));
          document.body.textContent='YARD_SOFT_OK '+checks;
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_SOFT_OK ', yard=False, timeout=90)
        self.assertIn('YARD_SOFT_OK 18', out)


if __name__ == '__main__':
    unittest.main()
