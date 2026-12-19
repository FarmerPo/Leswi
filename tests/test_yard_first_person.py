"""First-person clicks, player gestures and walking pairs on an isolated real page."""
import http.server
import json
import os
import pathlib
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse

from memorynet.web import find_edge
from tests import yard_server
from tests.edge_flags import HEADLESS
from tests.yard_server import handler


YARD = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'
# (11-13, measured: a page's own ceiling also had to cover waiting for the whole yard to be baked into the shared cache
#  -- by itself or by another test process -- 20-45 s, more with the yard groups side by side. The doorway checks take
#  40-58 s, so with the bake in front they ran past 90 s in three publishes, and alone in a clean copy they took 79-88 s
#  where the warm page takes 42-48 s. So the bake is done first, by a page of its own with a ceiling of its own, and a
#  test page's ceiling is for its own work only. Its ceiling is 120 s, near three times the slowest bake measured, and
#  each bake prints how long it took, so a creeping bake shows before it fails.)
BAKE_TIMEOUT = 120
_BAKED = set()       # shared-cache sources this process has seen baked
_BAKE = r'''
        try {
          await window.__waitForYardReady();
          document.body.textContent = 'YARD_BAKED';
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
'''


PHASE_TWO_OFF = 'export const ROOM_PHASE2_ENABLED = false;'


def switch_phase_two_on(yard):
    """The four-room phase two, in a test's own copy of the yard only; the project's switch stays off."""
    styles = pathlib.Path(yard) / 'furniture_styles.js'
    text = styles.read_text(encoding='utf-8')
    if PHASE_TWO_OFF not in text:
        raise AssertionError('第二阶段总开关的写法变了，测试找不到它（furniture_styles.js）')
    styles.write_text(text.replace(PHASE_TWO_OFF, 'export const ROOM_PHASE2_ENABLED = true;'), encoding='utf-8')


def _shared_cache(phase_two):
    """yard_cache keeps one yard per folder, so the phase-two yard has a shared folder of its own: in the same one
    the two would replace each other and every other page would bake again."""
    return yard_server.CACHE / 'phase-two' if phase_two else yard_server.CACHE


