"""Furniture mouse events, using the real module and an isolated browser profile."""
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


class YardMouseTests(unittest.TestCase):
    def test_mouse_only_and_pointer_sequences_save_once_and_invalid_moves_stay_pending(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行家具鼠标检查')
        yard = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'
        script = r'''
        import * as THREE from 'three';
        import { makeYardProps } from './yard_props.js';
        const canvas = document.querySelector('canvas'), scene = new THREE.Scene();
        const object = new THREE.Group();
        object.add(new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2), new THREE.MeshBasicMaterial()));
        scene.add(object);
        const chair = { id: 'chair-1', object, rect: [-1,-1,1,1], seat: { facing: [0,1], top: 1 } };
        const W = { metersPerUnit: 1, house: { doors: [], steps: [], floor: 0 },
          fence: { front: 100, back: -100 }, bridge: { a: [100,100], b: [110,100], w: 1 },
          stepping: { x0: 100, z0: 100, z1: 101, count: 1, depth: 1, gap: 0 },
          deck: { in0: 100, in1: 101, z0: 100 } };
        let stored = { items: [] }, writes = 0, fail = false, interactions = 0;
        window.fetch = async (url, options) => {
          if (options?.method === 'POST') {
            if (fail) return new Response('{}', { status: 500 });
            stored = JSON.parse(options.body); writes++;
          }
          return new Response(JSON.stringify(stored));
        };
        const P = makeYardProps({ scene, items: [chair], W, FURN: [], blocks: [],
          floorAt: (x, z) => ({ y: 0, on: x < 40 ? 'grass' : 'water' }) });
        const check = (ok, name) => { if (!ok) throw Error(name); };
        const emit = (type, button = 0) => canvas.dispatchEvent(new MouseEvent(type,
          { button, bubbles: true, cancelable: true }));
        const settle = async () => { for (let n = 0; P.busy && n < 30; n++) await new Promise(r => setTimeout(r, 0)); };
        try {
          await P.ready;
          scene.onBeforeRender({ domElement: canvas }, scene, new THREE.PerspectiveCamera());
          canvas.addEventListener('click', () => interactions++);
          // Pointer lock guarantees mouse events; no pointerdown is required for this sequence.
          Object.defineProperty(document, 'pointerLockElement', { configurable: true, value: canvas });
          check(P.begin(chair.id) && P.preview(4, 0, 90), 'prepare valid move');
          emit('mousedown', 2); check(P.moving && writes === 0, 'right button cannot place');
          emit('mousedown'); emit('mouseup'); emit('click'); await settle();
          check(!P.moving && writes === 1, 'mouse-only left click did not save');
          check(interactions === 0 && stored.items[0].rotation === 90, 'placement leaked to interaction');
          check(P.begin(chair.id) && P.preview(8, 0, 0), 'prepare pointer move');
          emit('pointerdown'); emit('mousedown'); emit('mouseup'); emit('click'); await settle();
          check(!P.moving && writes === 2, 'pointer plus mouse must save exactly once');
          check(P.begin(chair.id) && !P.preview(50, 0, 0), 'water must be invalid');
          emit('mousedown'); emit('click'); await settle();
          check(P.moving && writes === 2, 'invalid placement saved');
          check(P.cancel() && object.position.x === 8, 'cancel did not restore saved position');
          check(P.begin(chair.id) && P.preview(12, 0, 0), 'prepare failed save');
          fail = true; emit('mousedown'); emit('click'); await settle();
          check(!P.moving && writes === 2 && object.position.x === 8, 'failed save did not restore position');
          check(interactions === 0, 'carrying leaked to interaction');
          document.body.textContent = 'YARD_MOUSE_OK';
        } catch (e) { document.body.textContent = 'FAILED: ' + e.message; }
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-yard-mouse-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(yard, root, dirs_exist_ok=True)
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
                    '--dump-dom', '--virtual-time-budget=3000', f'http://127.0.0.1:{server.server_port}/check.html?t=yard-mouse-isolated-test'], timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr[-1000:])
                self.assertIn('<body>YARD_MOUSE_OK</body>', result.stdout, result.stdout[-1200:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
