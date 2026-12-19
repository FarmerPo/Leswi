"""Roster, lighting, vegetation and first-person menus in an isolated browser."""
import functools
import http.server
import json
import pathlib
import shutil
import tempfile
import threading
import unittest

from memorynet.web import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import run_edge
from tests import test_yard_first_person


class YardPageTests(unittest.TestCase):
    def test_first_person_menu_keyboard_talk_routes(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子页面检查')
        script = r'''
        import * as THREE from 'three';
        try {
          for (let i = 0; i < 1200 && !window.__ready; i++) await new Promise(r => setTimeout(r, 50));
          if (!window.__ready) throw Error('page failed to load');
          window.__pause = true;
          const input = __yardInput, body = __avatar, hud = document.querySelector('#yard-input');
          const menu = hud.querySelector('[data-menu]'), field = hud.querySelector('[data-say]');
          const check = (ok, name) => { if (!ok) throw Error(name + ': ' + hud.querySelector('[data-status]').textContent); };
          const key = code => dispatchEvent(new KeyboardEvent('keydown', {code, bubbles:true, cancelable:true}));
          const frame = n => __bench(n, undefined, undefined, false);
          hud.querySelector('[data-mode]').click(); frame(2);
          __people.forEach((p,i) => { p.manual = {pos:new THREE.Vector3(200+i*25,0,160),yaw:0,walking:false}; });
          const friend = __people[0]; friend.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
          input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          // E's existing menu must still reach talk by all three keyboard routes.
          for (const route of [['KeyE'], ['Digit1'], ['ArrowDown','ArrowUp','Enter']]) {
            key('KeyE'); frame(150);
            check(input.layer === 'menu' && menu.firstElementChild.textContent === '对话', 'E opens the member menu');
            for (const code of route) {
              key(code);
              if (code === 'ArrowDown') check(menu.children[1].classList.contains('pick'), 'down selects the next item');
              if (code === 'ArrowUp') check(menu.children[0].classList.contains('pick'), 'up returns to talk');
            }
            check(input.layer === 'talk' && document.activeElement === field, 'keyboard opens and focuses talk: ' + route);
            const lines = [], listen = e => { lines.push(e.detail); e.preventDefault(); };
            addEventListener('yard:say', listen);
            try { field.value = '你好'; field.form.requestSubmit(); }
            finally { removeEventListener('yard:say', listen); }
            check(lines.length === 1 && lines[0].to.member === friend.member && lines[0].text === '你好', 'talk keeps the selected member address');
            // (11-14) Sent, the box closes and her options with it; Esc still peels one layer at a time.
            check(input.layer === 'none' && hud.querySelector('[data-talk]').hidden, 'sent words close the box and her options');
            key('KeyE'); frame(150); key('Enter');
            check(input.layer === 'talk', 'talk opens again');
            key('Escape');
            check(input.layer === 'menu' && hud.querySelector('[data-talk]').hidden, 'first Esc returns from talk to the menu');
            key('Escape'); frame(2);
            check(input.layer === 'none' && hud.querySelector('[data-talk]').hidden, 'Esc releases talk and member selection');
          }
          document.body.textContent = 'YARD_PAGE_INPUT_OK';
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        test_yard_first_person.YardFirstPersonTests.run_page(self, edge, script, 'YARD_PAGE_INPUT_OK', yard=False)

    def test_roster_identity_and_soft_night_fill(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子页面检查')
        yard = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'
        page = (yard / 'dyn.html').read_text(encoding='utf-8')
        parser = page[page.index('let ROSTER;'):page.index('let ANIM =')]
        script = '''
        import * as THREE from 'three';
        import { Grid, meshGrid, C, WORLD_TIMES, PAL, SWAY_COLORS, POT_COLORS, hangColors, swayMaterial } from './yard_world.js';
        const parse = new Function('search', 'const Q = new URLSearchParams(search);' + PARSER + ';return ROSTER;');
        const check = (ok, name) => { if (!ok) throw Error(name); };
        const query = (rows, extra = '') => 'roster=' + encodeURIComponent(JSON.stringify(rows)) + extra;
        const rows = [{member:'friend', name:'朋友', body:'GPT_priest_sf.bbmodel'},
                      {member:'Other_ID', name:'另一位', body:'custom.vrm'}];
        try {
          check(parse('').length === 0 && parse(query([])).length === 0, 'no hardcoded members');
          const list = parse(query(rows));
          check(list.length === 2 && list[0].id === 'friend' && list[1].id === 'Other_ID', 'exact ids and order');
          check(list[0].body === 'GPT_priest_sf.bbmodel' && list[0].name === '朋友' && list[1].body === 'custom.vrm', 'body never guesses identity');
          check(parse(query(rows, '&files=ignored.bbmodel'))[0].id === 'friend', 'roster overrides test files');
          check(parse(query([], '&files=ignored.bbmodel')).length === 0, 'empty roster stays empty');
          const perf = parse(query(rows, '&perf=friend,Other_ID'));
          check(perf.length === 4 && perf[2].body === rows[0].body && perf[3].body === rows[1].body && !perf[2].member && !perf[3].member, 'two explicit copies have no member address');
          check(parse(query(rows.slice(0, 1), '&perf=friend,Other_ID')).length === 2, 'performance copies only what exists');
          const test = parse('files=example.bbmodel,other.vrm');
          check(test.length === 2 && !test[0].member && test[0].id === 'test-1', 'standalone body test has no member address');
          for (const bad of [null, {}, [rows[0], rows[0]], [{member:'a',body:'../bad.bbmodel'}], [{member:'a',body:'a.txt'}], [{member:'a/b',body:'a.vrm'}]]) {
            let refused = false; try { parse(query(bad)); } catch { refused = true; }
            check(refused, 'invalid roster rejected: ' + JSON.stringify(bad));
          }
          let refused = false; try { parse('roster=%7B'); } catch { refused = true; }
          check(refused, 'broken JSON rejected');
          const grid = new Grid(1); for (let z = 0; z < 64; z++) grid.set(0, 0, z, C.plank);
          const occ = { ray: () => Infinity, covered: (x, y, z) => Math.floor(z / 3) % 2 === 0 };
          const bake = T => { const steps = meshGrid(grid, occ, [], T.dir, {amb:T.amb, sun:T.sun});
            let step; do { step = steps.next(); } while (!step.done); return step.value; };
          const geo = bake(WORLD_TIMES.night), p = geo.attributes.position, c = geo.attributes.color, top = [];
          for (let i = 0; i < p.count; i += 4) if ([0,1,2,3].every(k => p.getY(i+k) === 1))
            top.push({z:p.getZ(i), light:c.getX(i)+c.getY(i)+c.getZ(i)});
          top.sort((a,b) => a.z-b.z);
          const jump = Math.max(...top.slice(1).map((v,i) => Math.max(v.light/top[i].light, top[i].light/v.light)));
          check(top.length === 64 && jump < 1.8, 'night slats do not switch warm fill abruptly: ' + jump);
          check(WORLD_TIMES.night.sun.every(v => v === 0) && WORLD_TIMES.night.power === 0, 'night has no direct moonlight');
          geo.dispose();
          check(PAL.length <= 256, 'vegetation palette fits byte grids');
          check(SWAY_COLORS.bark === C.bark && SWAY_COLORS.pot === C.pot && !PAL[C.leaf].sway && !PAL[C.blos].sway,
            'trunks, pots, paintings and cherry blossom keep static colours');
          for (const name of ['leaf', 'vine', 'tuft', 'fern', 'flW', 'bush2']) {
            const a = PAL[C[name]], b = PAL[SWAY_COLORS[name]];
            check(b.sway && ['r','g','b','jit','cast'].every(k => a[k] === b[k]), 'sway preserves colour and lighting: ' + name);
          }
          const sample = new Grid(0.5, 0.4);
          sample.set(0, 0, 0, SWAY_COLORS.vine);
          sample.set(0, 12, 0, SWAY_COLORS.flW);
          sample.set(4, 12, 0, C.blos);
          sample.set(8, 0, 0, C.bark);
          const steps = meshGrid(sample, null, [], WORLD_TIMES.noon.dir);
          let step; do { step = steps.next(); } while (!step.done);
          const plant = step.value, pp = plant.attributes.position, weight = plant.attributes.sway;
          let roots = 0, tips = 0, still = 0;
          for (let i = 0; i < pp.count; i++) {
            const w = weight.getX(i);
            check(Number.isFinite(w) && w >= 0 && w <= 0.800001, 'wind stays below three centimetres');
            if (pp.getX(i) >= 2) { check(w === 0, 'static blossom and bark never bend'); still++; }
            else if (pp.getY(i) < 0.401) { check(w === 0, 'root stays fixed'); roots++; }
            else if (pp.getY(i) > 6.39) { check(w > 0.79, 'flower tip bends'); tips++; }
          }
          check(roots && tips && still, 'root, tip and static samples checked');
          for (const [base, colors] of POT_COLORS) check(PAL[colors.bush2].sway.base === base && colors.pot === C.pot,
            'potted flowers bend above their own rim');
          const hung = hangColors(6.4, 4, ['wist', 'blos']), size = PAL.length;
          check(hangColors(6.4, 4, ['wist', 'blos']) === hung && PAL.length === size, 'hanging colours are made once');
          check(PAL[hung.wist].sway.rise < 0 && hung.vine === C.vine && !PAL[C.wist].sway && !PAL[C.blos].sway,
            'only the hanging part swings');
          const strand = new Grid(0.5, 0.4);
          for (let j = 4; j <= 11; j++) strand.set(0, j, 0, j % 2 ? hung.wist : hung.blos);
          const hsteps = meshGrid(strand, null, [], WORLD_TIMES.noon.dir);
          let hstep; do { hstep = hsteps.next(); } while (!hstep.done);
          const hp = hstep.value.attributes.position, hw = hstep.value.attributes.sway;
          let joints = 0, ends = 0;
          for (let i = 0; i < hp.count; i++) {
            const w = hw.getX(i);
            check(Number.isFinite(w) && w >= 0 && w <= 0.800001, 'hanging swing stays below three centimetres');
            if (hp.getY(i) > 6.39) { check(w === 0, 'strand stays joined where it hangs'); joints++; }
            else if (hp.getY(i) < 2.41) { check(w > 0.79, 'strand end swings'); ends++; }
          }
          check(joints && ends, 'joint and end samples checked');
          hstep.value.dispose();
          const material = swayMaterial(), shader = { uniforms: {}, vertexShader: '#include <begin_vertex>' };
          material.onBeforeCompile(shader);
          material.userData.windTime.value = 2.5;
          check(shader.uniforms.yardWindTime.value === 2.5 && shader.vertexShader.includes('transformed.x += sway'),
            'shared clock drives shader displacement');
          plant.dispose(); material.dispose();
          document.body.textContent = 'YARD_PAGE_OK';
        } catch (e) { document.body.textContent = 'FAILED: ' + e.message; }
        '''.replace('PARSER', json.dumps(parser, ensure_ascii=False))
        with tempfile.TemporaryDirectory(prefix='leswi-yard-page-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            # Keep transitive module imports together; only this disposable copy is modified.
            shutil.copytree(yard, root, dirs_exist_ok=True)
            world = (yard / 'yard_world.js').read_text(encoding='utf-8')
            (root / 'yard_world.js').write_text(world + '\nexport { Grid, meshGrid, C, PAL, SWAY_COLORS, POT_COLORS, hangColors, swayMaterial };\n', encoding='utf-8')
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
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--virtual-time-budget=3000', f'http://127.0.0.1:{server.server_port}/check.html'], timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr[-1000:])
                self.assertIn('<body>YARD_PAGE_OK</body>', result.stdout, result.stdout[-1200:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
