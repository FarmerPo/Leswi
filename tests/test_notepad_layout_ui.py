"""The notepad at the bottom of the right column stays usable however long 历史, the draft or the waiting screenshots get
(GPT review 2026-11-26: a 40-line draft in a 600-high window pushed 记下 out of sight and left no room for old notes).

Loads the real index.html, style.css and notepad.js (the other scripts left out, app.js's helpers and the api faked
with 30 made-up notes) in iframes of 1200x720, 600 and 480, fills 历史 with 60 cards, and checks by elementFromPoint
that 记下 and 放截图 can really be clicked, with short and long drafts and with screenshots waiting.
"""
import functools
import http.server
import json
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'


def frame_page():
    page = (SOURCE / 'index.html').read_text(encoding='utf-8')
    if '<script src="notepad.js"></script>' not in page or 'id="progressScroll"' not in page:
        raise AssertionError('index.html no longer has the notepad under its own scrolling progress part')
    page = re.sub(r'<script src="(?!notepad\.js)[^"]+"></script>', '', page)
    return page.replace('<script src="notepad.js"></script>', STUB + '<script src="notepad.js"></script>', 1)


class NotepadLayoutTests(unittest.TestCase):
    def test_add_button_and_old_notes_stay_in_reach(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行记事本布局检查')
        with tempfile.TemporaryDirectory(prefix='leswi-notepad-layout-') as folder:
            root = pathlib.Path(folder)
            for name in ('style.css', 'notepad.js'):
                (root / name).write_bytes((SOURCE / name).read_bytes())
            (root / 'frame.html').write_text(frame_page(), encoding='utf-8')
            (root / 'index.html').write_text(CHECK, encoding='utf-8')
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
                        '--disable-background-networking', '--window-size=1300,900',
                        '--user-data-dir=' + str(root / 'profile'),
                        f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(60), '记事本布局检查未回传结果')
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 40, results)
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


# app.js's helpers notepad.js uses, and an api holding 30 made-up notes.
STUB = r'''<script>
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const TOKEN = 't', toast = () => {}, confirmBox = async () => true, Viewer = {open() {}};
const fakeNotes = Array.from({length: 30}, (_, i) => ({id: 'n' + i, text: '虚构记事 ' + i + '\n第二行', images: [], at: '11-26 12:00', updated: ''}));
async function api() { return {notes: fakeNotes, rev: 1}; }
</script>'''

