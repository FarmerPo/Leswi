"""A creation put aside while its chats are read (「先放着」) shows the reading on its side row (user 2026-12-03):
「正在读聊天 29 / 173 批」 with a bar, then 「读完了，点开继续」; the row keeps up by itself while the reading runs.

The side row runs the production app.js in a headless Edge window, the way test_life_hide_ui does.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import types
import unittest

from memorynet import web_guide
from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS
from tests import test_life_hide_ui


class ProgressSourceTests(unittest.TestCase):
    def test_reports_the_stage_of_the_creation_only(self):
        manager = types.SimpleNamespace(lock=threading.RLock(), assistants={
            ('welcome', 'card', None): {'id': 'other', 'state': 'running', 'draft_read': {'notes': [], 'total': 9, 'state': 'running'}},
            ('creation', 'card', None): {'id': 'mine', 'state': 'running',
                                         'draft_read': {'notes': [1] * 28, 'total': 173, 'state': 'running'}},
        })
        app = types.SimpleNamespace(chat_imports=manager)
        self.assertEqual(web_guide.creation_progress(app, {'pending_card': 'mine'}),
                         {'state': 'running', 'reading': {'done': 28, 'total': 173, 'state': 'running'}, 'ready': False})
        self.assertIsNone(web_guide.creation_progress(app, {'pending_card': 'other'}))
        self.assertIsNone(web_guide.creation_progress(app, {}))
        self.assertIsNone(web_guide.creation_progress(types.SimpleNamespace(), {'pending_card': 'mine'}))

    def test_ready_comes_from_the_stage_not_from_what_the_page_saw(self):
        # GPT review 12-03: a plain reply also ends in 'review'; a page that first looks after the
        # reading must still learn it is done
        stage = {'id': 'mine', 'state': 'review'}
        app = types.SimpleNamespace(chat_imports=types.SimpleNamespace(
            lock=threading.RLock(), assistants={('creation', 'card', None): stage}))
        ready = lambda: web_guide.creation_progress(app, {'pending_card': 'mine'})['ready']
        self.assertFalse(ready(), 'a reply without reading is not done')
        stage['draft_read'] = {'notes': [1] * 173, 'total': 173, 'state': 'paused'}
        self.assertTrue(ready(), 'every batch read and the card kept for checking')
        stage['draft_read'] = {'notes': [1] * 40, 'total': 173, 'state': 'paused'}
        self.assertFalse(ready())
        stage.pop('draft_read')
        stage['draft_card'] = 'card-key'
        self.assertTrue(ready(), 'the reading is dropped once the card is drafted')
        stage['state'] = 'running'
        self.assertFalse(ready())


def prepare(root):
    test_life_hide_ui.prepare(root)
    page = (root / 'index.html').read_text(encoding='utf-8')
    page = page.replace(test_life_hide_ui.SCRIPT, SCRIPT, 1)
    (root / 'index.html').write_text(page, encoding='utf-8')


class SideRowTests(unittest.TestCase):
    def test_side_row_follows_the_reading(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行侧栏进度检查')
        with tempfile.TemporaryDirectory(prefix='leswi-deferred-') as folder:
            root = pathlib.Path(folder)
            prepare(root)
            finished, results = threading.Event(), []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    results.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'ok')
                    finished.set()

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with (root / 'edge.log').open('wb') as log:
                    process = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                                '--disable-background-networking', '--window-size=1100,900',
                                                '--user-data-dir=' + str(root / 'profile'),
                                                f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(60), '侧栏进度检查未回传结果')
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 11, results)
                    finally:
                        if os.name == 'nt':
                            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        else:
                            process.terminate()
                        process.wait(timeout=15)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


SCRIPT = r'''
<script>
const realFetch = window.fetch.bind(window);
window.deferredCheck = async function () {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  const work = {id: 'work', name: '工作群'};
  const at = progress => ({space: work, spaces: [work], life: false, lanes: [], held_calls: [], projects: [],
                           members: [], creation: {deferred: true, kind: 'life', progress}});
  const row = () => document.querySelector('#spaces .deferred-creation');
  const reading = (done, total) => ({state: 'running', reading: {done, total, state: 'running'}});

  S = at(null); renderSide();
  check(row()?.textContent === '未完成，点开继续' && !row().querySelector('progress'), '没在读时侧栏不是原来的「未完成，点开继续」');

  let looked = 0;
  refresh = async () => { looked++; };
  S = at(reading(28, 173)); renderSide();
  check(row().textContent === '正在读聊天 28 / 173 批', '在读时侧栏没显示读到第几批：' + row().textContent);
  const bar = row().querySelector('progress');
  check(bar && bar.max === 173 && bar.value === 28, '在读时侧栏没有进度条，或进度条不对');
  await new Promise(r => setTimeout(r, 2300));
  check(looked >= 1, '在读时侧栏不会自己更新');

  S = at(reading(173, 173)); renderSide();
  check(row().textContent === '读完了，正在起草角色卡…' && !row().querySelector('progress'), '读完起草时侧栏没跟上');
  S = at({state: 'review', reading: null, ready: true}); renderSide();
  check(row().textContent === '读完了，点开继续', '起草好以后侧栏没说读完了');
  looked = 0;
  await new Promise(r => setTimeout(r, 2300));
  check(looked === 0, '读完了侧栏还在一直刷新');
  S = at({state: 'failed', reading: {done: 40, total: 173, state: 'paused'}}); renderSide();
  check(row().textContent === '没处理完，点开看看', '读失败时侧栏没提示');
  S = {...at(null), creation: null}; renderSide();
  // 核对时在跑的是核对，上一回读完留下的进度（paused）不算在读
  S = at({state: 'running', reading: {done: 1, total: 1, state: 'paused'}}); renderSide();
  check(row().textContent === '未完成，点开继续', '核对时侧栏把上回的读取当成在读：' + row().textContent);
  S = at({state: 'review', reading: null, ready: false}); renderSide();
  check(row().textContent === '未完成，点开继续', '没读过聊天，核对完侧栏却说读完了');
  S = {...at(null), creation: null}; renderSide();
  // GPT 12-03: the page first looks after the reading finished, never having seen it run
  S = at({state: 'review', reading: {done: 173, total: 173, state: 'paused'}, ready: true}); renderSide();
  check(row().textContent === '读完了，点开继续', '第一次看到时已读完，侧栏却说未完成：' + row().textContent);
  S = {...at(null), creation: null}; renderSide();
  // GPT 12-03: a reading ran, then a plain reply ran → review without a card is not done
  S = at(reading(5, 173)); renderSide();
  S = at({state: 'running', reading: null}); renderSide();
  S = at({state: 'review', reading: null, ready: false}); renderSide();
  check(row().textContent === '未完成，点开继续', '只回了一句话，侧栏却说读完了：' + row().textContent);
  S = {...at(null), creation: null}; renderSide();
  return {ok: true, checks};
};
window.deferredCheck().catch(e => ({ok: false, error: e.stack}))
  .then(async result => { await realFetch('/result', {method: 'POST', body: JSON.stringify(result)}); });
</script>
'''


if __name__ == '__main__':
    unittest.main()
