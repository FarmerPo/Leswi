"""Cached fixed times and live lamp pixels; all pages and layouts are isolated."""
import functools
import http.server
import pathlib
import shutil
import tempfile
import threading
import unittest

from memorynet.web import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import edge_diagnostic, run_edge
from tests import test_yard_first_person

YARD = test_yard_first_person.YARD


class YardLightingTests(unittest.TestCase):
    def test_live_lamp_pixels_and_shared_time_visibility(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行灯光检查')
        script = r'''
        import * as THREE from 'three';
        import { Grid, meshGrid, C, WORLD_TIMES } from './yard_world.js';
        import { makeDynamicLights } from './yard_lighting.js';
        const check = (ok, message) => { if (!ok) throw Error(message); };
        const drain = steps => { let v; do { v = steps.next(); } while (!v.done); return v.value; };
        try {
          const grid = new Grid(1); grid.set(0,0,0,C.plank);
          let rays = 0;
          const occ = { ray: () => { rays++; return Infinity; }, covered: () => false };
          const geo = drain(meshGrid(grid, occ, [], WORLD_TIMES.dusk.dir, {times:true})), cachedRays = rays;
          rays = 0;
          for (const [time, T] of Object.entries(WORLD_TIMES)) {
            const single = drain(meshGrid(grid, occ, [], T.dir, {amb:T.amb, sun:T.sun}));
            check(geo.userData.timeColors[time].array.every((v,i) => v === single.attributes.color.array[i]), 'cached ' + time + ' exactly matches standalone lighting');
            single.dispose();
          }
          check(cachedRays < rays, 'sky visibility is shared across times');
          check(geo.attributes.normal.count === geo.attributes.position.count && geo.attributes.yardAlbedo.count === geo.attributes.position.count,
            'live surface attributes cover all vertices: ' + JSON.stringify(Object.fromEntries(['normal','yardAlbedo','position'].map(k=>[k,geo.attributes[k].count]))));
          geo.dispose();
          const renderer = new THREE.WebGLRenderer(), scene = new THREE.Scene();
          renderer.setSize(16,16); renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
          const target = new THREE.WebGLRenderTarget(1,1); renderer.setRenderTarget(target);
          const geometry = new THREE.PlaneGeometry(20,20), count = geometry.attributes.position.count;
          geometry.setAttribute('color', new THREE.Float32BufferAttribute(new Float32Array(count * 3).fill(0.03),3));
          geometry.setAttribute('yardAlbedo', new THREE.Float32BufferAttribute(new Float32Array(count * 3).fill(1),3));
          const base = new THREE.MeshBasicMaterial({vertexColors:true});
          const mesh = new THREE.Mesh(geometry,base); scene.add(mesh);
          const camera = new THREE.OrthographicCamera(-10,10,10,-10,0.1,100); camera.position.set(0,0,30); camera.lookAt(0,0,0);
          const source = new THREE.Object3D(), glow = new THREE.Object3D(); glow.name = 'yard:glow'; source.add(glow); scene.add(source);
          const surfaces = [mesh], lights = makeDynamicLights(scene,surfaces,base), lamp = lights.add('test',{object:source,p:[0,0,5],r:20,k:0.4});
          const pixel = () => { renderer.render(scene,camera); const out = new Uint8Array(4); renderer.readRenderTargetPixels(target,0,0,1,1,out); check(renderer.info.render.calls === 1,'no extra draw passes'); return out[0]+out[1]+out[2]; };
          lamp.enabled = false; const dark = pixel(); lamp.enabled = true; const lit = pixel();
          check(lit > dark * 3, 'switch on lights the wall');
          source.position.x = 60; check(pixel() === dark, 'moving source removes old pool without rebaking');
          source.position.x = 0; check(pixel() === lit, 'moving source brings pool back');
          const blockers = {b:{x0:-24,y0:-24,z0:-4}, nx:24,ny:24,nz:16,a:new Uint8Array(24*24*16)};
          const wall = (solid, hole = false) => {
            blockers.a.fill(0);
            for(let x=0;x<24;x++) for(let y=0;y<24;y++) {
              if(hole && x>=11 && x<=13 && y>=11 && y<=13) continue;
              blockers.a[(x*24+y)*16+3]=solid;
            }
            lights.setOcclusion(blockers);
          };
          wall(1); check(pixel() === dark, 'a solid wall blocks the live lamp');
          blockers.a.fill(0); check(pixel() === dark, 'in-progress CPU changes do not expose an unfinished blocker map');
          wall(1,true); check(pixel() === lit, 'light passes through a doorway');
          source.position.x = 12; check(pixel() === dark, 'moving a lamp beside a doorway restores the wall shadow');
          source.position.x = 0; check(pixel() === lit, 'moving back through the doorway updates light without rebaking');
          wall(1); lamp.enabled=false; check(pixel()===dark,'off behind a wall stays dark');
          lamp.enabled=true; check(pixel()===dark,'on behind a wall stays blocked');
          wall(2); check(pixel() === lit, 'nonblocking leaves keep the existing light policy');
          wall(0); check(pixel() === lit, 'removing a wall restores the exact live pixels');
          lamp.enabled = false; check(pixel() === dark, 'switch off restores exact baked pixels');
          lamp.enabled = true; source.rotation.y = Math.PI / 2; pixel();
          check(glow.visible, 'enabled source shows its glow');
          check(Math.abs(lamp.world.x - 5) < 0.001, 'lamp offset follows source rotation');
          source.rotation.y = 0; mesh.rotation.x = -Math.PI / 2; camera.position.set(0,30,0); camera.lookAt(0,0,0); lamp.p = [0,5,0];
          lamp.enabled = false; const floorDark = pixel(); lamp.enabled = true;
          check(pixel() > floorDark * 3, 'switch on also lights the floor');
          for (let i=0;i<8;i++) lights.add('extra'+i,{p:[i,5,0],r:20,k:0.1});
          pixel(); check(mesh.material.userData.lampCount.value === 4,'only four nearby lamps per surface');
          lights.remove('test'); for (let i=0;i<8;i++) lights.remove('extra'+i);
          check(pixel() === floorDark && mesh.material === base,'removal returns to original unlit shader');
          mesh.visible = false; source.position.set(0,0,0); source.rotation.set(0,0,0);
          const emitterGeometry = geometry.clone(); emitterGeometry.attributes.yardAlbedo.array.fill(0);
          emitterGeometry.userData.lampSurface = {normal:emitterGeometry.attributes.normal,yardAlbedo:emitterGeometry.attributes.yardAlbedo};
          const emitter = new THREE.Mesh(emitterGeometry,base); source.add(emitter); surfaces.push(emitter);
          camera.position.set(0,0,30); camera.lookAt(0,0,0);
          const switchable = lights.add('switch',{object:source,r:0}); const brightGlass = pixel();
          switchable.enabled = false;
          check(pixel() < brightGlass / 2 && !glow.visible, 'switch off dims lamp glass and hides its glow');
          switchable.enabled = true;
          check(pixel() === brightGlass && glow.visible, 'switch on restores lamp glass and glow');
          emitterGeometry.dispose();
          target.dispose(); geometry.dispose(); base.dispose(); renderer.dispose();
          document.body.textContent = 'YARD_LIGHT_PIXELS_OK';
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-yard-light-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(YARD, root, dirs_exist_ok=True)
            world = (YARD / 'yard_world.js').read_text(encoding='utf-8')
            (root / 'yard_world.js').write_text(world + '\nexport { Grid, meshGrid, C };\n', encoding='utf-8')
            head = '<meta charset="utf-8"><script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script>'
            (root / 'check.html').write_text(head + '<body><script type="module">' + script + '</script>', encoding='utf-8')

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking',
                    '--user-data-dir=' + str(root / 'profile'), '--dump-dom', '--virtual-time-budget=5000',
                    f'http://127.0.0.1:{server.server_port}/check.html'], timeout=30)
                diagnosis = edge_diagnostic(result.stdout, result.stderr)
                self.assertEqual(result.returncode, 0, diagnosis)
                self.assertIn('<body>YARD_LIGHT_PIXELS_OK</body>', result.stdout, diagnosis)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_time_switches_and_layout_races_on_real_page(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行时辰检查')
        script = r'''
        let entered = false, entrance;
        Object.defineProperty(window, '__ready', {configurable:true, get:()=>entered, set:value=>{
          entered=value;
          const W=window.__world;
          entrance = {ready:W.timesReady, times:W.group.children.filter(o=>o.isMesh).map(o=>Object.keys(o.geometry.userData.timeColors).join(','))};
          // Install deterministic frames at the entrance, before the production
          // background task can run ahead of the headless test's readiness timer.
          window.requestAnimationFrame = fn => setTimeout(() => fn(performance.now()),16);
          const nativeNow = performance.now.bind(performance); let workClock = nativeNow();
          performance.now = () => workClock = Math.max(nativeNow(),workClock + 0.1);
        }});
        try {
          for (let i=0;i<800&&!window.__ready;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready');
          const W = window.__world, terrain = W.group.children.filter(o=>o.isMesh);
          if (entrance.ready || entrance.times.some(t=>t!=='dusk')) throw Error('entrance waited for other times');
          const old = terrain.map(o=>o.geometry), cache = W.prepareTimes(); let finished=false;
          cache.then(()=>finished=true);
          const earlySwitch = window.__yardTime.set('noon');
          if(!window.__yardTime.busy || window.__yardTime.current!=='dusk') throw Error('uncached switch must retain the old time');
          for(let i=0;i<3;i++) await new Promise(requestAnimationFrame);
          if(finished || terrain.some((o,i)=>o.geometry!==old[i])) throw Error('background preparation blocked frames or published incomplete geometry');
          await cache;
          if(!W.timesReady || terrain.some(o=>Object.keys(o.geometry.userData.timeColors).length!==3)) throw Error('background time caches incomplete');
          if(!(await earlySwitch).ok || window.__yardTime.current!=='noon') throw Error('early switch did not finish after preparation');
          if(!(await window.__yardTime.set('dusk')).ok) throw Error('cannot restore the initial time');
          const url = new URL(location.href); url.searchParams.set('t','yard-time-isolated-test'); history.replaceState(null,'',url);
          const {runYardTimeChecks} = await import('./yard_time.test.js');
          const result = await runYardTimeChecks();
          if (result.checks.length < 40) throw Error('missing checks');
          document.body.textContent = 'YARD_LIGHT_TIME_OK';
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        test_yard_first_person.YardFirstPersonTests.run_page(self, edge, script, 'YARD_LIGHT_TIME_OK', budget=160000, timeout=180, cold=True)
