"""The notepad page must not lose what she wrote while a save is on its way (GPT review 2026-11-26).

Runs the real webui/notepad.js in a headless Edge window against a fake api whose replies the script releases one
by one, so the orders that lost words before (a reply landing after newer typing) can be replayed exactly.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'


class NotepadPageTests(unittest.TestCase):
    def test_nothing_typed_or_pasted_is_lost_to_a_late_reply(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行记事本页面检查')
        with tempfile.TemporaryDirectory(prefix='leswi-notepad-ui-') as folder:
            root = pathlib.Path(folder)
            (root / 'notepad.js').write_bytes((SOURCE / 'notepad.js').read_bytes())
            (root / 'index.html').write_text(PAGE, encoding='utf-8')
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
                        '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                        f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(60), '记事本页面检查未回传结果')
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 10, results)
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


PAGE = r'''<!doctype html><meta charset="utf-8">
<textarea id="noteInput"></textarea><button id="noteAdd">记下</button><button id="notePick">放截图</button>
<input type="file" id="noteFile"><div id="notePending"></div><div id="noteList"></div>
<script>
const errors = [];
addEventListener('error', e => errors.push(e.message));
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const TOKEN = 't', toasts = [], toast = m => toasts.push(m), confirmBox = async () => true, Viewer = {open() {}};
// Every request waits until the check lets it through; the server side is a plain list kept here, with notepad.py's
// rev. The server handling a request (process) and its reply reaching the page (deliver) are separate steps, so a
// request can be handled first and answered last.
let store = [{id: 'old', text: '原文', images: [], at: '', updated: ''}], rev = 1;
const pending = [], sent = [];
function api(url, body) {
  sent.push(body);
  return new Promise(resolve => {
    const p = {body, reply: null, process() {
      if (p.reply) return;
      if (body.op === 'add') store.unshift({id: 'n' + store.length, text: body.text, images: body.images.map((_, i) => 'p' + i), at: '', updated: ''});
      if (body.op === 'edit') store.find(n => n.id === body.id).text = body.text;
      if (body.op !== 'list') rev++;
      p.reply = {notes: JSON.parse(JSON.stringify(store)), rev};
    }, deliver() { p.process(); resolve(p.reply); }};
    pending.push(p);
  });
}
</script>
<script src="notepad.js"></script>
<script>
const tick = ms => new Promise(r => setTimeout(r, ms));
async function waiting(op, unhandled) {  // the oldest request of this kind still waiting (not yet handled, if asked)
  const fits = p => p.body.op === op && !(unhandled && p.reply);
  for (let i = 0; i < 100 && !pending.some(fits); i++) await tick(10);
  const i = pending.findIndex(fits);
  if (i < 0) throw new Error('没有在等的 ' + op + ' 请求');
  return i;
}
async function process(op) { pending[await waiting(op, true)].process(); }  // the server handles it; no reply yet
async function release(op) { pending.splice(await waiting(op), 1)[0].deliver(); await tick(30); }  // the reply arrives
const box = id => document.querySelector(`[data-note="${id}"] textarea`);
function type(t, value) { t.value = value; t.dispatchEvent(new Event('input')); }
function paste(t) {
  const d = new DataTransfer();
  d.items.add(new File([new Uint8Array([137, 80, 78, 71, 1, 2, 3])], 'shot.png', {type: 'image/png'}));
  t.dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true}));
}
const edits = () => sent.filter(b => b.op === 'edit').map(b => b.text);
(async () => {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  check(!errors.length, '记事本脚本出错：' + errors.join(' / '));
  await release('list');
  check(box('old') && box('old').value === '原文', '一开始没画出旧记事');

  // 1. The same screenshot pasted again while the first one is saving stays for the next note.
  const input = $('noteInput');
  paste(input); await tick(50);
  check($('notePending').querySelectorAll('img').length === 1, '粘贴后待存区不是 1 张');
  $('noteAdd').click(); await tick(10);
  paste(input); await tick(50);
  check($('notePending').querySelectorAll('img').length === 2, '保存中再贴同一张，待存区不是 2 张');
  await release('add');
  check(sent.find(b => b.op === 'add').images.length === 1, '这次只该送 1 张图');
  check($('notePending').querySelectorAll('img').length === 1, '存好后把后来贴的同一张也清掉了');
  check(store[0].images.length === 1, '存下的图数不对');

  // 2. GPT's order: a new note saving -> edit an old one -> the add redraws the list -> keep editing and leave.
  //    The timer set before the redraw must not send the first version over the second.
  type(input, '新的一条'); $('noteAdd').click(); await tick(10);
  type(box('old'), '第一版');
  await release('add');
  check(box('old').value === '第一版', '重画把没存的字丢了');
  type(box('old'), '第二版'); box('old').dispatchEvent(new Event('blur'));
  await release('edit');
  await tick(1000);  // well past the 800 ms autosave of every timer set so far
  check(!pending.some(p => p.body.op === 'edit'), '重画前的自动保存又发了一次：' + JSON.stringify(edits()));
  check(JSON.stringify(edits()) === '["第二版"]', '保存的顺序或内容不对：' + JSON.stringify(edits()));
  check(store.find(n => n.id === 'old').text === '第二版', '旧稿盖掉了新稿');

  // 3. Two saves of one note go one after another: the second waits for the first, and sends the newest words.
  type(box('old'), '第三版'); box('old').dispatchEvent(new Event('blur')); await tick(10);
  type(box('old'), '第四版'); box('old').dispatchEvent(new Event('blur')); await tick(10);
  check(pending.filter(p => p.body.op === 'edit').length === 1, '同一条的两次保存同时发出去了');
  await release('edit'); await release('edit');
  check(JSON.stringify(edits().slice(-2)) === '["第三版","第四版"]', '连续保存顺序不对：' + JSON.stringify(edits()));
  check(store.find(n => n.id === 'old').text === '第四版', '最后存下的不是最新的字');

  // 4. A list read before an edit, answered after it, must not put the older words back on screen.
  Notepad.reload(); await process('list');
  type(box('old'), '第五版'); box('old').dispatchEvent(new Event('blur'));
  await release('edit');
  await release('list');
  check(box('old').value === '第五版', '晚到的列表把屏幕上的字换回了旧的：' + box('old').value);
  await tick(1000);
  check(JSON.stringify(edits().slice(-1)) === '["第五版"]' && !pending.some(p => p.body.op === 'edit'), '晚到的列表之后又多存了一次');

  // 5. A list read before an add, answered after it, must not hide the note the add put up.
  Notepad.reload(); await process('list');
  type(input, '再一条'); $('noteAdd').click();
  await release('add');
  check(document.querySelectorAll('[data-note]').length === store.length, '新加的一条没画出来');
  await release('list');
  check(document.querySelectorAll('[data-note]').length === store.length, '晚到的旧列表把新加的一条藏掉了');

  // 6. GPT's order (2026-11-26 11:17): an edit is sent, then an add; the server handles the add first (its list
  //    still has the old words), the edit answers first, the add's list arrives last. Both must stay on screen.
  type(box('old'), '第六版'); box('old').dispatchEvent(new Event('blur')); await tick(10);
  type(input, '第三条'); $('noteAdd').click(); await tick(10);
  await process('add');
  await release('edit');
  await release('add');
  check(box('old').value === '第六版', '先处理的新增列表晚到，把刚存的字换回了旧的：' + box('old').value);
  check(document.querySelectorAll('[data-note]').length === store.length && store[0].text === '第三条', '新加的一条没画出来');
  check(store.find(n => n.id === 'old').text === '第六版', '存下的不是新字');
  await tick(1000);
  check(!pending.length, '还有请求没处理：' + JSON.stringify(pending.map(p => p.body)));
  check(!toasts.length, '中途弹了错误：' + toasts.join(' / '));
  return {ok: true, checks};
})().catch(e => ({ok: false, error: e.stack})).then(r => fetch('/result', {method: 'POST', body: JSON.stringify(r)}));
</script>
'''


if __name__ == '__main__':
    unittest.main()
