"""The yard's camera (yard_photo.js) in a tiny browser scene, its requests answered by yard_layout's own photo functions
(the ones web_yard.py calls) on a throwaway folder: the count, the shutter's frame really holding the drawn picture,
the photo and its recording saved for its frame, hung on the frame's face, and hung again by a page opened afresh."""
import base64
import functools
import http.server
import json
import pathlib
import shutil
import tempfile
import threading
import unittest
import urllib.parse

from memorynet import yard_layout
from memorynet.web import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import run_edge

YARD = pathlib.Path(__file__).resolve().parents[1] / 'memorynet' / 'webui' / 'yard'

SCRIPT = r'''
import * as THREE from 'three';
import { makeYardPhoto } from './yard_photo.js';
const out = [], check = (ok, what) => { if (!ok) throw Error(what); out.push(what); };
// (headless Edge on virtual time records nothing; a recorder that gives a WebM's first bytes stands in. The real one was
//  looked at in a real window, 2026-11-14: about 1.2 MB for the count)
window.MediaRecorder = class {
  static isTypeSupported(t) { return t === 'video/webm'; }
  constructor(stream) { this.stream = stream; this.state = 'inactive'; }
  start() { this.state = 'recording'; }
  stop() { this.state = 'inactive'; this.ondataavailable({ data: new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0x9f, 0x42, 0x86, 0x81, 0x01])]) }); this.onstop(); }
};
try {
  const frames = [{ id: 'common-1', name: '测试画框', x0: -13, x1: 13, y0: -9, y1: 9, z: 0, normal: new THREE.Vector3(0, 0, 1) }];
  const apiUrl = p => new URL(p, location.href);
  function page() {
    const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(40, 1.5, 0.1, 100);
    const renderer = new THREE.WebGLRenderer(); renderer.setSize(300, 200); renderer.setClearColor('#ff0000'); document.body.append(renderer.domElement);
    renderer.setAnimationLoop(() => renderer.render(scene, camera));   // (as the yard does: a canvas not drawn records nothing)
    const told = [];
    return { scene, told, P: makeYardPhoto({ THREE, renderer, scene, camera, frames, apiUrl, tell: e => told.push(e), tickMs: 20 }) };
  }
  const A = page();
  check(document.getElementById('yard-photo-btn')?.textContent === '拍照', 'button');
  const saved = await A.P.take();
  check(saved && /^[0-9a-f]{32}$/.test(saved.id) && saved.frame === 'common-1', 'saved with its frame: ' + (A.P.status.error || ''));
  // (11-14, user: the countdown is the camera's event, not words said in the user's name)
  check(A.told.length === 1 && A.told[0].kind === 'camera' && A.told[0].what === 'countdown' && A.told[0].seconds === 3
    && !('text' in A.told[0]) && Array.isArray(A.told[0].place), 'told once, as the camera: ' + JSON.stringify(A.told));
  const H = A.P.hung.get('common-1');
  check(H && H.mesh.parent === A.scene && Math.abs(H.mesh.position.z - 0.05) < 1e-6 && H.mesh.position.x === 0, 'hung on the face');
  const img = H.mesh.material.map.image, px = img.getContext('2d').getImageData(img.width >> 1, img.height >> 1, 1, 1).data;
  check(px[0] > 200 && px[1] < 60 && px[3] === 255, 'the shutter frame holds the drawn picture');
  check(Math.abs(img.width / img.height - 26 / 18) < 0.01, 'cut to the frame');
  const B = page();
  check(await B.P.restore() === 1 && B.P.hung.get('common-1')?.photo.id === saved.id, 'hung again on a fresh page');
  check(B.P.hung.get('common-1').mesh.material.map.image.width === img.width, 'restored picture');
  document.body.textContent = 'YARD_PHOTO_OK ' + out.length;
} catch (e) { document.body.textContent = 'FAILED: ' + e.stack + ' after ' + out.join(','); }
'''


class YardPhotoPageTests(unittest.TestCase):
    def test_take_save_hang_and_restore(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行拍照页面检查')
        posts, refused = [], []

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, data, kind='application/json'):
                body = json.dumps(data).encode() if kind == 'application/json' else data
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                if url.path == '/api/yard/photos':
                    return self._reply(yard_layout.photos(data))
                if url.path.startswith('/api/yard/photos/'):
                    return self._reply(*yard_layout.photo_media(data, *url.path.removeprefix('/api/yard/photos/').split('/')))
                return super().do_GET()

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                posts.append(json.loads(raw))
                try:
                    self._reply(yard_layout.save_photo(data, raw))
                except ValueError as exc:
                    refused.append(str(exc))
                    self.send_error(400)

        with tempfile.TemporaryDirectory(prefix='leswi-photo-browser-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            data = root / 'data'   # (stands in for the home's data folder)
            (root / 'three').mkdir()
            for name in ['yard_photo.js', 'three/three.module.js', 'three/three.core.js']:
                shutil.copyfile(YARD / name, root / name)
            head = '<meta charset="utf-8"><script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script>'
            (root / 'check.html').write_text(head + '<body><script type="module">' + SCRIPT + '</script>', encoding='utf-8')
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--autoplay-policy=no-user-gesture-required',
                    '--dump-dom', '--virtual-time-budget=15000', f'http://127.0.0.1:{server.server_port}/check.html'], timeout=60)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>YARD_PHOTO_OK ', result.stdout, str(refused) + result.stdout[-3000:])
            # (what reached Leswi: one photo and its recording, for the frame, kept after the page is gone)
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]['frame'], 'common-1')
            kept = yard_layout.photos(data)['photos']
            self.assertEqual([p['frame'] for p in kept], ['common-1'])
            png, _ = yard_layout.photo_media(data, kept[0]['id'], 'png')
            video, _ = yard_layout.photo_media(data, kept[0]['id'], 'video')
            self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
            self.assertEqual(video[:4], b'\x1a\x45\xdf\xa3')


if __name__ == '__main__':
    unittest.main()