def _source(phase_two):
    from memorynet import yard_cache
    source = yard_cache.identity(YARD, {'items': []})['source']
    if not phase_two:
        return source
    with tempfile.TemporaryDirectory(prefix='leswi-yard-source-', ignore_cleanup_errors=True) as folder:
        for name in yard_cache.sources(YARD):
            (pathlib.Path(folder) / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(YARD / name, pathlib.Path(folder) / name)
        switch_phase_two_on(folder)
        two = yard_cache.identity(folder, {'items': []})['source']
    if two == source:   # the switch must be in the fingerprint, or the two phases would read each other's yard
        raise AssertionError('缓存指纹没有算进 furniture_styles.js，第一、第二阶段会读到对方的院子')
    return two


def _bake_shared_cache(test, edge, phase_two=False):
    source, cache = _source(phase_two), _shared_cache(phase_two)
    if source in _BAKED or yard_server._read(cache, source) is not None:
        _BAKED.add(source)
        return
    if os.environ.get('LESWI_YARD_PREBAKED') and not phase_two:    # memorynet/testrun.py PREBAKED: the runner baked it, or said why not
        raise AssertionError('测试运行器在普通测试阶段烤的共用院子缓存里没有院子（烘焙失败的原文在运行器输出里）；'
                             '这里不另行烘焙')
    # (another process may be baking it just now: this page then waits for that file, see yard_server)
    began = time.time()
    YardFirstPersonTests.run_page(test, edge, _BAKE, 'YARD_BAKED', timeout=BAKE_TIMEOUT, bake=False, phase_two=phase_two)
    if yard_server._read(cache, source) is None:
        raise AssertionError('院子烘焙页面已结束，但共用缓存里仍没有院子')
    _BAKED.add(source)
    print(f'{"第二阶段" if phase_two else ""}院子烘焙（含等别的测试烘焙）：{time.time() - began:.1f} 秒，上限 {BAKE_TIMEOUT} 秒', flush=True)


def prebake():
    """The test runner's background bake (memorynet/testrun.py YARD_BAKE), run while the ordinary groups run. -> exit
    code; a failure raises with the page's own diagnosis."""
    edge = find_edge()
    if not edge:
        print('没有 Edge，不烤院子共用缓存（院子页面测试也会跳过）', flush=True)
        return 0
    _bake_shared_cache(unittest.TestCase(), edge)
    return 0


def _note_timing(test, launched, marks):
    """With LESWI_YARD_TIMING set to a file: one JSON line per page -- Edge start, page open (bodies, yard, cache),
    the checks, Edge exit -- so a slow group shows where its time goes."""
    path = os.environ.get('LESWI_YARD_TIMING')
    if not path:
        return
    now, page = time.time(), marks.get('page', {})
    first, done = marks.get('first'), marks.get('done')
    ready, end = float(page.get('ready', -1)), float(page.get('end', -1))
    row = {'test': test.id(), 'pid': os.getpid(), 'total': round(now - launched, 1),
           'edge_start': round(first - launched, 1) if first else None,
           'ready_after': round(marks['ready'] - launched, 1) if 'ready' in marks else None,
           'open': round(ready / 1000, 1) if ready >= 0 else None,
           'checks': round((end - ready) / 1000, 1) if ready >= 0 else None,
           'edge_exit': round(now - done, 1) if done else None,
           'build_ms': page.get('build'), 'light_ms': page.get('light'), 'tiles': page.get('tiles'), 'cache': marks.get('cache'),
           'stage': page.get('stage')}
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')


class YardFirstPersonTests(unittest.TestCase):
    def test_body_clicks_talk_and_player_gestures(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行第一人称检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        const ready = async () => {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page failed to load: ' + errors.join('; '));
        };
        try {
          await ready(); window.__pause = true;
          const { bodyPart, runYardPersonChecks } = await import('./yard_input.js');
          const input = __yardInput, body = __avatar, people = __people, canvas = document.querySelector('canvas');
          const hud = document.querySelector('#yard-input'), select = hud.querySelector('[data-self-motion]');
          const menu = hud.querySelector('[data-menu]'), field = hud.querySelector('[data-say]');
          const status = () => hud.querySelector('[data-status]').textContent;
          let count = 0;
          const check = (ok, name) => { count++; if (!ok) throw Error(name + ': ' + status()); };
          const frame = n => __bench(n, undefined, undefined, false);
          const key = (code, opts = {}, target = window) => target.dispatchEvent(new KeyboardEvent('keydown', {code, bubbles:true, cancelable:true, ...opts}));
          const escape = () => key('Escape');
          check(!__yardNav && !__yardSense && !__world.props && __FURN.length === 0, 'empty stage has no map, routes or furniture');
          check(__world.standAt(0,0).on === 'stage' && __world.standAt(499,0,1).ok && !__world.standAt(500,0,1).ok, 'stage floor and edge match');
          check(hud.querySelector('[data-self]').hidden, 'solo controls hidden in overview');
          hud.querySelector('[data-mode]').click(); frame(2);
          check(input.active && !hud.querySelector('[data-self]').hidden, 'solo controls available in first person');
          const start = body.manual.pos.clone(); key('KeyW'); frame(20);
          dispatchEvent(new KeyboardEvent('keyup', {code:'KeyW'})); frame(1);
          check(body.manual.pos.distanceTo(start) * __YARD.metersPerUnit > 0.3 && body.manual.pos.y === 0, 'player walks on the empty stage');
          const available = [...select.options].map(o => o.value);
          check(['挥手','点头','拍手'].every(n => available.includes(n)), 'existing solo gestures available');
          check(['牵手','公主抱','被摸头','坐下','拿书','插花','趴地上'].every(n => !available.includes(n)), 'paired and prop actions use their own controls');
          const untouched = people.map(p => p.rig.layers.act);
          for (const [name, bone] of [['挥手','RightArm'],['点头','Head'],['拍手','LeftArm']]) {
            select.value = name; const before = body.byName[bone].quaternion.clone();
            hud.querySelector('[data-self-play]').click(); frame(50);
            check(body.rig.layers.act?.name === name && body.byName[bone].quaternion.angleTo(before) > 0.01, name + ' animates player skeleton');
            check(people.every((p,i) => p.rig.layers.act === untouched[i]), name + ' leaves members alone');
            if (name === '拍手') hud.querySelector('[data-self-stop]').click(); else escape();
            check(body.rig.layers.act?.ending, name + ' can stop'); frame(60);
          }
          // (11-14) R opens the kinds of one's own motions, then the motions of a kind; Esc goes back one step.
          key('KeyR'); check(input.layer === 'menu' && menu.childElementCount > 0, 'R opens the kinds of own motions');
          const kinds = [...menu.children].map(b => b.textContent); let found = false;
          for (let k = 0; k < kinds.length && k < 9 && !found; k++) {
            key('Digit' + (k + 1));
            if (![...menu.children].some(b => b.textContent === '挥手')) { key('Escape'); continue; }
            found = true; key('Escape');
            check(input.layer === 'menu' && [...menu.children].map(b => b.textContent).join() === kinds.join(), 'Esc in the motions goes back to the kinds');
            key('Digit' + (k + 1)); [...menu.children].find(b => b.textContent === '挥手').click();
          }
          frame(1);
          check(found && body.rig.layers.act?.name === '挥手' && !body.rig.layers.act.ending && input.layer === 'none', 'R menu plays the chosen gesture');
          const started = body.rig.layers.act; key('KeyR', {repeat:true});
          check(body.rig.layers.act === started && input.layer === 'none', 'holding R does not restart gesture');
          key('KeyW'); check(body.rig.layers.act.ending, 'walking stops solo gesture');
          dispatchEvent(new KeyboardEvent('keyup', {code:'KeyW'})); frame(60);
          key('KeyR', {}, select); check(!body.rig.layers.act || body.rig.layers.act.ending, 'select focus owns letter keys');
          select.blur();
          hud.querySelector('[data-self-play]').click(); frame(240);
          check(!body.rig.layers.act && status()==='自己的动作已结束', 'solo gesture finishes naturally');
          const rect = canvas.getBoundingClientRect();
          const clickOtherPart = q => {
            const mesh = q.mesh, ix = mesh.geometry.index, ray = new THREE.Raycaster(); mesh.computeBoundingSphere();
            for (let k = 0; k < ix.count; k += 3) {
              const a=ix.getX(k), b=ix.getX(k+1), c=ix.getX(k+2), face={a,b,c};
              if (bodyPart({object:mesh,face}) !== null) continue;
              const point = [a,b,c].reduce((v,i) => v.add(mesh.getVertexPosition(i,new THREE.Vector3())),new THREE.Vector3()).divideScalar(3);
              mesh.localToWorld(point); point.project(__cam);
              if (Math.abs(point.x)>=1 || Math.abs(point.y)>=1 || point.z < -1 || point.z > 1) continue;
              const x=rect.left+(point.x+1)*rect.width/2, y=rect.top+(1-point.y)*rect.height/2;
              ray.setFromCamera(new THREE.Vector2((x-rect.left)/rect.width*2-1,-(y-rect.top)/rect.height*2+1),__cam);
              const hit=ray.intersectObjects(people.map(p=>p.wrap),true)[0];
              if (!hit || hit.object!==mesh || bodyPart(hit)!==null) continue;
              canvas.dispatchEvent(new MouseEvent('click',{button:0,clientX:x,clientY:y,bubbles:true})); return true;
            }
            return false;
          };
          for (const [i,q] of people.entries()) {
            people.forEach((p,j) => { p.manual={pos:new THREE.Vector3(200+j*25,0,160),yaw:0,walking:false}; });
            q.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
            input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
            check(clickOtherPart(q), 'real unassigned triangle clickable for body ' + i); frame(150);
            check([...menu.children].map(b=>b.textContent).join(',')==='对话,摸头,摸脸,牵手,抱起,从后面搂住', 'body click opens person menu ' + i);
            const memberAction=q.rig.layers.act;
            key('KeyR'); check(q.rig.layers.act===memberAction && !body.rig.layers.act, 'solo gesture blocked during member selection');
            menu.firstElementChild.click();
            check(input.layer==='talk' && document.activeElement===field, 'left-click route reaches talk ' + i);
            key('KeyR',{},field); check(input.layer==='talk' && !body.rig.layers.act, 'typing R stays in talk');
            const lines=[], listen=e=>{lines.push(e.detail);e.preventDefault();}; addEventListener('yard:say',listen);
            field.value='你好'; field.form.requestSubmit(); removeEventListener('yard:say',listen);
            check(lines.length===1 && lines[0].to.member===q.member && lines[0].text==='你好', 'talk addressed to selected member ' + i);
            escape(); escape(); frame(2);
            check(input.layer==='none', 'Esc releases selection ' + i);
          }
          // Both locked and free-pointer paths use the same click handler; only a click releases the lock.
          const q=people[0]; q.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
          input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0,32,0))); frame(2);
          let unlocks=0;
          Object.defineProperty(document,'pointerLockElement',{configurable:true,get:()=>canvas});
          document.exitPointerLock=()=>{unlocks++;Object.defineProperty(document,'pointerLockElement',{configurable:true,value:null});document.dispatchEvent(new Event('pointerlockchange'));};
          canvas.dispatchEvent(new MouseEvent('click',{button:0,bubbles:true})); frame(150);
          check(unlocks===1 && menu.childElementCount===6, 'locked left click unlocks mouse and opens menu');
          escape(); frame(2);
          body.manual.pos.set(0,0,190); frame(2); input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          check(clickOtherPart(q) && input.layer==='none' && status().includes('走近'), 'distant body click gives distance feedback');
          const interactions=runYardPersonChecks([0,1,2,3]), oldCount=interactions.length;
          check(oldCount>=70, 'existing four-body part interactions still pass');
          check(interactions.filter(c=>c.name.includes('player leads and both move equally')).length===8,
            'all four bodies walked while holding hands and carrying');
          {
            people.forEach((p,j)=>p.manual={pos:new THREE.Vector3(200+j*25,0,160),yaw:0,walking:false});
            const q=people[0];
            q.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
            input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
            key('KeyE'); frame(150); [...menu.children].find(b=>b.textContent==='从后面搂住').click();
            for(let n=0; n<900 && !['together','carry'].includes(body.inter?.phase); n++) frame(1);
            frame(2);
            const at=body.wrap.position.clone(); key('KeyW'); frame(20);
            dispatchEvent(new KeyboardEvent('keyup',{code:'KeyW'}));
            check(!body.inter.travel && body.wrap.position.distanceTo(at)<.01, 'back hug remains stationary');
            escape(); frame(120);
          }
          select.value='挥手'; hud.querySelector('[data-self-play]').click(); frame(1); hud.querySelector('[data-mode]').click();
          check(!input.active && hud.querySelector('[data-self]').hidden && body.rig.layers.act?.ending, 'leaving first person stops solo gesture');
          check(!errors.length, 'no uncaught page errors: '+errors.join('; '));
          document.body.textContent='YARD_FIRST_PERSON_OK '+count+' new / '+oldCount+' existing';
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        self.run_page(edge, script, 'YARD_FIRST_PERSON_OK ', yard=False)

    def test_pairs_climb_real_house_stairs(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行第一人称检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page failed to load');
          window.__pause = true;
          const input=__yardInput, body=__avatar, people=__people, hud=document.querySelector('#yard-input'), menu=hud.querySelector('[data-menu]');
          let count=0;
          const check=(ok,name)=>{count++;if(!ok) throw Error(name+': '+hud.querySelector('[data-status]').textContent);};
          const frame=n=>__bench(n,undefined,undefined,false);
          const key=code=>dispatchEvent(new KeyboardEvent('keydown',{code,bubbles:true,cancelable:true}));
          const escape=()=>key('Escape');
          hud.querySelector('[data-mode]').click(); frame(2);
          for (const kind of ['牵手','抱起']) {
            people.forEach((p,j)=>p.manual={pos:new THREE.Vector3(200+j*25,0,160),yaw:0,walking:false});
            const q=people[0], m=__YARD.metersPerUnit, r=.2/m;
            q.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
            input.lookAt(q.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
            key('KeyE'); frame(150); [...menu.children].find(b=>b.textContent===kind).click();
            for(let n=0; n<900 && !['together','carry'].includes(body.inter?.phase); n++) frame(1);
            frame(2);
            const travel=body.inter.travel, wide=r+Math.max(travel.offset.length(),kind==='抱起'?.35/m:0);
            const partner=(v,a)=>travel.offset.clone().applyAxisAngle(new THREE.Vector3(0,1,0),a-travel.yaw).add(v);
            let stair;
            for(const a of __yardNav.nodes) {
              for(const b of a.links) {
                const rise=(b.pos.y-a.pos.y)*m;
                if(rise<.1 || rise>.18) continue;
                const d=b.pos.clone().sub(a.pos).setY(0), angle=Math.atan2(-d.x,-d.z);
                if([a,b].every(c=>{const v=partner(c.pos,angle); return __world.standAt(c.pos.x,c.pos.z,wide).ok && __world.standAt(v.x,v.z,r).ok;})) {stair={a,b,d};break;}
              }
              if(stair) break;
            }
            check(!!stair, kind+' has a real passable house stair');
            body.manual.pos.copy(stair.a.pos); frame(2);
            input.lookAt(__cam.position.clone().add(stair.d)); frame(2);
            const n=Math.ceil(stair.d.length()*m/1.25*60)+1;
            key('KeyW'); frame(n); dispatchEvent(new KeyboardEvent('keyup',{code:'KeyW'})); frame(1);
            check(body.manual.pos.y>stair.a.pos.y && Math.abs(body.wrap.position.y-__world.standAt(body.wrap.position.x,body.wrap.position.z,r).y)<1e-6,
              kind+' climbs a real stair without sinking');
            if(kind==='牵手') check(Math.abs(q.wrap.position.y-__world.standAt(q.wrap.position.x,q.wrap.position.z,r).y)<1e-6, 'hand partner follows stair height');
            else check(q.wrap.position.y>body.wrap.position.y && Math.abs(body.inter.from.pos.y-__world.standAt(body.inter.from.pos.x,body.inter.from.pos.z,r).y)<1e-6,
              'carried partner stays aloft with grounded landing point');
            key('KeyS'); frame(n); dispatchEvent(new KeyboardEvent('keyup',{code:'KeyS'})); frame(1);
            check(body.manual.pos.distanceTo(stair.a.pos)<.01, kind+' descends the same stair');
            escape(); frame(120);
            check(!body.inter && !q.inter && Math.abs(q.wrap.position.y-__world.standAt(q.wrap.position.x,q.wrap.position.z,r).y)<1e-6,
              kind+' releases safely after the stairs');
          }
          check(!errors.length, 'no uncaught page errors: '+errors.join('; '));
          document.body.textContent='YARD_STAIRS_OK '+count;
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        self.run_page(edge, script, 'YARD_STAIRS_OK ')

    def test_standing_head_neck_and_own_body(self):
        self.check_body_view(furniture=False)

    def test_lounger_lying_and_own_body_when_seated(self):
        self.check_body_view(furniture=True)

    def test_lying_in_bed_head_stops_short_of_the_headboard(self):
        # User: lying in bed one could tip the head back and look at the headboard. Measured before the fix: the look
        # went 71° past straight up toward the head end and the headboard filled the view.
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行第一人称检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page failed to load: ' + errors.join('; '));
          const W = __world, P = W.props, m = __YARD.metersPerUnit, N = __yardNav, input = __yardInput, body = __avatar;
          const check = (ok, name) => { if (!ok) throw Error(name); };
          const frame = n => __bench(n, undefined, undefined, false);
          const until = (ok, n = 800) => { for (let i = 0; i < n && !ok(); i++) frame(1); return ok(); };
          __people.forEach((p, i) => { p.manual = {pos: new THREE.Vector3(210 + i * 25, 0, 180), yaw: 0, walking: false}; });
          await P.ready;
          const bed = P.items.find(p => p.id === 'room-1-bed'), node = bed.lie.point, prop = bed.object;
          const hipL = node.userData.hip, headL = node.userData.head;
          const exit = node.userData.exits.map(p => prop.localToWorld(p.clone())).find(p => W.standAt(p.x, p.z, N.radius).ok);
          check(!!exit, 'the bed has a clear side');
          body.manual.pos.copy(exit); frame(1);
          document.querySelector('#yard-input [data-mode]').click(); frame(2);
          input.lookAt(prop.localToWorld(hipL.clone())); frame(1);
          dispatchEvent(new KeyboardEvent('keydown', {code: 'KeyE', bubbles: true, cancelable: true}));
          check(until(() => input.seated && body.rig.layers.act?.name === '躺下'), 'lies down on the bed'); frame(300);
          const toHead = prop.localToWorld(headL.clone()).sub(prop.localToWorld(hipL.clone())).setY(0).normalize();
          const headAxis = headL.clone().sub(hipL).setY(0).normalize();
          // (the headboard: the bed beyond the pillow and well above it)
          const onBoard = p => { const l = prop.worldToLocal(p.clone()); return l.clone().sub(headL).dot(headAxis) > 0.02 / m && l.y > headL.y + 0.12 / m; };
          const rc = new THREE.Raycaster();
          // (how far into the picture the headboard reaches, from its nearest edge: 0 at an edge, 1 in the middle. Measured
          //  from whichever edge it is at, since lying the picture turns upright as the look leaves the ceiling, 11-08)
          const lowestBoard = () => { let low = 9;
            for (let y = -1; y <= 1.001; y += 0.1) for (let x = -1; x <= 1.001; x += 0.2) {
              rc.setFromCamera(new THREE.Vector2(x, y), __cam); const h = rc.intersectObject(prop, true)[0];
              if (h && onBoard(h.point)) low = Math.min(low, Math.max(Math.abs(x), Math.abs(y))); }
            return low; };
          // Straight up is still reachable; tipping back over the head stops just past it, also turned to the side.
          for (const [a, s] of [[0, 0], [45, 0], [90, 0], [130, 0], [90, 70], [130, -70]]) {
            const r = a * Math.PI / 180, side = toHead.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), s * Math.PI / 180);
            input.lookAt(__cam.position.clone().addScaledVector(new THREE.Vector3(0, Math.cos(r), 0).addScaledVector(side, Math.sin(r)), 50)); frame(2);
            const f = __cam.getWorldDirection(new THREE.Vector3()), back = Math.asin(f.dot(toHead)) * 180 / Math.PI;
            if (a === 0) check(f.y > 0.98, 'lying in bed: the look still reaches the ceiling (' + f.y.toFixed(3) + ')');
            check(back < 10.5, `lying in bed, asked ${a}° back (${s}° aside): the look tips ${back.toFixed(1)}° toward the head end`);
            const low = lowestBoard();
            // (asked far back the head stops and turns to the side wall; upright there, the headboard is the panel at the
            //  side edge, reaching 0.4 in -- looked at 11-08: the room ahead, the lamp, the board at the edge)
            check(low >= 0.4 - 1e-9, `lying in bed, asked ${a}° back (${s}° aside): the headboard shows at most at an edge (from ${low.toFixed(1)})`);
          }
          // User: looking up in bed, the mouse swung the view round as if over a ball. Sideways now turns the head toward a
          // side of the bed, and down toward the feet, from straight up.
          const canvas = document.querySelector('canvas');
          Object.defineProperty(document, 'pointerLockElement', {configurable: true, value: canvas});
          const mouse = (x, y) => { document.dispatchEvent(new MouseEvent('mousemove', {movementX: x, movementY: y, bubbles: true})); frame(2); };
          const dir = () => __cam.getWorldDirection(new THREE.Vector3());
          for (const x of [-300, 300]) {
            input.lookAt(__cam.position.clone().add(new THREE.Vector3(0, 50, 0))); frame(2);
            // (in small steps, as a hand drags: the picture rights itself on the way, 11-08, so one 300-pixel jump each way
            //  does not retrace its path)
            for (let i = 0; i < 30; i++) mouse(x / 30, 0); const f = dir();
            check(f.y < 0.9 && Math.abs(f.dot(toHead)) < 0.15, `lying in bed, mouse ${x} sideways from straight up turns toward a side (up ${f.y.toFixed(2)}, toward head ${f.dot(toHead).toFixed(2)})`);
            for (let i = 0; i < 30; i++) mouse(-x / 30, 0);
            check(dir().y > 0.98, 'lying in bed, the mouse brings the look back to straight up (' + dir().y.toFixed(3) + ')');
          }
          mouse(0, 300); const down = dir();
          check(down.dot(toHead) < -0.4, 'lying in bed, mouse down from straight up looks toward the feet (' + down.dot(toHead).toFixed(2) + ')');
          // (11-08, user: turning the view in bed "有点抽象". Measured before: turned to a wall the room stood on its side,
          //  and a diagonal drag went up to 66° off the mouse's way.) Toward a wall the room stands upright; looking up the
          //  head end stays the top of the picture; small drags go the mouse's way on the screen.
          const screenUp = () => new THREE.Vector3(0, 1, 0).applyQuaternion(__cam.quaternion);
          input.lookAt(__cam.position.clone().add(new THREE.Vector3(0, 50, 0))); frame(2);
          check(screenUp().dot(toHead) > 0.95, 'lying in bed, looking up the head end is the top of the picture (' + screenUp().dot(toHead).toFixed(2) + ')');
          for (let i = 0; i < 40; i++) mouse(10, 0);
          for (let i = 0; i < 30; i++) mouse(0, 10);
          const upright = new THREE.Vector3(0, 1, 0).addScaledVector(dir(), -dir().y).normalize(), tilt = screenUp().angleTo(upright) * 180 / Math.PI;
          check(dir().y < 0.5 && tilt < 3, `lying in bed, turned to a wall the room stands upright (look up ${dir().y.toFixed(2)}, picture tilted ${tilt.toFixed(1)}°)`);
          input.lookAt(__cam.position.clone().add(new THREE.Vector3(0, 50, 0))); frame(2);
          for (let i = 0; i < 40; i++) {
            const a = dir(), right = new THREE.Vector3(1, 0, 0).applyQuaternion(__cam.quaternion), up = screenUp();
            mouse(8, 8);
            const moved = dir().sub(a), asked = right.multiplyScalar(8).add(up.multiplyScalar(-8)).normalize();
            if (moved.length() > 1e-4) check(moved.normalize().dot(asked) > 0.5, `lying in bed, a diagonal drag goes the mouse's way (step ${i}: ${moved.normalize().dot(asked).toFixed(2)})`);
          }
          // (then, user: "像是胸前有一个透明的球形碰撞箱": by the chest a drag down went off round it as if over a ball.
          //  Measured: looking at the feet, turned a little aside, then dragged down, the look went the mouse's way only
          //  86% on average, up to 84% of a step sideways.) It goes the mouse's way.
          input.lookAt(__cam.position.clone().add(new THREE.Vector3(0, 50, 0))); frame(2);
          for (let i = 0; i < 40; i++) mouse(0, 10);
          for (let i = 0; i < 30; i++) mouse(10, 0);
          let along = 0, steps = 0;
          for (let i = 0; i < 30; i++) {
            const a = dir(), up = screenUp();
            mouse(0, 10);
            const moved = dir().sub(a);
            if (moved.length() > 1e-4) { along += moved.normalize().dot(up.negate()); steps++; }
          }
          check(steps > 20 && along / steps > 0.92, `lying in bed, by the chest a drag down goes down, not round (${steps} steps, ${(along / Math.max(1, steps)).toFixed(2)} the mouse's way)`);
          check(!errors.length, 'no uncaught page errors: ' + errors.join('; '));
          document.body.textContent = 'YARD_BED_LOOK_OK';
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        self.run_page(edge, script, 'YARD_BED_LOOK_OK', layout={'items': []}, timeout=200)

    def check_body_view(self, furniture):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行第一人称检查')
        script = r'''
        import * as THREE from 'three';
        const furniture = USE_FURNITURE;
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page failed to load: ' + errors.join('; '));
          window.__pause = true;
          const input = __yardInput, body = __avatar, people = __people, P = __world.props, m = __YARD.metersPerUnit, nav = __yardNav;
          await P?.ready;
          const hud = document.querySelector('#yard-input'), status = () => hud.querySelector('[data-status]').textContent;
          let count = 0;
          const check = (ok, name) => { count++; if (!ok) throw Error(name + ': ' + status()); };
          const frame = n => __bench(n, undefined, undefined, false);
          const until = (ok, n = 600) => { for (let i = 0; i < n && !ok(); i++) frame(1); return ok(); };
          const key = code => dispatchEvent(new KeyboardEvent('keydown', {code, bubbles:true, cancelable:true}));
          const up = code => dispatchEvent(new KeyboardEvent('keyup', {code, bubbles:true}));
          // Head and hair undrawn: no triangle inside the draw range belongs to the Head bone or one under it, and
          // nothing is scaled (a head shrunk into the chest had its hair pushed back out as a ball).
          const headBones = new Set(); body.byName.Head.traverse(o => headBones.add(o));
          const bones = body.mesh.skeleton.bones, owner = body.mesh.userData.owner, geo = body.mesh.geometry;
          const headDrawn = () => { const ix = geo.index, end = Math.min(ix.count, geo.drawRange.start + geo.drawRange.count); let n = 0;
            for (let t = geo.drawRange.start; t < end; t++) if (headBones.has(bones[owner[ix.getX(t)]])) n++; return n; };
          const allHead = (() => { const ix = geo.index; let n = 0; for (let t = 0; t < ix.count; t++) if (headBones.has(bones[owner[ix.getX(t)]])) n++; return n; })();
          // The renderer calls onBeforeRender / onAfterRender around each draw with the lens it draws for. Only the own
          // lens leaves the head out; another lens (a member looking out of their own eyes) and rays still have it.
          const otherLens = new THREE.PerspectiveCamera();
          // The last guard: while the own lens draws, a plane on the own body's materials cuts what is within ~12 cm ahead
          // of the eye; for another lens, and once drawn, it cuts nothing.
          let nearOk = true;
          const drawnFor = cam => { body.mesh.onBeforeRender(null, null, cam, geo, body.mesh.material, null); const n = headDrawn();
            const plane = input.nearClip, dir = cam.getWorldDirection(new THREE.Vector3());
            const at = d => plane.distanceToPoint(cam.position.clone().addScaledVector(dir, d / m));
            if (cam === __cam) nearOk = nearOk && body.mesh.material.clippingPlanes?.[0] === plane && at(0.05) < 0 && at(0.11) < 0 && at(0.14) > 0;
            else nearOk = nearOk && at(0.01) > 0 && at(-1) > 0;
            body.mesh.onAfterRender(null, null, cam, geo, body.mesh.material, null);
            nearOk = nearOk && plane.distanceToPoint(cam.position) > 0; return n; };
          const folded = () => drawnFor(__cam) === 0 && drawnFor(otherLens) === allHead && headDrawn() === allHead &&
            body.byName.Head.getWorldScale(new THREE.Vector3()).x > 0.5 && nearOk;
          const eyeAt = () => input.eyeLocal.applyMatrix4(body.byName.Head.matrixWorld);
          // Neck: the view stays within about 80 degrees of the body facing and short of straight up or down.
          const facingNow = () => body.rig.facing.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), body.wrap.rotation.y).setY(0).normalize();
          const behind = () => __cam.position.clone().addScaledVector(facingNow(), -100);
          // Turning is the head's own bone turning, the lens riding on its eyes: the lens looks the way the head does, and
          // the neck (the head's parent joint) stays behind the eye however it turns.
          const headLens = () => { const q = body.byName.Head.getWorldQuaternion(new THREE.Quaternion());
            const rest = body.rig.rest.Head.mq.clone().invert().multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), body.rig.facing.z < 0 ? 0 : Math.PI));
            // (lying, the picture is turned upright about the look -- yard_input levelLying, 11-08 -- so there the lens
            //  looks where the head does, and only the roll may differ)
            if (body.rig.layers.act?.name === '躺下') return new THREE.Vector3(0, 0, -1).applyQuaternion(q.multiply(rest)).angleTo(__cam.getWorldDirection(new THREE.Vector3())) < 1e-3;
            return q.multiply(rest).angleTo(__cam.quaternion) < 1e-3; };
          const neckAhead = () => body.byName.Head.parent.getWorldPosition(new THREE.Vector3()).sub(__cam.position).dot(__cam.getWorldDirection(new THREE.Vector3())) * m;
          const neckChecks = (where, bodyTurns) => {
            const yaw0 = body.wrap.rotation.y, back = behind();
            input.lookAt(back); frame(2);
            // (standing, the body comes round and the look gets there; seated or lying the head stops at the neck's limit)
            const there = __cam.getWorldDirection(new THREE.Vector3()).angleTo(back.clone().sub(__cam.position)) < 0.1;
            check(Math.abs(input.neck.side) <= 80.01 && (bodyTurns ? there : Math.abs(input.neck.side) > 60), where + ': looking back turns the head within the neck (' + input.neck.side.toFixed(1) + ')');
            check(headLens() && __cam.position.distanceTo(eyeAt()) * m < 0.005, where + ': the lens rides on the turned head, at its eye');
            check(neckAhead() < 0, where + ': looking back, the neck stays behind the eye (' + neckAhead().toFixed(3) + ' m)');
            const turned = Math.abs(turnBy(yaw0, body.wrap.rotation.y)) > 1;
            check(bodyTurns ? turned : Math.abs(turnBy(yaw0, body.wrap.rotation.y)) < 0.01, where + (bodyTurns ? ': the body turns with the head' : ': the body stays put'));
            check(folded(), where + ': head still undrawn after turning');
            // (the nearest of the own body straight ahead, the head left out: the eye never comes down into it)
            const clearance = () => { const rc = new THREE.Raycaster(); rc.setFromCamera(new THREE.Vector2(0, 0), __cam);
              const own = rc.intersectObject(body.mesh, true).find(h => !headBones.has(bones[owner[h.face.a]])); return own ? own.distance * m : Infinity; };
            const sideways = facingNow().applyAxisAngle(new THREE.Vector3(0, 1, 0), 75 * Math.PI / 180);
            input.lookAt(__cam.position.clone().add(sideways)); frame(2);
            // (down from where the head looks now, so it stays turned toward the shoulder)
            const lensUp = new THREE.Vector3(0, 1, 0).applyQuaternion(__cam.quaternion);
            input.lookAt(__cam.position.clone().add(__cam.getWorldDirection(new THREE.Vector3()).multiplyScalar(0.3)).addScaledVector(lensUp, -1)); frame(2);
            check(Math.abs(input.neck.side) > 60 && clearance() > 0.12, where + ': looking down over the shoulder, the eye stops short of it (' + input.neck.side.toFixed(1) + ', ' + clearance().toFixed(3) + ' m)');
            const head = body.byName.Head.getWorldQuaternion(new THREE.Quaternion());
            input.lookAt(__cam.position.clone().add(facingNow())); frame(2);
            for (const y of [60, -60]) { input.lookAt(__cam.position.clone().add(facingNow().add(new THREE.Vector3(0, y, 0)))); frame(2); }
            const down = input.neck.up;
            // (straight down is out of reach lying back; the head stops at its lowest, not swung round to one side)
            check(Math.abs(input.neck.side) < 20, where + ': looking straight down keeps the head facing ahead (' + input.neck.side.toFixed(1) + ')');
            // (and the chin stops on the chest: the eye never comes down into the own body -- at 69° it was 3 cm above the
            // chest, and the near cut showed the inside of the chest's blocks)
            check(clearance() > 0.12, where + ': looking down, the eye stops short of the own chest (' + clearance().toFixed(3) + ' m)');
            for (const y of [60, -60]) { input.lookAt(__cam.position.clone().add(facingNow().add(new THREE.Vector3(0, -y, 0)))); frame(2); }
            const up = input.neck.up;
            check(up <= 68.8 && up > 30 && down >= -68.8 && down < -15, where + ': the head goes up and down, not all the way (' + up.toFixed(1) + ', ' + down.toFixed(1) + ')');
            check(headLens() && neckAhead() < 0, where + ': looking up, the lens rides on the head and the neck stays behind');
            check(body.byName.Head.getWorldQuaternion(new THREE.Quaternion()).angleTo(head) > 0.3, where + ': it is the head bone that turns');
            check(folded(), where + ': head still undrawn after nodding');
          };
          const turnBy = (a, b) => Math.atan2(Math.sin(b - a), Math.cos(b - a));
          hud.querySelector('[data-mode]').click(); frame(2);
          people.forEach((p, j) => { p.manual = {pos: new THREE.Vector3(220 + j * 25, 0, 180), yaw: 0, walking: false}; });
          frame(1);
          if (!furniture) {
            check(allHead > 0, 'the head and hair have triangles to hide');
            // Every member's body works the same way, from its bone tree, not from one body's names: the head and hair
            // can be left out, and the eye sits on the front of the face, ahead of the neck (not mid-head above it).
            const Y = await import('./yard_input.js');
            for (const p of [body, ...people]) {
              const hb = new Set(); p.byName.Head.traverse(o => hb.add(o));
              const pb = p.mesh.skeleton.bones, po = p.mesh.userData.owner, ranges = Y.headlessRanges(p);
              check(ranges.length === 1, (p.id || p.name) + ': head and hair found under the Head bone');
              const pix = p.mesh.geometry.index; let bad = 0, after = 0;
              for (let t = 0; t < pix.count; t++) { const h = hb.has(pb[po[pix.getX(t)]]); if (t < ranges[0].keep && h) bad++; if (t >= ranges[0].keep && h) after++; }
              check(!bad && after > 0, (p.id || p.name) + ': the head and hair sit after the drawn part (' + bad + ' inside)');
              const hi = pb.indexOf(p.byName.Head), bind = Y.eyeLocal(p, null);
              check(!!bind, (p.id || p.name) + ': eyes found on the face');
              const atBind = bind.clone().applyMatrix4(p.mesh.skeleton.boneInverses[hi].clone().invert()), fz = Math.sign(p.rig.facing.z) || -1;
              check(atBind.z * fz > 2 && atBind.y > 41.2 && atBind.y < 45, (p.id || p.name) + ': eye on the front of the face (' + atBind.toArray().map(v => v.toFixed(2)) + ')');
            }
            check(input.active && body.wrap.visible && folded(), 'standing in first person: own body shows, head and hair undrawn');
            check(__cam.position.distanceTo(eyeAt()) * m < 0.005, 'standing: the lens is at the real eye');
            neckChecks('standing', true);
            key('KeyW'); frame(20);
            check(body.wrap.visible && folded() && __cam.position.distanceTo(eyeAt()) * m < 0.005, 'walking: own body shows, lens at the real eye');
            up('KeyW'); frame(1);
          } else {
            // (near: E slides only the last step, so start within 1 m of where one stands to sit -- 11-16, user)
            const walkUpTo = (point, lo, hi, near) => {
              const from = nav.nodes.filter(c => input.canStand(c.pos.x, c.pos.z) && Math.hypot(c.pos.x - point.x, c.pos.z - point.z) * m > lo &&
                Math.hypot(c.pos.x - point.x, c.pos.z - point.z) * m < hi && (!near || Math.hypot(c.pos.x - near.x, c.pos.z - near.z) * m <= 1)).sort((a, b) => a.pos.distanceToSquared(point) - b.pos.distanceToSquared(point))[0];
              check(!!from, 'a free spot near the target'); body.manual.pos.copy(from.pos); frame(1); input.lookAt(point); frame(1);
            };
            // ---- a house chair: seated, the own body shows with the head undrawn; standing, it stays shown
            const chair = P.items.find(p => p.id === 'dining-chair-1'), s = chair.seats[0], hipAt = s.localToWorld(s.userData.sit.clone());
            walkUpTo(hipAt, 0.6, 2, s.getWorldPosition(new THREE.Vector3())); key('KeyE');            const sAt = s.getWorldPosition(new THREE.Vector3());
            check(input.layer === 'seat', 'E on a chair starts sitting (from ' + (Math.hypot(input.position.x - sAt.x, input.position.z - sAt.z) * m).toFixed(2) + ' m)');
            check(until(() => input.seated && body.rig.layers.act?.name === '坐下', 400), 'reaches the seated pose'); frame(170);
            check(body.wrap.visible && folded(), 'seated: own body shows, head and hair undrawn');
            check(__cam.position.distanceTo(eyeAt()) * m < 0.005, 'seated: the lens is at the real eye');
            const facing = body.rig.facing.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), body.wrap.rotation.y).setY(0).normalize();
            const view = __cam.getWorldDirection(new THREE.Vector3());
            check(view.clone().setY(0).normalize().dot(facing) > 0.95 && view.y < -0.2, 'seated: the view turns to the body facing, a little down');
            const steady = where => {
              frame(240);
              const pos=__cam.position.clone(), rotation=__cam.quaternion.clone();let move=0,turn=0;
              for(let i=0;i<120;i++){
                frame(1);move=Math.max(move,__cam.position.distanceTo(pos)*m);turn=Math.max(turn,__cam.quaternion.angleTo(rotation));
              }
              check(move<0.001 && turn<0.001,where+': idle body sway stays out of the lens '+JSON.stringify({move,turn}));
            };
            steady('seated');neckChecks('seated', false);
            key('Escape');
            check(until(() => input.layer === 'none', 400) && !s.userData.by, 'Esc stands up from the chair');
            frame(1); check(body.wrap.visible && folded(), 'standing again: own body still shows, head undrawn');
            // ---- a lounger: E lies down from its free side, turns onto it, leans back; Esc gets up the same way
            check(__world.lies.length >= 1, 'the map has lying spots');
            const node = __world.lies[0], prop = node.userData.prop, [x0, z0, x1, z1] = node.userData.rect;
            const item = P.items.find(p => p.lie?.point === node);
            const center = prop.localToWorld(new THREE.Vector3((x0 + x1) / 2, node.position.y, (z0 + z1) / 2));
            walkUpTo(center, 0.9, 2.1); key('KeyE');
            check(input.layer === 'seat' && node.userData.by === body, 'E on a lounger starts lying down (took ' + __world.lies.findIndex(n => n.userData.by === body) + ' of ' + __world.lies.length + ', neck ' + JSON.stringify(input.neck) + ')');
            check(until(() => input.seated && body.rig.layers.act?.name === '躺下', 600), 'reaches the lying motion');
            check(!P.begin(item.id), 'occupied lounger cannot be moved');
            frame(300);
            const feet = new THREE.Vector3(-1, 0, 0).transformDirection(prop.matrixWorld).setY(0).normalize();
            const face = body.rig.facing.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), body.wrap.rotation.y).setY(0).normalize();
            check(face.dot(feet) > 0.99, 'lying: turned along the lounger, feet toward its foot end');
            const local = v => prop.worldToLocal(v.clone());
            const hips = local(body.byName.LeftLeg.getWorldPosition(new THREE.Vector3()).add(body.byName.RightLeg.getWorldPosition(new THREE.Vector3())).multiplyScalar(0.5));
            check(hips.x > x0 && hips.x < x1 && hips.z > z0 && hips.z < z1 && hips.y > node.position.y && hips.y < node.position.y + 6, 'lying: hips on the cushion');
            node.userData.prop.updateMatrixWorld(true);
            const head = local(body.byName.Head.getWorldPosition(new THREE.Vector3()));
            const feetAt = local(body.byName.LeftFoot.getWorldPosition(new THREE.Vector3()));
            check(head.x > hips.x + 4 && head.y > hips.y + 8, 'lying: leaning back toward the raised end');
            check(feetAt.x < hips.x - 15 && feetAt.y > node.position.y - 2, 'lying: legs straight out on the lounger');
            check(body.wrap.visible && folded(), 'lying: own body shows, head and hair undrawn');
            check(__cam.position.distanceTo(eyeAt()) * m < 0.005, 'lying: the lens is at the real eye, not moved aside');
            steady('lying');neckChecks('lying', false);
            const at = body.wrap.position.clone(); key('KeyW'); frame(30); up('KeyW');
            check(body.wrap.position.distanceTo(at) < 0.5, 'WASD does not move a lying body');
            key('Escape');
            check(until(() => input.layer === 'none', 600) && !node.userData.by, 'Esc gets up from the lounger');
            check(__world.standAt(body.manual.pos.x, body.manual.pos.z, 0.2 / m).ok, 'gets up somewhere free'); frame(1);
            check(body.wrap.visible && folded(), 'up again: own body still shows, head undrawn');
          }
          hud.querySelector('[data-mode]').click(); frame(1);
          check(drawnFor(__cam) === allHead, 'leaving first person draws the whole head again');
          hud.querySelector('[data-mode]').click(); frame(1);
          const before = body.wrap.position.clone(); let moved = 0;
          for (const code of ['KeyS', 'KeyA', 'KeyD', 'KeyW']) { key(code); frame(60); up(code); moved = body.wrap.position.distanceTo(before) * m; if (moved > 0.3) break; }
          check(moved > 0.3, 'can walk away after getting up');
          check(!errors.length, 'no uncaught page errors: ' + errors.join('; '));
          document.body.textContent = 'YARD_LIE_OK ' + count;
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        self.run_page(edge, script.replace('USE_FURNITURE', json.dumps(furniture)), 'YARD_LIE_OK ', yard=furniture)

    def run_page(self, edge, script, ok, budget=40000, timeout=90, cold=False, layout=None, yard=True, cache=None, bake=True,
                 page_name='dyn.html', phase_two=False):
        """cache: a folder of the test's own (the cache tests); cold: an empty one; neither: the shared test cache
        (yard_server), so the yard is baked once for all tests until a yard file changes -- before this page opens, so
        its timeout is for its own work (BAKE_TIMEOUT). phase_two: the four rooms' switch on in this page's copy, with
        a shared cache of its own."""
        if bake and yard and not cold and cache is None:
            _bake_shared_cache(self, edge, phase_two)
        shared = cache is None and not cold
        cache = _shared_cache(phase_two) if shared else cache
        with tempfile.TemporaryDirectory(prefix='leswi-yard-first-person-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(YARD, root / 'yard')
            if phase_two:
                switch_phase_two_on(root / 'yard')
            if layout is not None:
                from memorynet import yard_layout
                yard_layout.save(root / 'data', json.dumps(layout).encode('utf-8'))
            page = (root / 'yard' / page_name).read_text(encoding='utf-8')
            page = page.replace('</head>', '<script>' + yard_server.WAIT_READY +
                                "const testReady = setInterval(() => { if (window.__ready) { window.__readyAt = performance.now(); clearInterval(testReady);"
                                " new Image().src = '/test-ready'; } }, 20);</script></head>")
            finish = '''
            if (document.body.textContent.startsWith(OK)) {
              try { await window.__world?.flushCache?.(); }
              catch(e) { document.body.textContent = 'FAILED cache: ' + e.stack; }
            }
            '''.replace('OK', json.dumps(ok)) + yard_server.report_script('document.body.textContent', timing=True)
            (root / 'yard/check.html').write_text(page.replace('</body>', '<script type="module">' + script + finish + '</script></body>'), encoding='utf-8')

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(root, root / 'cache' if cold else cache, shared=shared))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            roster = [{'member': name, 'name': name, 'body': file} for name, file in [
                ('a', 'Codex_v4p_kf.bbmodel'), ('b', 'GPT_priest_sf.bbmodel'),
                ('c', 'Claude_v5f.bbmodel'), ('d', 'DeepSeek_v3p_rf.bbmodel')]]
            query = urllib.parse.urlencode({'anim': 'idle', 'pause': '1', 'roster': json.dumps(roster), 'yard': '1' if yard else '0',
                                           **({'t': 'isolated-yard-layout'} if layout is not None else {})})
            launched = time.time()
            try:
                output = yard_server.run_page_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    f'http://127.0.0.1:{server.server_port}/yard/check.html?{query}'], timeout, server.RequestHandlerClass)
                if not yard:
                    self.assertFalse([path for path in server.RequestHandlerClass.requests if path.startswith('/api/yard/') or path.startswith('/yard/yard_worker.js')], '空白舞台不应请求院子计算或缓存')
                self.assertTrue(output.startswith(ok), output)
                return output
            finally:
                _note_timing(self, launched, server.RequestHandlerClass.marks)
                server.RequestHandlerClass.finished.set()
                server.RequestHandlerClass.release()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
