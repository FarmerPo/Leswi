"""Persistent cache invalidation and real-page balcony access, all in temporary data."""
import gzip
import json
import os
import pathlib
import tempfile
import time
import unittest

from memorynet import yard_cache
from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page

YARD = yard_page.YARD


class YardCacheTests(unittest.TestCase):
    def test_content_hash_layout_hash_corruption_and_stale_writer(self):
        with tempfile.TemporaryDirectory(prefix='leswi-yard-cache-check-') as folder:
            root = pathlib.Path(folder)
            source = root / 'source'
            source.mkdir()
            for name in yard_cache.SOURCES:
                file = source / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(name, encoding='utf-8')
            first = yard_cache.identity(source, {'items': []})
            raw = gzip.compress(b'isolated yard cache')
            self.assertTrue(yard_cache.save(root, first, first['source'], first['key'], raw))
            self.assertEqual(yard_cache.read(root, first['source']), raw)
            moved = yard_cache.identity(source, {'items': [{'id': 'chair', 'position': [1, 0, 0], 'rotation': 90}]})
            self.assertEqual(first['source'], moved['source'])
            self.assertNotEqual(first['key'], moved['key'])
            self.assertFalse(yard_cache.save(root, moved, first['source'], first['key'], raw))
            self.assertEqual(yard_cache.read(root, moved['source']), raw, 'old shapes remain available for a local layout update')
            file = source / 'yard_world.js'
            stamp = file.stat().st_mtime_ns
            file.write_text('changed at same timestamp', encoding='utf-8')
            import os
            os.utime(file, ns=(stamp, stamp))
            changed = yard_cache.identity(source, {'items': []})
            self.assertNotEqual(first['source'], changed['source'])
            self.assertIsNone(yard_cache.read(root, changed['source']))
            self.assertFalse(yard_cache.save(root, changed, first['source'], first['key'], raw))
            cache = root / yard_cache.FILENAME
            cache.write_bytes(cache.read_bytes()[:-1] + b'!')
            self.assertIsNone(yard_cache.read(root, first['source']))
            self.assertFalse(list(root.glob('yard-cache-*.tmp')))

    def test_only_registered_styles_affect_source_not_preview_or_rehearsal(self):
        with tempfile.TemporaryDirectory(prefix='leswi-yard-style-hash-') as folder:
            root = pathlib.Path(folder)
            for name in yard_cache.SOURCES:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding='utf-8')
            registry = root / 'furniture_styles.js'
            registry.write_text("""export const FURNITURE_STYLES = Object.freeze({
  gpt: Object.freeze({ file: 'furniture_gpt.js', ready: true }),
  claude: Object.freeze({ file: "furniture_claude.js", ready: true }),
  codex: Object.freeze({ file: null, ready: false }),
});""", encoding='utf-8')
            admitted = ('furniture_gpt.js', 'furniture_claude.js')
            ignored = ('furniture_preview.js', 'furniture_rehearsal.js', 'furniture_preview.html',
                       'furniture_rehearsal.test.js', 'furniture_styles.test.js',
                       'furniture_contract.test.js', 'furniture_integration.test.js',
                       'furniture_codex.js', 'furniture_deepseek.js')
            for name in admitted + ignored:
                (root / name).write_text(name, encoding='utf-8')
            fingerprint = lambda: yard_cache.identity(root, {'items': []})['source']
            first = fingerprint()
            names = yard_cache.sources(root)
            self.assertTrue(set(admitted).issubset(names))
            self.assertTrue(set(ignored).isdisjoint(names))
            self.assertEqual(len(names), len(set(names)))
            for name in ignored:
                (root / name).write_text('test/unregistered edit', encoding='utf-8')
                self.assertEqual(fingerprint(), first, name)
            for name in admitted + ('furniture_spec.js', 'furniture_geometry.js', 'furniture_placement.js'):
                path = root / name
                before = path.read_text(encoding='utf-8')
                path.write_text(before + '\nchanged', encoding='utf-8')
                self.assertNotEqual(fingerprint(), first, name)
                path.write_text(before, encoding='utf-8')
                self.assertEqual(fingerprint(), first, name)
            # Registering a delivered style invalidates once, and its edits count thereafter.
            registry.write_text(registry.read_text(encoding='utf-8').replace(
                'file: null, ready: false', "file: 'furniture_codex.js', ready: true"), encoding='utf-8')
            second = fingerprint()
            self.assertNotEqual(second, first)
            self.assertIn('furniture_codex.js', yard_cache.sources(root))
            (root / 'furniture_codex.js').write_text('delivered edit', encoding='utf-8')
            self.assertNotEqual(fingerprint(), second)
            # A missing registered source is an error, not an unnoticed stale cache hit.
            (root / 'furniture_codex.js').unlink()
            with self.assertRaises(FileNotFoundError):
                fingerprint()

    def test_delivered_codex_and_deepseek_registry_files_affect_real_fingerprint(self):
        import shutil
        with tempfile.TemporaryDirectory(prefix='leswi-yard-four-styles-') as folder:
            root = pathlib.Path(folder)
            names = yard_cache.sources(YARD)
            for owner in ('claude', 'gpt', 'codex', 'deepseek'):
                self.assertIn(f'furniture_{owner}.js', names)
            for name in names:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(YARD / name, target)
            fingerprint = lambda: yard_cache.identity(root, {'items': []})['source']
            for name in ('furniture_codex.js', 'furniture_deepseek.js'):
                before = fingerprint()
                with (root / name).open('a', encoding='utf-8') as stream:
                    stream.write('\n// isolated fingerprint regression\n')
                self.assertNotEqual(fingerprint(), before, name)
            before = fingerprint()
            for name in ('furniture_preview.js', 'furniture_rehearsal.js'):
                (root / name).write_text('preview edit', encoding='utf-8')
                self.assertEqual(fingerprint(), before, name)

    def test_shared_test_cache_bakes_once_and_others_wait_for_it(self):
        # (11-08: every test file baked the whole yard itself, several at once on one GPU.)
        import threading
        from tests import yard_server
        with tempfile.TemporaryDirectory(prefix='leswi-yard-shared-') as folder:
            cache, source = pathlib.Path(folder), 'a' * 64
            current = {'source': source, 'key': 'b' * 64}
            first = set()
            self.assertIsNone(yard_server._cached(cache, source, True, first))         # first page: bakes
            self.assertEqual(first, {source})
            got = {}
            waiting = threading.Thread(target=lambda: got.update(raw=yard_server._cached(cache, source, True, set())))
            waiting.start()
            time.sleep(1)
            self.assertTrue(waiting.is_alive(), 'the second page waits instead of baking beside the first')
            raw = gzip.compress(b'baked once')
            self.assertTrue(yard_server._save(cache, current, source, current['key'], raw))
            waiting.join(10)
            self.assertEqual(got.get('raw'), raw)
            yard_server._release(cache, source)
            self.assertFalse(list(cache.glob('baking-*')))
            # A claim whose page died is taken over once it is old, instead of making everyone wait for ever.
            other = 'c' * 64
            self.assertIsNone(yard_server._cached(cache, other, True, set()))
            claim = cache / ('baking-' + other[:24])
            old = time.time() - yard_server.CLAIM_WAIT - 5
            os.utime(claim, (old, old))
            mine = set()
            self.assertIsNone(yard_server._cached(cache, other, True, mine))
            self.assertEqual(mine, {other})
            # A page with its own folder never claims or waits.
            self.assertIsNone(yard_server._cached(cache / 'own', 'd' * 64, False, set()))

    def test_shared_test_cache_reads_while_another_process_replaces_it(self):
        # (11-13: on Windows a read in one test process while another replaced the file raised PermissionError -- 21 of
        #  301 reads in 10 s; the page then got no answer and baked the whole yard itself.)
        import subprocess
        import sys
        from tests import yard_server
        with tempfile.TemporaryDirectory(prefix='leswi-yard-shared-race-') as folder:
            cache, source = pathlib.Path(folder), 'a' * 64
            current = {'source': source, 'key': 'b' * 64}
            raw = gzip.compress(os.urandom(4 * 1024 * 1024))
            self.assertTrue(yard_server._save(cache, current, source, current['key'], raw))
            writer = subprocess.Popen([sys.executable, '-B', '-c', (
                'import pathlib, sys, time\n'
                'from tests import yard_server\n'
                'cache, raw, end = pathlib.Path(sys.argv[1]), sys.stdin.buffer.read(), time.time() + 4\n'
                'current = {"source": "a" * 64, "key": "b" * 64}\n'
                'while time.time() < end: yard_server._save(cache, current, current["source"], current["key"], raw)\n'),
                folder], stdin=subprocess.PIPE, cwd=pathlib.Path(__file__).resolve().parents[1])
            writer.stdin.write(raw)
            writer.stdin.close()
            reads = 0
            try:
                while writer.poll() is None:
                    self.assertEqual(yard_server._read(cache, source), raw)
                    reads += 1
            finally:
                writer.wait(30)
            self.assertEqual(writer.returncode, 0)
            self.assertGreater(reads, 20)

    def test_cache_http_uses_the_existing_capability(self):
        from unittest.mock import patch
        import http.client
        from memorynet import web
        with tempfile.TemporaryDirectory(prefix='leswi-yard-cache-http-') as folder, patch.object(web, 'data_dir', return_value=pathlib.Path(folder)):
            app = object.__new__(web.WebApp)
            app.token = 'isolated-yard-cache'
            app.yard_root = YARD.parent
            app.serve()
            def call(method, path, body=None, allowed=True):
                conn = http.client.HTTPConnection('127.0.0.1', app.server.server_port, timeout=10)
                try:
                    conn.request(method, path, body, {'X-Leswi-Token': app.token} if allowed else {})
                    r = conn.getresponse()
                    return r.status, r.read()
                finally:
                    conn.close()
            try:
                self.assertEqual(call('GET', '/api/yard/cache-key', allowed=False)[0], 403)
                code, body = call('GET', '/api/yard/cache-key')
                self.assertEqual(code, 200)
                key = json.loads(body)
                url = '/api/yard/cache?source=' + key['source'] + '&key=' + key['key']
                self.assertEqual(call('GET', url)[0], 404)
                raw = gzip.compress(b'test cache')
                self.assertEqual(call('POST', url, raw, allowed=False)[0], 403)
                self.assertEqual(call('POST', url, raw)[0], 200)
                self.assertEqual(call('GET', url), (200, raw))
                self.assertEqual(call('POST', url, b'broken')[0], 400)
                layout = b'{"items":[{"id":"chair","position":[1,0,0],"rotation":0}]}'
                self.assertEqual(call('POST', '/api/yard/layout', layout)[0], 200)
                self.assertEqual(call('POST', url, raw)[0], 409)
            finally:
                app.server.shutdown()
                app.server.server_close()

    def test_reopen_uses_disk_and_all_four_balconies_have_routes(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子缓存检查')
        script = r'''
        import * as THREE from 'three';
        try {
          const errors=[]; addEventListener('unhandledrejection',e=>errors.push(String(e.reason)));
          for(let i=0;i<800&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if(!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__YARD, H=W.house, P=__world.props, nav=__yardNav, m=W.metersPerUnit;
          const check=(ok,name)=>{if(!ok) throw Error(name);};
          const from=nav.nearest(new THREE.Vector3(0,0,80),false).pos;
          for(const x of H.backDoors) {
            const to=new THREE.Vector3(x,H.floor,H.z0-H.balcony.depth/2), route=nav.route(from,to);
            check(route.length>0,'route to balcony '+x);
            check(route.some(p=>p.z<W.fence.back),'route includes outside-fence balcony');
            check(route.every((p,i)=>nav.clear(i?route[i-1]:from,p)),'all route segments walkable');
            check(P.begin('floor-lantern'),'pick up lantern');
            check(!P.preview(x,H.z0+0.4/m,0),'balcony door rejects furniture'); P.cancel();
          }
          check(P.begin('floor-lantern'),'pick up for new gate');
          check(!P.preview((W.fence.gate[0]+W.fence.gate[1])/2,W.fence.back+0.4/m,0),'new gate rejects furniture'); P.cancel();
          check(P.begin('floor-lantern'),'pick up for old gate');
          check(P.preview(-1.8/m,W.fence.back+0.95/m,0),'old rear gate zone is released'); P.cancel();
          await __world.prepareTimes(); await __world.flushCache();
          document.body.textContent='YARD_CACHE_OK '+JSON.stringify({hit:__world.info.cacheHit,nodes:nav.nodes.length});
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        # (its own cache folder: this test counts hits and baked tiles, which the shared test cache would blur)
        own = tempfile.TemporaryDirectory(prefix='leswi-yard-cache-own-', ignore_cleanup_errors=True)
        self.addCleanup(own.cleanup)
        cache = pathlib.Path(own.name)
        results = []
        for _ in range(2):
            before = time.perf_counter()
            dom = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_CACHE_OK ', budget=100000, timeout=180, cache=cache)
            row = json.loads(dom.removeprefix('YARD_CACHE_OK '))
            row['wall'] = round(time.perf_counter() - before, 3)
            results.append(row)
        self.assertTrue(results[1]['hit'], results)
        print('YARD_CACHE_REOPEN ' + json.dumps(results), flush=True)
        moved = {'items': [{'id': 'dining-chair-1', 'position': [0, 0, 120], 'rotation': 90}]}
        extra = r'''
          check(__world.info.cacheHit, 'layout change reuses the cached shape');
          check(!__world.standAt(0,120).ok && !nav.surface(0,120), 'saved move updates both collision and graph');
          check(__world.lighting.layout===JSON.stringify(P.snapshot()), 'saved move updates baked light layout');
          check(__world.info.compute.tiles<__world.group.children.filter(o=>o.isMesh).length, 'saved move only rebakes nearby tiles');
          check(TILE_CHECK, 'first changed layout is local; reopening it computes no tiles');
        '''
        changed = script.replace('await __world.prepareTimes(); await __world.flushCache();', extra + 'await __world.prepareTimes(); await __world.flushCache();')
        for i in range(2):
            check = '__world.info.compute.tiles>0' if i == 0 else '__world.info.compute.tiles===0'
            yard_page.YardFirstPersonTests.run_page(self, edge, changed.replace('TILE_CHECK', check), 'YARD_CACHE_OK ', budget=100000, timeout=180, layout=moved, cache=cache)
