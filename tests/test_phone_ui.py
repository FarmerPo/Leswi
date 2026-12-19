"""Narrow mobile layout and fast attachment changes, using synthetic responses in headless Edge."""
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS


class PhoneWindowTests(unittest.TestCase):
    def test_feedback_preview_and_reconnect(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行手机界面检查。')
        source = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'
        with tempfile.TemporaryDirectory(prefix='leswi-phone-ui-') as folder:
            root = pathlib.Path(folder)
            for name in ('phone.css', 'phone.js', 'phone-rich.js', 'icon.svg'):
                shutil.copyfile(source / name, root / name)
            html = (source / 'phone.html').read_text(encoding='utf-8')
            html = html.replace('="/', '="./').replace('</body>', '<script defer src="check.js"></script></body>')
            (root / 'phone.html').write_text(html, encoding='utf-8')
            (root / 'check.js').write_text(CHECK, encoding='utf-8')
            # Edge can impose a minimum outer window width. Check the real viewport inside each frame.
            (root / 'frames.html').write_text(FRAMES, encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--window-size=800,900', '--disable-extensions',
                                     '--user-data-dir=' + str(root / 'profile'), '--virtual-time-budget=8000',
                                     '--dump-dom', (root / 'frames.html').as_uri()],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
            for width in (320, 390):
                self.assertIn(f'data-size{width}="ok"', result.stdout.decode('utf-8', 'replace'))


FRAMES = """<!doctype html><body>
<script>onmessage = e => document.body.dataset['size' + e.data.width] = e.data.result;</script>
<iframe width="320" height="640" src="phone.html"></iframe>
<iframe width="390" height="844" src="phone.html"></iframe>
"""


CHECK = r"""
(async () => {
  const assert = (ok, message) => { if (!ok) throw new Error(message); };
  const tick = () => new Promise(done => setTimeout(done, 40));
  let sent, build, approved = false, connected = true, ended = '', asked = 0, left = 0;
  const state = {space:'工作区', project:'夏日展览', members:[{id:'claude', label:'Claude'}, {id:'codex', label:'Codex'}],
    messages:[{id:4, member:'codex', label:'Codex', text:'检查一下展览说明。', created:new Date().toISOString(),
      card:{state:'readonly', questions:[{question:'哪天？', options:['今天','明天'], multiple:false}]},
      files:[{index:1, name:'展览介绍.txt'}, {index:2, name:'示意图.png'}]}],
    tasks:[{id:'example', label:'Claude', title:'核对介绍', seconds:27, detail:'正在校对', status:'进行中'}],
    reviews:[], builds:[], failed:[], revision:4};
  window.fetch = async (url, opts) => {
    asked++;
    if (!connected) throw new TypeError('offline');
    if (ended) return Response.json({ended}, {status:403});
    const body = JSON.parse(opts.body);
    if (url === '/pair') return Response.json({token:'test', code:'123456'});
    if (url === '/state') return Response.json(approved ? state : {code:'123456'});
    if (url === '/file') return body.index === 1 ? new Response('开放时间') : new Response(new Blob(['test'], {type:'image/png'}));
    if (url === '/send') sent = body;
    if (url === '/leave') left++;
    if (url === '/build') build = body;
    return Response.json({ok:true});
  };
  $('connect').click();
  await tick();
  assert($('code').textContent === '123456' && main.hidden, 'pairing');
  approved = true;
  await poll();
  assert(!main.hidden && $('tasks').textContent.includes('正在校对'), 'progress');
  assert(!localStorage.getItem('phone'), 'not opted in');
  assert(document.querySelector('.questions fieldset').disabled && !document.querySelector('.questions button')
    && document.querySelector('.questions').textContent.includes('仅供查看'), 'read only card');
  assert($('start').textContent.includes('其他项目') && $('start').textContent.includes('「夏日展览」的主群聊')
    && !$('start').hidden && $('scope').textContent.includes('只限当前项目的主群聊'), 'privacy');
  assert(document.body.scrollWidth <= innerWidth && $('chat').clientHeight > 200 &&
    $('send').getBoundingClientRect().right <= innerWidth && $('send').getBoundingClientRect().bottom <= innerHeight, 'layout');
  document.querySelector('.file').click();
  await tick();
  assert($('content').textContent === '开放时间', 'text');
  $('dismiss').click();
  document.querySelectorAll('.file')[1].click();
  await tick();
  assert($('preview').open && $('content').querySelector('img'), 'new preview closed by old dialog');
  $('dismiss').click();
  // An attachment alone is a draft. Neither the bubble nor the long-press menu may retarget it silently.
  const file = new File(['hello'], '草稿.txt');
  uploads = [file]; drawUploads(); editor();
  const packet = pending = {text:'', member:'claude', files:[{name:file.name}]};
  let warning = '';
  window.confirm = message => { warning = message; return false; };
  document.querySelector('.feedback button').click();
  assert(warning.includes('Codex') && warning.includes('1 个附件') && !input.value && selected === 'claude'
    && uploads[0] === file && pending === packet && !$('uploads').hidden, 'cancel attachment only');
  input.value = '给 Claude'; warning = '';
  document.querySelector('.more').click();
  $('actions').querySelectorAll('button')[1].click();
  assert(warning.includes('附件') && input.value === '给 Claude' && selected === 'claude' && uploads[0] === file, 'cancel mixed draft');
  members([state.members[1]]);
  assert(!selected && $('send').disabled && uploads[0] === file, 'removed recipient');
  members(state.members); select('claude');
  input.value = '';
  window.confirm = () => true;
  document.querySelector('.feedback button:last-child').click();
  assert(input.value.includes('展览介绍.txt') && !pending && !uploads.length && $('uploads').hidden, 'feedback');
  $('send').click();
  await tick();
  assert(sent.member === 'codex' && !sent.files && sent.text.includes('请修改'), 'recipient without draft files');
  state.builds = [{id:'job', label:'Codex', task:'改说明', files:['展览介绍.txt']}];
  await poll();
  assert($('reviews').textContent.includes('展览介绍.txt'), 'scope');
  window.confirm = () => true;
  document.querySelector('#reviews .primary').click();
  await tick();
  assert(build.id === 'job' && build.accepted === true, 'approval');
  connected = false;
  await poll();
  assert(main.hidden, 'offline');
  connected = true;
  await poll();
  assert(!main.hidden && document.querySelectorAll('article').length === 1, 'reconnect');
  // Past 30 s without an answer the phone stops retrying and offers both ways out.
  const realNow = Date.now;
  let shift = 0;
  Date.now = () => realNow() + shift;
  connected = false;
  await poll();
  assert($('welcome').textContent === '正在重连' && $('retry').hidden, 'short drop');
  // Two clock reads straddling 30 s used to stop retrying while still saying 正在重连.
  const start = failing;
  let reads = 0;
  Date.now = () => start + (reads++ ? 30001 : 29999);
  await poll();
  const saysRetrying = $('welcome').textContent === '正在重连';
  asked = 0;
  Date.now = () => realNow() + shift;
  await new Promise(done => setTimeout(done, 1700));
  assert(saysRetrying === (asked > 0), 'screen and retrying disagree at 30 s');
  shift = 31000;
  await poll();
  assert($('welcome').textContent === '连不上电脑' && !$('retry').hidden && !$('repair').hidden && !$('cancel').hidden, 'stuck');
  asked = 0;
  await new Promise(done => setTimeout(done, 2000));
  assert(asked === 0, 'kept retrying after giving up');
  connected = true;
  $('retry').click();
  await tick();
  assert(!main.hidden && $('pair').hidden, 'manual retry');
  connected = false;
  await poll();
  shift = 62000;
  await poll();
  // Re-pairing tells the desktop to end the link; if it cannot be reached the phone says so.
  $('repair').click();
  await tick();
  assert(left === 0 && $('guide').textContent.includes('没收到电脑确认') && $('scope').hidden, 'repair unconfirmed');
  token = 'test';
  connected = false;
  await poll();
  shift = 93000;
  await poll();
  connected = true;
  $('repair').click();
  await tick();
  assert(left === 1 && $('welcome').textContent === '连接已结束' && $('guide').textContent.includes('重新开启配对') && $('repair').hidden, 'repair');
  Date.now = realNow;
  connected = true;
  token = 'test';  // a new pairing is a new address and page; just resume the session here
  await poll();
  assert(!main.hidden, 'paired again');
  // A refusal that names why ends the link instead of reconnecting.
  ended = 'project';
  await poll();
  assert($('welcome').textContent === '连接已结束' && $('guide').textContent.includes('切换了项目') && $('retry').hidden
    && !sessionStorage.getItem('phone'), 'named ending');
  asked = 0;
  await new Promise(done => setTimeout(done, 2000));
  assert(asked === 0, 'polled after the ending');
  parent.postMessage({width:innerWidth, result:'ok'}, '*');
})().catch(e => parent.postMessage({width:innerWidth, result:String(e)}, '*'));
"""
