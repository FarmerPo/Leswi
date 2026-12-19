"""Hiding the companion area (user 2026-12-03, privacy): right-click a companion row to hide the whole area, heading
and all; right-click the empty side panel to bring it back. While hidden nothing of it shows: no red dot, no corner
bubble, no system notice; opening a companion chat by another way shows it again.

Runs the production app.js in a headless Edge window with the service calls stubbed, the way test_lane_tabs_ui does.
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
from tests.test_lane_tabs_ui import SOURCE


def prepare(root):
    for name in ('style.css', 'files.js', 'reading.js', 'brands.js', 'space-wizard.js'):
        (root / name).write_bytes((SOURCE / name).read_bytes())
    app, marker, _ = (SOURCE / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
    if not marker:
        raise AssertionError('Window startup marker changed')
    (root / 'app.js').write_text(app, encoding='utf-8')
    page = (SOURCE / 'index.html').read_text(encoding='utf-8')
    page = page.replace('<script src="progress.js"></script>',
                        '<script>window.ProgressUI = {route: () => false, reset(){}, setState(){}, context(){}, renderLaneWorkers(){}, seen(){}, '
                        'timing: () => \'\', focus(){}, note(){}, fetchProgress(){}, sendInterjection: async () => null};</script>')
    if '<script src="reading.js"></script>' not in page:
        raise AssertionError('index.html no longer loads reading.js')
    page = page.replace('<script src="reading.js"></script>', '<script src="reading.js"></script>' + SCRIPT, 1)
    (root / 'index.html').write_text(page, encoding='utf-8')


class LifeHideTests(unittest.TestCase):
    def test_hide_and_show_companion_area(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行隐藏陪伴区检查')
        with tempfile.TemporaryDirectory(prefix='leswi-life-hide-') as folder:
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
                # The Windows review runner already confines this loopback-only fixture.
                review_flags = ['--no-sandbox'] if os.environ.get('LESWI_REVIEW_TESTS') == '1' else []
                with (root / 'edge.log').open('wb') as log:
                    process = subprocess.Popen([edge, *HEADLESS, *review_flags, '--no-first-run', '--disable-extensions',
                                                '--disable-background-networking', '--window-size=1100,900',
                                                '--user-data-dir=' + str(root / 'profile'),
                                                f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(60), '隐藏陪伴区检查未回传结果')
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 22, results)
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
const tick = () => new Promise(r => setTimeout(r, 30));
window.lifeHideCheck = async function () {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  localStorage.removeItem('leswi-life-hidden');
  attentionPrefs = {sound: true, popup: true, life_hidden: false};
  const saved = [];
  api = async (path, body) => { if (path.endsWith('/attention_settings') && body) saved.push(body.life_hidden); return []; };
  refresh = async () => {};
  const work = {id: 'work', name: '工作群'}, life = {id: 'life', name: '林穗', life: 'single', life_type: 'single'};
  const at = space => ({space, spaces: [work, {...life}], life: !!space.life, lanes: [], held_calls: [],
                        members: [{id: 'codex', label: 'Codex', avatar: '', ok: true, enabled: true}], avatar_members: [], projects: []});
  S = at(work);
  wireContextMenu();
  renderSide();
  const lifeRows = () => document.querySelectorAll('#spaces .space.life, #spaces .life-head').length;
  const menuItems = el => {
    el.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true, clientX: 20, clientY: 20}));
    const items = [...$('contextMenu').querySelectorAll('button')].map(b => b.textContent);
    $('contextMenu').hidden = true;
    return items;
  };
  check(lifeRows() === 2, '一开始没看到陪伴区标题和她那一行');
  const switched = [], openChat = switchSpace;
  switchSpace = id => switched.push(id);
  const ping = {member: 'linsui', label: '林穗', text: '在干嘛', life: 'life', unread: 1, unread_all: 1};
  lifeBubble(ping);
  const popup = document.querySelector('.life-bubble');
  const close = popup.querySelector('button[aria-label="关闭提醒"]');
  check(close?.checkVisibility(), '陪伴消息弹窗缺少关闭按钮');
  const bounds = popup.getBoundingClientRect(), closeBounds = close.getBoundingClientRect();
  check(closeBounds.right <= bounds.right && bounds.right - closeBounds.right < 12 &&
        closeBounds.top >= bounds.top && closeBounds.top - bounds.top < 12, '关闭按钮不在右上角');
  close.click();
  check(!popup.isConnected && switched.length === 0 && S.life_unread === 1, '关闭弹窗时切了聊天或清了未读');
  lifeBubble(ping);
  document.querySelector('.life-bubble b').click();
  check(!document.querySelector('.life-bubble') && switched.join(',') === life.id, '点击消息没有打开对应的单聊');
  switchSpace = openChat;
  check(menuItems(document.querySelector('#spaces .space.life')).includes('隐藏陪伴区'), '在她那一行右键没有「隐藏陪伴区」');
  check(menuItems($('lifeTab')).includes('隐藏陪伴区'), '在聊天标签右键没有「隐藏陪伴区」');
  check(!menuItems(document.querySelector('#spaces .space:not(.life)')).includes('隐藏陪伴区'), '工作空间那一行也能隐藏陪伴区');
  check(!menuItems(document.querySelector('.side-fill')).includes('显示陪伴区'), '没隐藏时空白处也出现「显示陪伴区」');

  // Right-click the Chat tab to hide the companion area.
  $('lifeTab').dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
  $('contextMenu').querySelector('[data-hide-life]').click(); await tick();
  check(lifeRows() === 0 && $('lifeTab').hidden, '隐藏后陪伴区标题、聊天标签或列表还在');
  check(localStorage.getItem('leswi-life-hidden') === '1', '隐藏没有记下来，重开会又出现');

  // 2. 隐藏期间：不弹角落气泡、不发系统通知、不亮红点，但未读照记
  lifeBubble({member: 'linsui', label: '林穗', text: '在干嘛', life: 'life', unread: 3, unread_all: 3});
  check(!document.querySelector('.life-bubble'), '隐藏期间她主动找你还弹了角落气泡');
  check(S.spaces.find(s => s.id === 'life').unread === 3 && lifeRows() === 0, '隐藏期间未读没记下，或陪伴区又露出来了');
  attentionEvent('reply', {scope: 'life', id: 91, member: 'linsui', label: '林穗'});
  check(!attentionSeen.has('reply:life:91'), '隐藏期间她回复了还走系统通知');
  attentionEvent('reply', {scope: 'work', id: 92, member: 'codex', label: 'Codex'});
  check(attentionSeen.has('reply:work:92'), '工作群的系统通知被一起拦掉了');
  check(saved.at(-1) === true, '隐藏没有存进软件设置，换了端口重开会又出现');
  // 2b. 后台陪伴房间的 space_news：不浮提示、不发系统通知；工作空间的照常
  $('toast').hidden = true; $('toast').textContent = '';
  onEvent('space_news', {id: 'life', name: '林穗', text: '林穗 回复了', count: 1});
  check($('toast').hidden && !$('toast').textContent.includes('林穗'), '隐藏期间后台陪伴回复还浮出了姓名提示');
  attentionEvent('space_news', {id: 'life', name: '林穗', text: '林穗 回复了', count: 1});
  check(!attentionSeen.has('news:life:1'), '隐藏期间陪伴的 space_news 还走系统通知');
  // 2c. 卡住后自动续做：陪伴的不通知，工作群的照常
  observeAttentionProgress({executions: []});
  const stalled = (id, scope) => ({id, member: 'linsui', attention_scope: scope, metadata: {stalled: {'第几次': 2}}});
  observeAttentionProgress({executions: [stalled(7, 'life'), stalled(8, 'work')]}, 'work');
  check(!attentionSeen.has('stall:life:7:2'), '隐藏期间陪伴卡住续做还进了通知');
  check(attentionSeen.has('stall:work:8:2'), '工作群卡住续做的通知被一起拦掉了');
  // 2d. 换端口重开：这个网址的 localStorage 是空的，靠软件设置仍然藏着
  localStorage.removeItem('leswi-life-hidden');
  attentionPrefs = {sound: true, popup: true, life_hidden: true};
  renderSide();
  check(lifeHidden() && lifeRows() === 0, '换了端口（本地存储为空）陪伴区又露出来了');

  // 3. 空白处右键才有「显示陪伴区」；成员那一行不算空白
  check(!menuItems($('members').querySelector('.member')).includes('显示陪伴区'), '在成员那一行右键也出现「显示陪伴区」');
  check(menuItems(document.querySelector('.side-fill')).includes('显示陪伴区'), '左栏空白处右键没有「显示陪伴区」');
  document.querySelector('.side-fill').dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
  $('contextMenu').querySelector('[data-show-life]').click(); await tick();
  check(lifeRows() === 2 && document.querySelector('#spaces .space.life .dot')?.textContent === '3', '显示回来后陪伴区或未读数没回来');
  check(saved.at(-1) === false, '显示回来没有存进软件设置');

  // 4. 正开着她的聊天时隐藏：先换回工作群再藏；换不出去就不藏
  S = at(life); renderSide();
  const realSwitch = switchSpace;
  switchSpace = async () => {};  // the switch is refused
  await hideLife();
  check(!lifeHidden() && S.space.id === 'life', '换不出陪伴区时也藏起来了');
  switchSpace = async id => { S = at(id === 'work' ? work : life); renderSide(); };
  await hideLife();
  check(lifeHidden() && S.space.id === 'work' && lifeRows() === 0, '在她的聊天里隐藏，没有先换回工作群');

  // 5. 从别的入口进了陪伴聊天（比如新建了一位），陪伴区自己显示回来
  S = at(life); renderSide();
  check(!lifeHidden() && lifeRows() === 2, '已经在陪伴聊天里，左栏还藏着陪伴区');
  switchSpace = realSwitch;
  localStorage.removeItem('leswi-life-hidden');
  return {ok: true, checks};
};
window.lifeHideCheck().catch(e => ({ok: false, error: e.stack}))
  .then(async result => { await realFetch('/result', {method: 'POST', body: JSON.stringify(result)}); });
</script>
'''


if __name__ == '__main__':
    unittest.main()
