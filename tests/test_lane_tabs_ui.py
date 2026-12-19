"""Switching side-thread tabs must not mix them (Codex review 2026-11-19): a tab's history arriving late, after the user
moved on to another, is not put under the new one; a message sent in one tab and not yet confirmed shows only there.

Runs the production app.js in a headless Edge window with the service calls stubbed, the way test_chat_scroll_ui does.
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
                        'timing: () => \'\', focus(){}, note(){}, taskFreed(){}, fetchProgress(){}, sendInterjection: async () => null};</script>')
    if '<script src="reading.js"></script>' not in page:
        raise AssertionError('index.html no longer loads reading.js')
    page = page.replace('<script src="reading.js"></script>', '<script src="reading.js"></script>' + SCRIPT, 1)
    (root / 'index.html').write_text(page, encoding='utf-8')


class LaneTabTests(unittest.TestCase):
    def test_tabs_do_not_mix(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行附栏切换检查')
        with tempfile.TemporaryDirectory(prefix='leswi-lane-tabs-') as folder:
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
                        self.assertTrue(finished.wait(60), '附栏切换检查未回传结果')
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 5, results)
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
window.laneCheck = async function () {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  const shown = () => $('thread').textContent;
  S = {space: {id: 's1', name: '甲空间'}, spaces: [{id: 's1', name: '甲空间'}], life: false, lanes: ['甲', '乙'], held_calls: [], members: [], projects: []};
  laneSpace = 's1';
  let release = null;
  const never = () => new Promise(() => {});  // the service never answers an action: a send stays unconfirmed
  api = async url => {
    if (url.startsWith('/api/do/')) return never();
    if (url.startsWith('/api/notices')) return [];
    const which = JSON.parse(decodeURIComponent(url.split('lane=')[1]));
    if (which === '甲') { await new Promise(r => { release = r; }); return [{id: 1, member: null, text: '甲栏的旧话'}]; }
    if (which === '乙') return [{id: 2, member: null, text: '乙栏的旧话'}];
    return [];
  };

  // 1. 快速从甲切到乙，甲的历史晚到
  const slow = openLane('甲');
  await tick();
  await openLane('乙');
  check(shown().includes('乙栏的旧话'), '乙栏没显示自己的历史');
  release(); await slow; await tick();
  check(!shown().includes('甲栏的旧话'), '甲栏晚到的历史追加进了乙栏');
  check(lane === '乙', '当前标签不是乙');

  S.avatar_members = [];
  const scroller = $('scroller');
  const atLatest = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= 1;
  const previousApi = api;
  api = async url => {
    if (!url.startsWith('/api/messages')) return [];
    const tab = JSON.parse(decodeURIComponent(url.split('lane=')[1])) || '主栏';
    if (tab === '甲') {
      // A live draft can fill the scroller while the new tab's history is still in flight.
      await tick();
      showPartial({member: 'claude', text: '正在写的长回复'});
      $('thread').querySelector('.writing').style.minHeight = '1000px';
      scroller.scrollTop = 0;
      Reading.rescan();
    }
    return Array.from({length: 24}, (_, i) => ({id: i + 100, text: tab + ' 的消息 ' + (i + 1)}));
  };
  await loadThread();
  Reading.jump(); await tick();
  scroller.scrollTop = 0; Reading.rescan();
  check(!Reading.follow() && !atLatest(), '长对话的测试没有离开底部：' + [scroller.scrollHeight, scroller.clientHeight, scroller.scrollTop, Reading.follow(), $('thread').children.length]);
  await openLane('甲');
  check(shown().includes('甲 的消息 24') && atLatest() && Reading.follow() && !Reading.unread(),
    '切到甲栏没有定位最新消息：' + [shown().includes('甲 的消息 24'), scroller.scrollTop, scroller.scrollHeight, scroller.clientHeight, Reading.follow(), Reading.unread(), $('toast').textContent]);
  $('thread').querySelector('[data-message-id="110"]').style.minHeight = '500px';
  await tick();
  check(atLatest(), '图片一类内容在切栏后变高，把最新消息挤出了视图');
  scroller.scrollTop = 0; Reading.rescan();
  await openLane(''); await tick();
  check(shown().includes('主栏 的消息 24') && atLatest(), '切回主栏没有定位最新消息');
  scroller.scrollTop = 0; Reading.rescan();
  S = {...S, space: {id: 'scroll-workspace', name: '滚动测试空间'}};
  await loadThread(); await tick();
  check(laneSpace === 'scroll-workspace' && atLatest(), '切换空间后没有定位最新消息');
  S = {...S, space: {id: 's1', name: '甲空间'}};
  api = async () => [];
  await loadThread(); await openLane('乙');
  const scrollSpaces = [{id: 'game', name: '游戏'}, {id: 'dev', name: 'Leswi Development'}];
  const scrollState = id => ({...S, space: scrollSpaces.find(s => s.id === id), spaces: scrollSpaces, lanes: [], modes: []});
  let scrollSpace = 'game';
  api = async (url, body) => {
    if (url.startsWith('/api/do/space')) { scrollSpace = body.id; return {}; }
    if (url === '/api/state') return scrollState(scrollSpace);
    if (url.startsWith('/api/do/draft')) return {seq: 0, text: ''};
    if (url.startsWith('/api/messages')) {
      return Array.from({length: 24}, (_, i) => ({id: i + 200, text: scrollSpace + ' 的消息 ' + (i + 1)}));
    }
    return [];
  };
  await showSpace(scrollState('game')); await tick();
  scroller.scrollTop = 0; Reading.rescan();
  await switchSpace('dev'); await tick();
  check(S.space.id === 'dev' && atLatest() && Reading.follow(), '从游戏切到开发没有跳到末尾');
  const layout = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
  $('input').value = '草稿\n'.repeat(14); grow(); await layout();
  check(atLatest() && Reading.follow(), '切空间后恢复长草稿，最新消息被输入框挤出了视图');
  $('input').value = ''; grow(); await layout();
  const late = $('thread').lastElementChild;
  late.style.minHeight = '600px'; await layout();
  check(atLatest(), '跨空间后首次排版没有跟到末尾：' + [scroller.scrollTop, scroller.scrollHeight, scroller.clientHeight, Reading.follow()]);
  const beforeReflow = scroller.scrollTop;
  late.style.minHeight = '';
  check(scroller.scrollTop < beforeReflow - 300, '浏览器没有先把滚动位置夹到缩短后的末尾');
  late.style.minHeight = '450px'; await layout();
  check(atLatest() && Reading.follow() && !Reading.unread(), '从游戏切到开发后，内容先缩再长使聊天弹回上面');
  scroller.scrollTop = 100; await layout();
  const readingTop = scroller.scrollTop;
  late.style.minHeight = '650px'; await layout();
  check(scroller.scrollTop === readingTop && !atLatest() && !Reading.follow(), '主动往上翻时又被晚到的内容拉到底');

  // A switch reopens the event stream after the snapshot. No more text may arrive before the final reply.
  const live = {member:'gpt', execution:'dev-chat', lane:'', opening:false};
  const sideWork = {member:'gpt', execution:'dev-work', lane:'甲', opening:true};
  const chatSnapshot = {...live, text:'切走前，切走后'};
  let partials = [chatSnapshot, {...sideWork, text:'先检查。\n\n检查完成', keep:'先检查。'}];
  const question = {id: 301, text: '开发区最后一问'};
  let readMessages = () => [question];
  const scrollApi = api;
  api = async (url, body) => {
    if (url === '/api/state') return {...scrollState(scrollSpace), history_members:[{id:'gpt'}],
      partials:scrollSpace === 'dev' ? partials : []};
    if (url.startsWith('/api/messages') && scrollSpace === 'dev') return readMessages();
    return scrollApi(url, body);
  };
  onEvent('partial', {...live, text:'切走前'});
  await switchSpace('game');
  check(!shown().includes('切走前'), '切到游戏后仍有开发区的草稿');
  await switchSpace('dev');
  check($('thread').querySelector('.writing .md')?.textContent === chatSnapshot.text && !shown().includes('检查完成'),
    '生成中切回，没恢复后台续写的文字，或串入了附栏文字');
  onEvent('partial', {...live, text:'切回后继续写'});
  await openLane('甲');
  check(shown().includes('检查完成') && !shown().includes('切回后继续写'), '按空间恢复的工作进度没有留在附栏');
  onEvent('reply', {...sideWork, id:302, text:'检查完成'});
  check(shown().split('检查完成').length === 2 && shown().includes('先检查。'), '恢复后正式汇报重复或丢了开工说明');
  await openLane('');
  check(shown().includes('切回后继续写') && !shown().includes('切走前'), '切栏后普通聊天丢字或显示了过期内容');
  const complete = {...live, id:303, text:'切回后继续写完了'};
  onEvent('reply', complete);
  check(!$('thread').querySelector('.writing') && shown().split('切回后继续写').length === 2,
    '普通聊天正式回复没有替换恢复的草稿');
  await switchSpace('game');
  partials = [];
  readMessages = () => [question, complete];
  await switchSpace('dev');
  check(!$('thread').querySelector('.writing') && shown().split(complete.text).length === 2,
    '收到完成通知后切回又显示了过期草稿或重复回复');

  // The final event may overtake the history request, whether or not that read already contains the reply.
  for (const saved of [false, true]) {
    await switchSpace('game');
    partials = [chatSnapshot];
    readMessages = () => {
      onEvent('partial', {...live, text:'读取历史期间继续写'});
      onEvent('reply', complete);
      return saved ? [question, complete] : [question];
    };
    await switchSpace('dev');
    check(!shown().includes('切走前') && !$('thread').querySelector('.writing') && shown().split(complete.text).length === 2
      && shown().indexOf(complete.text) > shown().indexOf(question.text), '历史晚到后回复重复、错位或恢复了旧草稿');
  }
  api = async () => [];
  await showSpace({...S, space: {id: 's1', name: '甲空间'}, spaces: [{id: 's1', name: '甲空间'}], lanes: ['甲', '乙']});
  await openLane('乙');
  api = previousApi;

  const workRoute = messageEl({id:4, text:'工作消息', route:'已回复：Codex'});
  S.life = true;
  const lifeRoute = messageEl({id:5, text:'陪伴消息', route:'已回复：Codex'});
  S.life = false;
  check(workRoute.textContent.includes('已回复：Codex') && !lifeRoute.textContent.includes('已回复：Codex'),
    '工作消息的简短状态或陪伴区的隐藏错误');

  // 2. 在甲栏发一条还没确认的消息，切到乙栏
  api = async url => url.startsWith('/api/do/') ? never() : [];
  S.members = [{id: 'codex', label: 'Codex', avatar: ''}];
  await openLane('甲');
  $('input').value = '甲栏还没确认的话';
  send(); await tick();
  check(shown().includes('甲栏还没确认的话'), '甲栏自己没显示刚发的话');
  await openLane('乙');
  check(!shown().includes('甲栏还没确认的话'), '甲栏未确认的消息出现在乙栏');
  await openLane('甲');
  check(shown().includes('甲栏还没确认的话'), '回到甲栏，未确认的消息不见了');

  // A work opening survives a tab switch while its final text is held for file checks.
  S.history_members = S.members;
  const heldWork = {member: 'codex', execution: 'work-in-a', lane: '甲'};
  const finalWork = {...heldWork, id: 30, text: '正式汇报'};
  let savedWork = [];
  api = async url => url.startsWith('/api/messages') && url.endsWith(encodeURIComponent(JSON.stringify('甲'))) ? savedWork : [];
  onEvent('partial', {...heldWork, text: '我先核对文件。\n\n正式汇报', opening: true});
  await openLane('乙');
  onEvent('partial', {...heldWork, text: '我先核对文件。', opening: true, held: true});
  check(!shown().includes('我先核对文件。') && !shown().includes('正式汇报'), '甲栏的开工说明或正文串到了乙栏');
  await openLane('甲');
  check($('thread').querySelector('.writing .md')?.textContent === '我先核对文件。正式汇报', '核对期间切回甲栏，流式文字没有回来');
  onEvent('reply', finalWork);
  check(!writing[heldWork.execution] && $('thread').querySelector('[data-message-id="30"]')?.previousElementSibling?.querySelector('.md')?.textContent === '我先核对文件。',
    '切回后正式回复到了，但没有在前面只保留开工说明');
  check(shown().split('正式汇报').length === 2, '正式汇报重复显示');

  const otherWork = {...heldWork, execution: 'work-in-a-again'};
  onEvent('partial', {...otherWork, text: '我再核对一次。\n\n第二份汇报', opening: true});
  onEvent('partial', {...otherWork, text: '我再核对一次。', opening: true, held: true});
  await openLane('乙');
  const otherReport = {...otherWork, id: 31, text: '第二份汇报'};
  savedWork = [finalWork, otherReport];
  onEvent('reply', otherReport);
  await openLane('甲');
  check($('thread').querySelector('[data-message-id="31"]')?.previousElementSibling?.querySelector('.md')?.textContent === '我再核对一次。',
    '正式回复在离开期间到了，切回甲栏仍丢了开工说明');
  check(!writing[otherWork.execution] && shown().split('第二份汇报').length === 2, '切回后又显示了已结束的草稿');

  const finalOnly = {...heldWork, execution: 'final-only-in-a'};
  onEvent('partial', {...finalOnly, text: '只有正式回复。', opening: true});
  onEvent('partial', {...finalOnly, text: '', opening: true, held: true});
  await openLane('乙');
  const justReply = {...finalOnly, id: 32, text: '只有正式回复。'};
  let sendHistory;
  api = async url => url.startsWith('/api/messages') ? new Promise(resolve => { sendHistory = resolve; }) : [];
  const returningToWork = openLane('甲');
  onEvent('reply', justReply);
  sendHistory([...savedWork, justReply]);
  await returningToWork;
  check(shown().split('只有正式回复。').length === 2 && !$('thread').querySelector('[data-opening-for="32"]'),
    '切回时同时收到正式回复和含这条回复的历史，出现了重复或空的气泡');

  api = async () => [];
  const stoppedWork = {...heldWork, execution: 'stopped-work-in-a'};
  onEvent('partial', {...stoppedWork, text: '随后被停止的开工说明。', opening: true});
  await openLane('乙');
  onEvent('free', stoppedWork);
  await openLane('甲');
  check(!shown().includes('随后被停止的开工说明。'), '切回时恢复了已停止轮次的草稿');

  // 3. ＋ 在当前空间那一行；附栏是挂在空间下面的子行，像图层（user 2026-11-19）
  renderSide();
  check(document.querySelector('#spaces .space.current .add-lane'), '当前空间那一行没有 ＋');
  const rows = () => [...document.querySelectorAll('#spaces .lane-row')];
  check(rows().map(r => r.querySelector('.lane-name').textContent).join() === '甲,乙', '附栏没挂在空间下面');
  check(document.querySelector('#spaces .space.current').nextElementSibling === rows()[0], '附栏没紧跟在当前空间下面');
  check(rows().find(r => r.classList.contains('on')).textContent.startsWith('甲'), '当前附栏那一行没亮');
  check(!document.querySelector('#spaces .space.current').classList.contains('on'), '在附栏里时空间那一行还亮着');
  check(!$('lanes'), '聊天区顶上还留着附栏那一排');
  renderSide();
  check(rows().length === 2, '重画侧边栏后附栏行数不对');
  await openLane('乙');
  document.querySelector('#spaces .space.current').click(); await tick();
  check(lane === '' && document.querySelector('#spaces .space.current').classList.contains('on'), '点空间那一行没回到主栏');
  await openLane('甲');
  const asked = [];
  api = async url => {
    if (url.startsWith('/api/do/')) { asked.push(url); return {ok: true, lanes: ['乙']}; }
    return [];
  };
  confirmBox = async () => true;
  await closeLane('甲');
  check(asked.some(u => u.includes('close_lane')), '关附栏没有告诉软件');
  check(lane === '' && !rows().some(r => r.textContent.includes('甲')), '关掉的附栏还在，或没回到主栏');

  // 4. 在 A 空间关附栏，回音没到就切到 B 空间：A 的结果不能盖掉 B 的附栏（GPT review 2026-11-19）
  const lateClose = async (closing, viewing, why) => {
    S = {space: {id: 'sA', name: 'A'}, spaces: [{id: 'sA', name: 'A'}, {id: 'sB', name: 'B'}], life: false,
         lanes: ['甲', '乙'], held_calls: [], members: [], projects: []};
    await loadThread(); await openLane(closing);
    let answer = null;
    api = async url => url.startsWith('/api/do/') ? new Promise(r => { answer = r; }) : [];
    const pending = closeLane(closing);
    await tick();
    check(answer, why + '：关附栏没有发出去');
    S = {space: {id: 'sB', name: 'B'}, spaces: S.spaces, life: false, lanes: ['甲', '丁'], held_calls: [], members: [],
         projects: []};
    renderSide(); await loadThread(); await openLane(viewing);
    answer({ok: true, lanes: ['乙']}); await pending; await tick();
    check(S.lanes.join() === '甲,丁', why + '：B 空间的附栏列表被 A 的结果换掉了');
    check(lane === viewing, why + '：B 空间正在看的附栏被切走了');
    check(rows().map(r => r.querySelector('.lane-name').textContent).join() === '甲,丁', why + '：B 空间侧边栏的附栏不对');
  };
  await lateClose('甲', '甲', '同名');
  await lateClose('乙', '丁', '不同名');

  // 5. 同一空间换附栏：左栏不拿旧的进度重画，也不在等记录时先清空，只有中间变（user 2026-11-19）
  S = {space: {id: 'sC', name: 'C'}, spaces: [{id: 'sC', name: 'C'}], life: false, lanes: ['甲', '乙'], held_calls: [],
       members: [], projects: []};
  api = async url => url.startsWith('/api/do/') ? never() : [];
  await loadThread();
  const drawn = [];
  ProgressUI.setState = () => drawn.push('setState'); ProgressUI.reset = () => drawn.push('reset');
  let arrive = null, noticesAsked = false;
  api = async url => {
    if (url.startsWith('/api/messages')) await new Promise(r => { arrive = r; });
    if (url.startsWith('/api/notices')) noticesAsked = true;
    return [];
  };
  const opening = openLane('甲');
  await tick();
  check(arrive && !drawn.length, '换附栏时，记录还没到左栏就被清空或重画了');
  check(noticesAsked && $('progressWaiting').hidden, '切栏还在串行读记录或显示旧的待处理卡');
  arrive(); await opening;
  check(drawn.join() === 'reset', '换附栏时左栏用旧的进度重画了：' + drawn.join());
  check(!$('progressWaiting').hidden, '当前附栏加载后没有恢复待处理区域');

  // 6. 左边能改名：空间那一行和附栏那一行都有 ✎；附栏改名只换显示的名字（user 2026-11-19）
  ProgressUI.setState = () => {}; ProgressUI.reset = () => {};
  api = async url => url.startsWith('/api/do/') ? never() : [];
  renderSide();
  check(document.querySelector('#spaces .space .rename'), '空间那一行没有改名');
  check(rows().every(r => r.querySelector('.lane-rename')), '附栏那一行没有改名');
  const sent = [];
  ask = async () => '按钮';
  api = async (url, body) => {
    if (url.startsWith('/api/do/')) { sent.push([url, JSON.stringify(body)]); return {ok: true, lane_titles: {'甲': '按钮'}}; }
    return [];
  };
  await renameLane('甲');
  check(sent.some(([u, b]) => u.includes('rename_lane') && String(b).includes('按钮')), '附栏改名没有告诉软件');
  check(rows()[0].querySelector('.lane-name').textContent === '按钮', '附栏改名后左边还是旧名字');
  check(laneNames().includes('甲'), '附栏改名把原来的标签换掉了（原话记的是原来的名字）');
  sent.length = 0; ask = async () => '乙';
  await renameLane('甲');
  check(!sent.length, '改成另一条附栏的名字也发出去了');
  ask = async () => '按钮'; await newLane();
  check(lane === '甲', '输入改过的名字没有打开那条附栏');
  ask = async () => '新名'; S = {...S, spaces: [{id: 'sC', name: 'C'}, {id: 'sD', name: 'D'}]};
  api = async (url, body) => { sent.push([url, JSON.stringify(body)]); return {...S, spaces: [{id: 'sC', name: 'C'}, {id: 'sD', name: '新名'}]}; };
  await renameSpace(S.spaces[1]);
  check(sent.some(([u, b]) => u.includes('/space') && String(b).includes('"sD"')), '改别的空间名字时没带上是哪个空间');

  // 7. 书写框跟着当前栏：每条栏各记在和谁说，切回来接着跟那边的人说（user 2026-11-19）
  api = async url => url.startsWith('/api/do/') ? never() : [];
  S = {...S, spaces: [{id: 'sC', name: 'C'}], talking_to: {member: 'claude', label: 'Claude'},
       members: [{id: 'claude', label: 'Claude'}, {id: 'codex', label: 'Codex'}, {id: 'gpt', label: 'GPT'}],
       lane_talking_to: {'乙': {member: 'codex', label: 'Codex'}}};
  await openLane('乙');
  check($('talking').hidden && $('sendTo').textContent.includes('Codex') && !$('input').placeholder.includes('Codex')
    && $('sendTo').querySelector('#stopTalking'), '回到乙栏，唯一收件人提示没换成 Codex 或取消入口丢失');
  document.querySelector('#spaces .space.current').click(); await tick();
  check($('sendTo').textContent.includes('Claude') && !$('sendTo').textContent.includes('Codex'), '回到主栏，唯一收件人提示没换回 Claude');
  await openLane('甲');
  check($('talking').hidden && !$('sendTo').querySelector('#stopTalking') && !$('sendTo').textContent.includes('Claude'), '甲栏仍显示另一栏的收件人');
  ProgressUI.fetchProgress = () => {};
  onEvent('talking_to', {member: 'gpt', label: 'GPT', lane: '乙'});
  check($('talking').hidden, '乙栏换了人，甲栏的书写框跟着变了');
  await openLane('乙');
  check($('sendTo').textContent.includes('GPT') && !$('sendTo').textContent.includes('Codex'), '乙栏换成 GPT 后，回到乙栏唯一收件人提示没跟着换');
  const bodies = [];
  api = async (url, body) => { if (url.includes('/api/do/send')) bodies.push(body); return url.startsWith('/api/do/') ? never() : []; };
  $('input').value = '嗯'; send(); await tick();
  check(bodies[0] && bodies[0].talking_to === 'gpt' && bodies[0].lane === '乙', '乙栏发出的消息没带上乙栏在和谁说');
  check(bodies[0].draft && bodies[0].draft.lane === '乙', '乙栏发出的消息，草稿没记是哪条栏的');

  // The live card comes back under the same reply until the user confirms it.
  S.members = [{id: 'codex', label: 'Codex', avatar: ''}];
  const answers = [];
  const plan = {id: 'pending-team', member: 'codex', label: 'Codex', lane: '乙', reply_id: 17,
    team_plan: true, relay_items: [{ '编号': '检查', '成员': 'codex', '验收人': 'claude', '做什么': '查入口', '只读': true }]};
  api = async (url, body) => {
    if (url.includes('/api/do/build_answer')) { answers.push(body); return {ok: true}; }
    if (url.startsWith('/api/messages') && url.endsWith(encodeURIComponent(JSON.stringify('乙'))))
      return [{id: 17, member: 'codex', text: '已经列好团队分工'}];
    return [];
  };
  await loadThread();
  onEvent('build_request', plan);
  const planButton = () => $('thread').querySelector('[data-message-id="17"] [data-build="pending-team"] [data-yes]');
  check(planButton(), '新分工卡没有挂到原回复下面');
  await openLane('甲');
  check(!$('thread').querySelector('[data-build="pending-team"]'), '分工卡跟到了别的附栏');
  await openLane('乙');
  check(planButton(), '回乙栏后，待确认的分工卡没有恢复');
  planButton().click(); await tick();
  check(answers.length === 1 && answers[0].id === 'pending-team' && answers[0].accept, '恢复的卡片无法确认原分工');
  await openLane('甲'); await openLane('乙');
  check(!planButton(), '确认开工后的分工卡又重新变成待确认');

  // 8. 书写框里没发的字留在原来那条栏，不跟着切过去（user 2026-11-19 21:37）
  const store = {};
  api = async (url, body) => {
    if (url.includes('/api/do/draft')) {
      const k = body.lane ? body.space + '\n' + body.lane : body.space;
      if ('text' in body) store[k] = body.text;
      return {seq: 0, text: store[k] || ''};
    }
    return url.startsWith('/api/do/') ? never() : [];
  };
  document.querySelector('#spaces .space.current').click(); await tick();
  await openDraft('sC');
  $('input').value = '主栏写到一半'; editDraft();
  await openLane('乙'); await tick();
  check($('input').value === '', '切到乙栏，主栏写到一半的字被带过来了：' + $('input').value);
  check(store['sC'] === '主栏写到一半', '切栏时主栏写到一半的字没存下');
  $('input').value = '乙栏的草稿'; editDraft();
  document.querySelector('#spaces .space.current').click(); await tick();
  check($('input').value === '主栏写到一半', '回到主栏，原来写的字没回来：' + $('input').value);
  await openLane('乙'); await tick();
  check($('input').value === '乙栏的草稿' && store['sC\n乙'] === '乙栏的草稿', '回到乙栏，乙栏自己的草稿没回来');
  draftCache.clear(); document.querySelector('#spaces .space.current').click(); await tick();
  check($('input').value === '主栏写到一半', '没有缓存时，主栏的草稿没从软件读回');
  // 在附栏写完马上换新版本：最后那次保存也要记是哪条栏的，不能盖掉主栏（Codex review 2026-11-19 21:46）
  await openLane('乙'); await tick();
  $('input').value = '乙栏升级前刚写的'; editDraft();
  const draftOnly = api;
  api = async (url, body) => { if (url.includes('/api/do/upgrade')) throw new Error('测试里不真升级'); return draftOnly(url, body); };
  confirmBox = async () => true; upgrade = {ready: '9.9.9', version: '9.9.8'};
  await doUpgrade();
  check(store['sC'] === '主栏写到一半', '附栏里马上换新版本，主栏的草稿被盖掉了：' + store['sC']);
  check(store['sC\n乙'] === '乙栏升级前刚写的', '附栏里马上换新版本，乙栏最后写的字没存下');
  upgrade = null; api = draftOnly;

  // 9. 从 A 换到 B 还没回到页面，就去删 C：要等页面换好再删（Codex review 2026-11-23）
  const spaceRows = [{id: 'sA', name: 'A'}, {id: 'sB', name: 'B'}, {id: 'sC', name: 'C'}];
  const at = id => ({space: spaceRows.find(x => x.id === id), spaces: spaceRows, life: false, lanes: [], held_calls: [],
                     members: [], projects: [], modes: []});
  S = at('sA'); renderSide();
  const realTop = renderTop; renderTop = () => {};  // only the order is checked here, not the top bar
  const removed = [];
  let switched = null, stated = null;
  api = async (url, body) => {
    if (url.includes('/api/do/draft')) return {seq: 0, text: ''};
    if (url.includes('/api/do/space') && body.do === 'switch') {
      check(body.snapshot === false, '切换动作又要求计算完整状态');
      await new Promise(r => { switched = r; });
      return {space: at('sB').space};
    }
    if (url.includes('/api/do/space') && body.do === 'remove') { removed.push(body.id); return at('sB'); }
    if (url.startsWith('/api/state')) { await new Promise(r => { stated = r; }); return at('sB'); }
    return [];
  };
  confirmBox = async () => true;
  const moving = switchSpace('sB');
  await tick();
  await removeSpace(spaceRows[2]);
  check(!removed.length, '换空间还没回到页面就删了别的空间');
  switched(); await tick();
  check(stated, '换空间回来后页面没有再读一次状态');
  await removeSpace(spaceRows[2]);
  check(!removed.length, '页面还没拿到换好后的状态就删了别的空间');
  stated(); await moving; await tick();
  check(S.space.id === 'sB', '换空间后页面不在 B');
  // 确认框开着的时候又点了换空间：关掉框后也不能删
  confirmBox = async () => { switchSpace('sA'); await tick(); return true; };
  await removeSpace(spaceRows[2]);
  check(!removed.length, '确认框开着时换了空间，关框后照样删了');
  switched(); await tick(); stated(); await tick(); await tick();
  check(S.space.id === 'sB', '第二次换空间后页面状态不对');
  confirmBox = async () => true;
  const removing = removeSpace(spaceRows[2]);
  await tick(); stated(); await removing;
  check(removed.join() === 'sC', '页面换好以后删 C 没有发出去：' + removed.join());

  // A sidebar refresh during the switch's state read must not restore the old space.
  let answerSwitchState, answerOldState;
  api = async url => {
    if (url === '/api/state') {
      await new Promise(r => { answerSwitchState = r; });
      return at('sA');
    }
    if (url.startsWith('/api/state?')) {
      await new Promise(r => { answerOldState = r; });
      return at('sB');
    }
    if (url.includes('/api/do/draft')) return {seq: 0, text: ''};
    return [];
  };
  const backToA = switchSpace('sA');
  await tick();
  check(answerSwitchState && !spacePending && S.space.id === 'sB', '没有复现切回时的状态回读窗口');
  const background = refresh();
  answerSwitchState(); await backToA;
  answerOldState?.(); await background;
  check(S.space.id === 'sA', '切回 A 后被迟到的 B 状态覆盖');

  // 10. 后台先切到 B、拒绝再切 C。页面回读成功前不能删除，回读成功后历史也必须在 B。
  for (const failFirstRead of [true, false]) {
    S = at('sA'); renderSide(); removed.length = 0;
    $('drawer').hidden = false;
    let serverSpace = 'sA', answerB, retryState, lateHistory, failRead = failFirstRead;
    api = async (url, body) => {
      if (url.includes('/api/do/draft')) return {seq: 0, text: ''};
      if (url.includes('/api/do/space') && body.do === 'switch') {
        if (body.id === 'sC') throw new Error('B 还在工作');
        serverSpace = 'sB'; await new Promise(r => { answerB = r; }); return at(serverSpace);
      }
      if (url.includes('/api/do/space') && body.do === 'remove') { removed.push(body.id); return at(serverSpace); }
      if (url === '/api/state') {
        if (failRead) { failRead = false; throw new Error('状态暂时读不到'); }
        if (failFirstRead && S.space.id === 'sA' && !removed.length) await new Promise(r => { retryState = r; });
        return at(serverSpace);
      }
      if (url.includes('/api/messages?view=')) {
        const space = serverSpace;
        if (new URL(url, location.href).searchParams.get('space') !== space) throw new Error('空间状态已变化');
        if (space === 'sA' && url.includes('&before=')) await new Promise(r => { lateHistory = r; });
        return [{id: 1, member: null, text: space + ' 的历史'}];
      }
      return [];
    };
    await loadHistory(true);
    check($('histList').textContent.includes('sA 的历史'), '历史抽屉没显示 A 的测试记录');
    const older = loadHistory(false);
    const toB = switchSpace('sB');
    await switchSpace('sC');
    answerB(); await toB;
    if (failFirstRead) {
      check(S.space.id === 'sA', '模拟回读失败时页面应该还在 A');
      await loadHistory(true);
      check($('histList').textContent.includes('sA 的历史') && !$('histList').textContent.includes('sB 的历史'),
            '回读失败时重新点历史，读到了另一个空间');
      await removeSpace(spaceRows[2]);
      check(!removed.length, '回读失败后页面还在 A，却发出了删除 C 的请求');
      check(retryState, '删除被拦下后没有重试读取空间状态');
      retryState(); await tick();
    }
    check(document.querySelector('#spaces .space.current').title === 'B' && $('histList').textContent.includes('sB 的历史'),
          '回读后页面和历史没有一起换到 B');
    lateHistory(); await older;
    check(!$('histList').textContent.includes('sA 的历史'), 'A 的历史晚到，又出现在 B 的历史抽屉');
    await removeSpace(spaceRows[2]);
    check(removed.join() === 'sC', '确认同步到 B 后，删除 C 没有发出去');
  }
  S.lanes = []; laneLocal = []; renderLanes();
  check(!rows().length, '没有附栏时空间下面还挂着行');
  S.life = true; S.lanes = ['丙']; renderLanes();
  check(!rows().length, '生活区也挂出了附栏');

  // A failure in the gap between streams is replayed using the sending window's cursor.
  const work = {id: 'work', name: '工作区'}, life = {id: 'life', name: '生活区'};
  const state = (space, seq) => ({...S, space, spaces: [work, life], seq, life: space === life, lanes: [],
    members: [{id: 'codex', label: 'Codex', avatar: ''}]});
  let failedSend;
  api = async (url, body) => {
    if (url === '/api/do/send') failedSend = body;
    if (url === '/api/do/draft') return {text: body.space === work.id && body.lane === failedSend?.lane ? failedSend.draft.text : ''};
    return [];
  };
  window.EventSource = class {
    constructor(url) { this.query = new URL(url, location.href).searchParams; }
    close() {}
  };
  await showSpace(state(work, 40));
  listen();
  $('input').value = '工作里没发出去的字';
  await send();
  await showSpace(state(life, 42));
  check(eventStream.query.get('since') === '42' && eventStream.query.get('send_since') === '40',
        '换流拿新空间的序号跳过了原发送结果');
  check(failedSend.send_window && eventStream.query.get('send_window') === failedSend.send_window, '新事件流与发送不属于同一窗口');
  const receive = (seq, kind, data) => eventStream.onmessage({data: JSON.stringify({seq, kind, data})});
  $('input').value = '生活区的新草稿';
  receive(41, 'failed', {request_id: failedSend.request_id, event_space: work.id, recorded: false, text: '测试失败'});
  check($('toast').textContent.includes('「工作区」：这条消息没有发出去：测试失败'), '切换空间后没有提示原发送失败');
  check(!shown().includes('测试失败') && $('input').value === '生活区的新草稿', '失败提示或工作草稿串进了生活区');
  receive(43, 'failed', {request_id: 'already-recorded', event_space: work.id, recorded: true, text: '后续失败'});
  check($('toast').textContent.includes('消息已保存，后续处理出错：后续失败'), '消息确认后发生的失败没有提示');
  await showSpace(state(work, 44));
  check(eventStream.query.get('send_since') === '43', '已处理的发送失败还会被重放');
  check(shown().includes('这条消息没有发出去：测试失败') && $('input').value === failedSend.draft.text,
        '切回原空间没看到失败或草稿没有读回');
  $('input').value = '先回工作区再到的失败';
  await send();
  await showSpace(state(life, 45));
  await showSpace(state(work, 46));
  check(!shown().includes('测试失败'), '已经看到的失败提示在再次切换后重现');
  receive(47, 'failed', {request_id: failedSend.request_id, event_space: work.id, recorded: false, text: '迟到的失败'});
  check(shown().includes('迟到的失败') && $('input').value === failedSend.draft.text, '迟到的失败把已读回的草稿又加了一遍');
  const retriedText = failedSend.text;
  $('input').value = '另一条未发出的消息';
  await send();
  receive(48, 'failed', {request_id: failedSend.request_id, event_space: work.id, recorded: false, text: '另一条失败'});
  $('input').value = retriedText;
  await send();
  check(shown().includes('迟到的失败'), '重发尚未确认就去掉了失败提示');
  receive(49, 'user', {request_id: failedSend.request_id, event_space: work.id, lane: '', id: 81, text: retriedText});
  check(!shown().includes('迟到的失败') && shown().includes('另一条失败')
    && $('thread').querySelector('[data-message-id="81"]')?.textContent.includes(retriedText),
    '重发成功后没有准确清掉原失败气泡');

  // A failed send has one visible notice, with its draft and attachment ready to retry.
  const tabs = ['测试1', '测试2', '测试3'];
  S.lanes = tabs;
  const attachment = {id: 'unsent-image', name: 'pasted-image.png', kind: 'png'};
  pending = [attachment];
  $('input').value = '没有发出的截图说明';
  await send();
  receive(50, 'failed', {request_id: failedSend.request_id, event_space: work.id, recorded: false, text: 'Codex 正在忙'});
  check(shown().includes('Codex 正在忙'), '发送失败没有提示');
  check([...$('thread').querySelectorAll('.msg.user > div > .error')].some(el => el.textContent.includes('Codex 正在忙')),
    '失败提示没有留在气泡下方');
  for (const tab of tabs) {
    await openLane(tab);
    check(!shown().includes('Codex 正在忙'), '原栏的失败提示出现在 ' + tab);
    await openLane('');
    check(!shown().includes('Codex 正在忙') && !shown().includes('没有发出的截图说明'), '切回后重复显示失败气泡');
    check($('input').value === failedSend.draft.text, '切回后没有保留失败草稿');
  }
  check(pending.length === 1 && pending[0].id === attachment.id, '失败附件没有保留或被加回多次');
  pending = [];

  // Member activity can redraw the side while an invitation change is in flight, or after it is saved.
  const withGemini = (space, enabled) => ({...state(space, 48), joint_members: [],
    members: [{id: 'gemini', label: 'Gemini', avatar: '', ok: true, enabled, busy: false}]});
  S = withGemini(work, true); renderSide();
  const checkbox = () => $('members').querySelector('input');
  let change, reply;
  api = (url, body) => {
    check(url === '/api/do/enable', '成员勾选发错了操作');
    change = body;
    return new Promise((resolve, reject) => { reply = {resolve, reject}; });
  };
  checkbox().click();
  check(change.space === work.id && change.member === 'gemini' && change.on === false, '取消勾选的请求不对');
  markBusy('gemini', true);
  check(!checkbox().checked && checkbox().disabled, '保存前忙碌重绘把勾选盖回去了');
  reply.resolve({ok: true}); await tick();
  markBusy('gemini', false);
  check(!checkbox().checked && !checkbox().disabled && $('members').querySelector('.state-dot.off'), '保存后重绘把勾选或状态点盖回去了');
  pickDiscussion();
  check($('modal').hidden&&$('toast').textContent.includes('请先勾选可用的成员'), '讨论选人还用着旧勾选');

  checkbox().click();
  reply.resolve({ok: true}); await tick();
  check(checkbox().checked && !checkbox().disabled && $('members').querySelector('.state-dot.ok'), '重新勾选成功后没有更新状态');
  checkbox().click();
  reply.reject(new Error('模拟保存失败')); await tick();
  check(checkbox().checked && !checkbox().disabled && $('toast').textContent.includes('模拟保存失败'), '保存失败后没有恢复勾选并提示');
  checkbox().click();
  S = withGemini(life, true); renderSide();
  check(checkbox().checked && !checkbox().disabled, '工作区的待保存勾选串进了生活区');
  reply.resolve({ok: true}); await tick();
  check(checkbox().checked && S.members[0].enabled, '工作区的保存结果改到了生活区');
  const created = {id:'created', name:'新对话'};
  const createdState = {...state(created, 60), spaces:[work, life, created], creation:null};
  let messageReads = 0;
  api = async (url, body) => {
    if (url === '/api/do/space') {
      check(body.do === 'create_finish', '新对话发送了错误的操作');
      return createdState;
    }
    if (url.startsWith('/api/state')) return createdState;
    if (url.startsWith('/api/messages?limit=60')) { messageReads++; return []; }
    if (url.startsWith('/api/notices')) return [];
    return {text:'',seq:0};
  };
  await creationAction('finish');
  check(S.space.id === created.id && messageReads === 1, '新对话打开状态或聊天读取次数不对：' + S.space.id + '/' + messageReads);

  // Saves from 12-09 have 「新对话 N」 opened by the sidebar's own button (removed the same day): ordinary side threads.
  const firstConversation = '~test-first', secondConversation = '~test-second';
  let delayedTab, releaseMessages;
  let titles = {[firstConversation]: '新对话 1', [secondConversation]: '新对话 2'};
  const archive = {
    '': [{id: 100, text: '工作区主栏的内容'}],
    [firstConversation]: [{id: 101, text: '第一条新对话的内容'}],
    [secondConversation]: [],
  };
  api = async (url, body) => {
    if (url === '/api/do/rename_lane') return {lane_titles: titles = {...titles, [body.lane]: body.title}};
    if (url === '/api/do/close_lane') return {lanes: S.lanes.filter(n => n !== body.lane)};
    if (url === '/api/do/send') { failedSend = body; return {ok: true}; }
    if (url === '/api/do/draft' && body.space === created.id && body.lane === failedSend?.lane && !('text' in body))
      return {text: failedSend.draft.text, seq: failedSend.draft.seq};
    if (url.startsWith('/api/messages')) {
      const tab = JSON.parse(new URL(url, location.origin).searchParams.get('lane'));
      if (tab === delayedTab) await new Promise(resolve => { delayedTab = undefined; releaseMessages = resolve; });
      return archive[tab] || [];
    }
    if (url.startsWith('/api/notices')) return [];
    return {text:'', seq:0};
  };
  wire();
  await showSpace({...createdState, lanes: [firstConversation, secondConversation], lane_titles: titles, welcome: null});
  await loadThread();
  check(!$('newConversation') && $('newSpace'), '左上角的「+ 新对话」还在');
  check(lane === '' && shown().includes('工作区主栏的内容'), '旧存档没有先打开主栏');
  const getRow = title => Array.from($('spaces').querySelectorAll('.lane-row')).find(b => b.querySelector('.lane-name').textContent === title);
  check(['新对话 1', '新对话 2'].every(t => getRow(t)?.querySelector('.lane-close') && getRow(t).querySelector('.lane-rename')),
    '旧的新对话没有当成附栏，或缺改名、关闭');
  $('input').value = '旧草稿'; editDraft();
  await getRow('新对话 1').onclick();
  check(lane === firstConversation && shown().includes('第一条新对话的内容') && !shown().includes('工作区主栏的内容') && !$('input').value,
    '切到旧的新对话时原话或草稿串了');
  await openLane('');
  check(shown().includes('工作区主栏的内容') && $('input').value === '旧草稿', '切回主栏没有拿回原话和草稿');
  ask = async () => '星图'; await renameLane(firstConversation);
  check(getRow('星图') && !getRow('新对话 1') && titles[firstConversation] === '星图', '旧的新对话改名不生效');

  await openLane(secondConversation);
  const installCard = {id: 'earlier-addon', lane: firstConversation, original: 101, files: ['技能.zip'], look: []};
  onEvent('addon_install_card', installCard);
  check(!$('thread').querySelector('[data-addon-install]') && laneNews.has(firstConversation), '安装确认卡串进了另一条附栏或没提醒');
  await openLane(firstConversation);
  check($('thread').querySelector('[data-addon-install="earlier-addon"]'), '安装确认卡没在来源附栏恢复');
  await openLane(secondConversation);
  onEvent('addon_install_done', {id: 'earlier-addon', approved: false});
  await openLane(firstConversation);
  check(!$('thread').querySelector('[data-addon-install]'), '在别的附栏收到取消安装，切回来源附栏后确认卡又出现了');

  const sendFrom = async (tab, text) => {
    await openLane(tab);
    await tick();
    $('input').value = text;
    await send();
    check(failedSend.lane === tab && sending.has(failedSend.request_id), '发送没有保留来源附栏');
    return {lane: tab, event_space: created.id, request_id: failedSend.request_id};
  };
  const awayFailure = (event, text, title, recorded = true) => {
    onEvent('failed', {...event, text, recorded});
    check(!shown().includes(text) && !$('toast').hidden && $('toast').textContent.includes(`「${title}」`)
      && $('toast').textContent.includes(text), '迟到的失败串入当前附栏或缺少来源提示：' + text);
  };
  for (const [from, to, title] of [['', firstConversation, created.name], [firstConversation, '', '星图']]) {
    const event = await sendFrom(from, '已保存的发送');
    onEvent('user', {...event, id: from ? 103 : 102, text: '已保存的发送'});
    check(!sending.has(event.request_id), '保存事件后仍留着发送条目');
    await openLane(to);
    awayFailure(event, '保存后迟到的失败' + title, title);
  }
  awayFailure({lane:firstConversation, event_space:created.id, request_id:'no-entry'}, '无发送条目的未保存失败', '星图', false);
  const returning = await sendFrom(firstConversation, '迅速切回的发送');
  delayedTab = secondConversation;
  const away = openLane(secondConversation);
  await tick();
  check(releaseMessages && lane === secondConversation, '没有模拟到切换中的聊天读取');
  await openLane(firstConversation);
  onEvent('failed', {...returning, recorded:true, text:'切回后的记录失败'});
  releaseMessages(); await away;
  check(shown().includes('切回后的记录失败') && !sending.has(returning.request_id), '切回发送附栏后没有显示失败并清除发送条目');

  const unsaved = await sendFrom(firstConversation, '附栏未保存的字');
  await openLane(''); await tick();
  const currentDraft = $('input').value;
  awayFailure(unsaved, '保存前迟到的失败', '星图', false);
  check($('input').value === currentDraft, '发送失败把字放进了主栏');
  await openLane(firstConversation); await tick();
  check(shown().includes('保存前迟到的失败') && $('input').value === failedSend.draft.text, '切回附栏没有取回失败气泡和字');

  onEvent('failed', {event_space: created.id, request_id:'legacy', recorded:true, text:'没有附栏来源的旧事件'});
  check(!shown().includes('没有附栏来源的旧事件') && $('toast').textContent.includes('没有附栏来源的旧事件'), '旧事件丢失或被归进当前附栏');
  const old = await sendFrom(firstConversation, '有发送条目的旧事件');
  await openLane('');
  delete old.lane;
  awayFailure(old, '可从发送条目识别来源', '星图');
  onEvent('failed', {event_space: created.id, text:'同空间画图失败'});
  check(shown().includes('同空间画图失败'), '绘图失败提示受发送来源规则影响');
  const oldCrossSpace = await sendFrom('', '切空间之前的旧事件');

  confirmBox = async () => true;
  await closeLane(secondConversation);
  check(!getRow('新对话 2') && getRow('星图') && !S.lanes.includes(secondConversation), '关掉旧的新对话没生效');
  await showSpace({...state(life, 61), spaces:[work, life, created]});
  awayFailure({lane:firstConversation, event_space:created.id, request_id:'away-recorded'}, '跨空间的附栏失败', created.name);
  awayFailure({request_id:oldCrossSpace.request_id}, '缺空间和附栏的旧事件', created.name);
  check(!$('spaces').querySelector('.lane-row'), '陪伴区显示了工作区的附栏');

  // 0.1.280 also let a side thread of the user's be called 「新对话 1」: the old one shows 「新对话 1（旧）」
  // (lanes._old_titles), and typing either name at the space's + opens that one.
  await showSpace({...createdState, lanes: ['新对话 1', firstConversation], lane_titles: {[firstConversation]: '新对话 1（旧）'}, welcome: null});
  check(getRow('新对话 1') && getRow('新对话 1（旧）'), '同名的普通附栏和旧的新对话分不出来');
  for (const [typed, tab] of [['新对话 1', '新对话 1'], ['新对话 1（旧）', firstConversation], ['新对话 1', '新对话 1']]) {
    ask = async () => typed; await newLane();
    check(lane === tab, `从 + 输入「${typed}」打开的不是对应的附栏：${lane}`);
  }
  // The user's 「新对话 1」 of 0.1.280 may hold only a draft, nothing said: reopened, it is in no list but the drafts.
  // The software counts its name as taken (web.occupied_lane_names), so the old one still shows 「新对话 1（旧）」 and typing
  // each name opens its own tab with its own draft (Codex review 2026-12-09).
  const drafts = {'新对话 1': '普通附栏只存了草稿', [firstConversation]: '旧的新对话的草稿'};
  api = async (url, body) => {
    if (url === '/api/do/draft' && body.space === created.id) {
      if ('text' in body) drafts[body.lane] = body.text;
      return {text: drafts[body.lane] || '', seq: 1};
    }
    if (url.startsWith('/api/state')) {
      const query = new URL(url, location.origin).searchParams;
      const open = query.get('tabs_space') === created.id && query.getAll('open_lane').includes('新对话 1');
      const oldTitle = open || drafts['新对话 1'] ? '新对话 1（旧）' : '新对话 1';
      return {...createdState, lanes: [firstConversation], lane_titles: {[firstConversation]: oldTitle}, welcome: null};
    }
    if (url.startsWith('/api/messages')) return [];
    if (url.startsWith('/api/notices')) return [];
    return {text:'', seq:0};
  };
  await openLane(''); laneLocal = []; draftCache.clear();
  await showSpace({...createdState, lanes: [firstConversation], lane_titles: {[firstConversation]: '新对话 1（旧）'}, welcome: null});
  check(!getRow('新对话 1') && getRow('新对话 1（旧）'), '只存草稿的附栏重开后的侧栏不对');
  for (const [typed, tab] of [['新对话 1', '新对话 1'], ['新对话 1（旧）', firstConversation], ['新对话 1', '新对话 1']]) {
    ask = async () => typed; await newLane(); await tick();
    check(lane === tab && $('input').value === drafts[tab], `从 + 输入「${typed}」没打开对应附栏或没读回它的草稿：${lane}/${$('input').value}`);
  }
  $('input').value = '';
  editDraft(); saveDraft();
  check(drafts['新对话 1'] === '', '普通附栏的草稿没保存为空');
  await refresh();
  check(getRow('新对话 1') && getRow('新对话 1（旧）'), '清空草稿刷新后，两条仍开着的附栏又重名了');
  ask = async () => '新对话 1（旧）'; await newLane(); await tick();
  check(lane === firstConversation && $('input').value === drafts[firstConversation], '刷新后从 + 打不开旧附栏');
  ask = async () => '新对话 1'; await newLane(); await tick();
  check(lane === '新对话 1' && $('input').value === '', '刷新后从 + 打不开清过草稿的普通附栏');
  await closeLane('新对话 1');
  check(getRow('新对话 1') && !getRow('新对话 1（旧）'), '关掉空的普通附栏后，旧附栏没有恢复原名');
  ask = async () => '新对话 1'; await newLane(); await tick();
  check(lane === firstConversation && $('input').value === drafts[firstConversation], '关掉空附栏后，从 + 没按原名打开旧附栏');
  renderTop = realTop;
  return {ok: true, checks};
};
window.laneCheck().catch(e => ({ok: false, error: e.stack}))
  .then(async result => { await realFetch('/result', {method: 'POST', body: JSON.stringify(result)}); });
</script>
'''


if __name__ == '__main__':
    unittest.main()