CHECK = r'''<!doctype html><meta charset="utf-8"><body style="margin:0">
<script>
const tick = ms => new Promise(r => setTimeout(r, ms));
// A screenshot-sized PNG to paste.
const shot = () => new Promise(r => Object.assign(document.createElement('canvas'), {width: 320, height: 200}).toBlob(r, 'image/png'));
function frame(height) {
  return new Promise(resolve => {
    const f = document.createElement('iframe');
    f.style.cssText = `display:block;border:0;width:1200px;height:${height}px`;
    f.onload = () => resolve(f);
    f.src = 'frame.html';
    document.body.append(f);
  });
}
(async () => {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  for (const height of [720, 600, 480]) {
    const f = await frame(height), w = f.contentWindow, d = f.contentDocument, $ = id => d.getElementById(id);
    for (let i = 0; i < 100 && !d.querySelector('[data-note]'); i++) await tick(10);
    check(d.querySelectorAll('[data-note]').length === 30, height + '：旧记事没画出来');
    $('progressOldTasks').innerHTML = Array.from({length: 60}, (_, i) =>
      `<div class="progress-card">虚构历史 ${i}<br>第二行</div>`).join('');
    $('progressDetails').open = true;
    $('progressHistory').open = true;
    const body = $('progressBody'), scroll = $('progressScroll'), list = $('noteList'), input = $('noteInput');
    const where = id => $(id).getBoundingClientRect();
    // Can she click it: inside the right column and the window, and nothing clipping or covering its middle.
    const reachable = (id, why) => {
      const r = where(id), b = body.getBoundingClientRect();
      check(r.height > 0 && r.top >= b.top - 0.5 && r.bottom <= b.bottom + 0.5 && r.bottom <= height + 0.5,
        `${height}：${why}「${$(id).textContent}」不在可见范围（按钮 ${r.top.toFixed(1)}-${r.bottom.toFixed(1)}，右栏 ${b.top.toFixed(1)}-${b.bottom.toFixed(1)}）`);
      const hit = d.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      check(hit === $(id), `${height}：${why}「${$(id).textContent}」中间点到的是 ${hit && (hit.id || hit.tagName)}`);
    };
    const roomy = why => check(list.clientHeight >= 60 && list.scrollHeight > list.clientHeight,
      `${height}：${why}旧记事只剩 ${list.clientHeight}px，或不能在自己里面滚`);
    const usable = why => { reachable('noteAdd', why); reachable('notePick', why); roomy(why);
      check(input.clientHeight >= 36, `${height}：${why}输入框只剩 ${input.clientHeight}px`); };

    // Sparse, empty and busy states must all leave the notepad at the same bottom edge.
    const bottom = why => check(Math.abs(where('notepad').bottom-body.getBoundingClientRect().bottom)<1,height+'：'+why+'记事本没有贴住右栏底部');
    bottom('历史很长时');
    const history=$('progressOldTasks').innerHTML;
    $('progressDetails').open=false;scroll.querySelectorAll('section').forEach(el=>el.hidden=true);
    bottom('上面没有任务时');
    const noteTop=where('notepad').top;
    $('progressMembers').innerHTML='<article class="progress-card">GPT · 生成</article>';
    bottom('只有一张任务卡时');
    check(Math.abs(where('notepad').top-noteTop)<1,height+'：添加一张任务卡让记事本上移');
    $('progressPanel').classList.add('quiet');bottom('空闲时');
    check(where('notepad').height<=Math.max(body.clientHeight/2,260)+1,height+'：空闲时记事本占满整栏，没有保持底部区域');
    $('progressPanel').classList.remove('quiet');$('progressMembers').replaceChildren();
    scroll.querySelectorAll('section').forEach(el=>el.hidden=false);$('progressDetails').open=true;
    $('progressOldTasks').innerHTML=history;
    // 1. Short draft: the long history scrolls on its own above, the notepad keeps its place.
    usable('短输入时');
    check(scroll.scrollHeight > scroll.clientHeight && scroll.clientHeight > 0, height + '：历史没有在上半块里滚');
    const before = where('noteAdd').top;
    scroll.scrollTop = scroll.scrollHeight; list.scrollTop = list.scrollHeight; await tick(20);
    check(scroll.scrollTop > 0 && list.scrollTop > 0, height + '：上下两块不能各自滚动');
    check(Math.abs(where('noteAdd').top - before) < 0.5, height + '：滚动后「记下」挪了位置');

    // 2. A 40-line draft grows the box to its cap, then scrolls inside it.
    input.value = '这是一行用来检查输入区域的虚构长文字。\n'.repeat(40);
    input.dispatchEvent(new w.Event('input')); await tick(20);
    usable('长输入时');
    check(input.scrollHeight > input.clientHeight, height + '：长输入时输入框没有在里面滚');

    // 3. Six screenshots waiting, on top of the long draft: all of them reachable by scrolling their own row.
    const files = new w.DataTransfer(), png = await shot();
    for (let i = 0; i < 6; i++) files.items.add(new w.File([png],'shot' + i + '.png', {type: 'image/png'}));
    input.dispatchEvent(new w.ClipboardEvent('paste', {clipboardData: files, bubbles: true, cancelable: true}));
    const pending = $('notePending');
    for (let i = 0; i < 100 && pending.querySelectorAll('img').length < 6; i++) await tick(10);
    await tick(30);
    check(pending.querySelectorAll('img').length === 6, height + '：待存截图不是 6 张');
    usable('有待存截图时');
    check(pending.clientHeight >= 60, `${height}：待存截图只剩 ${pending.clientHeight}px`);
    pending.scrollTop = pending.scrollHeight; await tick(20);
    const last = [...pending.querySelectorAll('.note-pic')].pop().getBoundingClientRect(), box = pending.getBoundingClientRect();
    check(last.top >= box.top - 0.5 && last.bottom <= box.bottom + 0.5, height + '：最后一张待存截图滚不到');

    // With no saved notes and a short draft, even a tiny notepad stays pinned down.
    input.value='';input.dispatchEvent(new w.Event('input'));$('notePending').replaceChildren();list.replaceChildren();
    $('progressDetails').open=false;$('progressMembers').replaceChildren();await tick(20);
    bottom('没有旧记事时');
    reachable('noteAdd','没有旧记事时');reachable('notePick','没有旧记事时');
    // 4. Folding the column hides the notepad with everything else.
    $('progressPanel').classList.add('collapsed');
    check(!$('notepad').getClientRects().length, height + '：收起右栏后记事本还在');
    f.remove();
  }
  return {ok: true, checks};
})().catch(e => ({ok: false, error: e.stack})).then(r => fetch('/result', {method: 'POST', body: JSON.stringify(r)}));
</script>
'''


if __name__ == '__main__':
    unittest.main()
