"""Reading a saved furniture layout keeps every piece that still fits, using the real module in headless Edge."""
import functools
import http.server
import pathlib
import shutil
import tempfile
import threading
import unittest

from memorynet.web import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import run_edge

YARD = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'


class YardLoadTests(unittest.TestCase):
    def test_misfit_piece_returns_alone_and_others_keep_their_place(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行家具读取检查')
        script = r'''
        import * as THREE from 'three';
        import { makeYardProps } from './yard_props.js';
        const canvas = document.querySelector('canvas'), scene = new THREE.Scene();
        const chair = (id, x) => {
          const object = new THREE.Group(); object.position.x = x;
          object.add(new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2), new THREE.MeshBasicMaterial()));
          scene.add(object);
          return { id, label: '椅子' + id.slice(-1), object, rect: [x - 1, -1, x + 1, 1] };
        };
        const W = { metersPerUnit: 1, house: { doors: [], steps: [], floor: 0 },
          fence: { front: 100, back: -100 }, bridge: { a: [100,100], b: [110,100], w: 1 },
          stepping: { x0: 100, z0: 100, z1: 101, count: 1, depth: 1, gap: 0 },
          deck: { in0: 100, in1: 101, z0: 100 } };
        let stored = { items: [] }, writes = 0;
        window.fetch = async (url, options) => {
          if (options?.method === 'POST') { stored = JSON.parse(options.body); writes++; }
          return new Response(typeof stored === 'string' ? stored : JSON.stringify(stored));
        };
        const a = chair('chair-1', 0), b = chair('chair-2', 10);
        const P = makeYardProps({ scene, items: [a, b], W, FURN: [], blocks: [],
          floorAt: (x, z) => ({ y: 0, on: x < 40 ? 'grass' : 'water' }) });
        const check = (ok, name) => { if (!ok) throw Error(name); };
        const at = () => [a.object.position.x, b.object.position.x].join();
        const status = () => document.querySelector('#yard-props [role=status]').textContent;
        const row = (id, x) => ({ id, position: [x, 0, 0], rotation: 0 });
        try {
          await P.ready;
          scene.onBeforeRender({ domElement: canvas }, scene, new THREE.PerspectiveCamera());
          stored = { items: [row('chair-1', 50), row('chair-2', 20), row('removed-piece', 30)] };
          check(await P.load() && P.loaded, 'one misfit piece must not reject the whole layout');
          check(at() === '0,20', 'misfit should return alone, others keep their place: ' + at());
          check(P.returned.join() === 'chair-1' && status().includes('椅子1') && !status().includes('椅子2'), 'misfit not reported: ' + status());
          stored = { items: [row('chair-1', 10), row('chair-2', 20)] };
          check(await P.load() && at() === '10,20' && !P.returned.length, 'pieces must be judged against the whole saved layout');
          stored = { items: [row('chair-1', 10)] };
          check(await P.load() && at() === '0,10' && P.returned.join() === 'chair-1', 'overlap with an unmoved piece should return the mover');
          check(P.begin('chair-2') && P.preview(20, 0, 0) && await P.commit() && writes === 1, 'after a partial read the layout can be saved');
          check(stored.items.find(r => r.id === 'chair-1').position[0] === 0, 'saving keeps the returned piece at its initial place');
          stored = '{"items":"broken"}';
          check(!(await P.load()) && !P.loaded && at() === '0,10', 'malformed layout must still be rejected');
          check(writes === 1, 'reading must never write');
          document.body.textContent = 'YARD_LOAD_OK';
        } catch (e) { document.body.textContent = 'FAILED: ' + e.message; }
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-yard-load-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(YARD, root, dirs_exist_ok=True)
            page = '<meta charset="utf-8"><script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script>'
            (root / 'check.html').write_text(page + '<body><canvas></canvas><script type="module">' + script + '</script>', encoding='utf-8')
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
                self.assertIn('<body>YARD_LOAD_OK</body>', result.stdout, result.stdout[-1200:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
