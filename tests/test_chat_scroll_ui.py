"""New messages must not pull you away from what you are reading (user 2026-11-19).

Runs the production styles, the production app.js renderers and the real reading.js in a
headless Edge window, with a synthetic thread, and checks where the scrollbar actually is.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'


def prepare(root):
    """Production files, production page markup; only the service startup is cut off."""
    for name in ('style.css', 'files.js', 'reading.js', 'brands.js'):
        (root / name).write_bytes((SOURCE / name).read_bytes())
    app, marker, _ = (SOURCE / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
    if not marker:
        raise AssertionError('Window startup marker changed')
    (root / 'app.js').write_text(app, encoding='utf-8')
    page = (SOURCE / 'index.html').read_text(encoding='utf-8')
    if '<script src="reading.js"></script>' not in page:
        raise AssertionError('index.html no longer loads reading.js')
    page = page.replace('<script src="progress.js"></script>',
                        '<script>window.ProgressUI = {route: () => false, reset(){}, setState(){}, '
                        'context(){}, renderLaneWorkers(){}, timing: () => \'\', focus(){}, note(){}};</script>')
    page = page.replace('<script src="reading.js"></script>', '<script src="reading.js"></script>' + SCRIPT, 1)
    (root / 'index.html').write_text(page, encoding='utf-8')


class ChatScrollTests(unittest.TestCase):
    def test_reading_a_long_reply_is_never_pulled_to_the_bottom(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行滚动检查')
        import tempfile
        with tempfile.TemporaryDirectory(prefix='leswi-chat-scroll-') as folder:
            root = pathlib.Path(folder)
            prepare(root)
            finished, results = threading.Event(), []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    if self.path != '/result':
                        self.send_error(404)
                        return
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
                        self.assertTrue(finished.wait(60), '滚动检查未回传结果')
                        self.assertEqual(len(results), 1, results)
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 20, results)
                        print('CHAT_SCROLL_OK:', results[0]['checks'], 'browser assertions')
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
const frame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
const realFetch = window.fetch.bind(window);
const msg = text => { const d = document.createElement('div'); d.className = 'msg ai'; d.style.minHeight = '140px'; d.textContent = text; return d; };
const bottom = () => { const s = $('scroller'); return s.scrollHeight - s.scrollTop - s.clientHeight; };
window.scrollCheck = async function () {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  const pill = () => document.getElementById('newBelow');
  const say = () => pill() && pill().querySelector('button');

  for (let i = 0; i < 24; i++) $('thread').appendChild(msg('第 ' + (i + 1) + ' 条旧消息'));
  toBottom(); await frame();
  check(bottom() <= 1, '初次渲染没有停在底部');

  // 用户往上滚，离开最下面
  $('scroller').scrollTop = 0; await frame();
  check(Reading.follow() === false, '滚到顶部还认为在跟随');
  // 没新消息但翻得远了：只给一个圆的向下箭头，不写字，点一下回到最下面（用户 11-19 11:22）
  check(!pill().hidden && say().textContent.trim() === '', '翻到上面没出回到底部的箭头，或带了字：' + say().textContent);
  check(say().classList.contains('round'), '回到底部的按钮不是圆的');
  check(getComputedStyle(say(), '::before').content.includes('↓'), '回到底部的按钮没有向下箭头');
  const round = say().getBoundingClientRect();
  check(Math.abs(round.width - round.height) <= 1, '回到底部的按钮不是正圆：' + round.width + 'x' + round.height);
  check(say().title === '回到最下面', '悬停没说「回到最下面」');
  say().click(); await frame();
  check(bottom() <= 1 && pill().hidden && Reading.follow(), '点了圆箭头没回到最下面');

  // 关键：只往上滚 60 像素（旧代码 120 像素以内都算“在底部”，会把人拽下去）
  $('scroller').scrollTop = $('scroller').scrollHeight - $('scroller').clientHeight - 60; await frame();
  check(Reading.follow() === false, '离底部 60 像素还算在跟随');
  check(pill().hidden, '只往上翻一点就冒出回到底部的箭头');
  const kept = $('scroller').scrollTop;
  add(msg('新来的第 1 条')); await frame();
  check($('scroller').scrollTop === kept, '读着的时候被拽到底部了');
  check(Reading.unread() === 1, '新消息没有记成 1 条未读');
  check(!pill().hidden && say().textContent.trim() === '1 条新消息', '输入框上方不是「1 条新消息」：' + say().textContent);
  check(!say().classList.contains('round'), '有新消息时还是圆箭头，没写条数');
  check(getComputedStyle(say(), '::before').content.includes('↓'), '提示前面没有向下的箭头');
  check(!say().textContent.includes('下面'), '文案还留着「下面还有」这类解释');
  const r = say().getBoundingClientRect(), wrap = $('composerWrap').getBoundingClientRect();
  check(r.bottom <= wrap.top + 12 && r.top > 0, '提示没有贴在聊天框上方');
  check(r.width <= innerWidth, '提示比屏幕还宽');

  add(msg('新来的第 2 条')); add(msg('新来的第 3 条')); await frame();
  check(Reading.unread() === 3, '连着来三条没有累加成 3');
  check(say().textContent.trim() === '3 条新消息', '文案没有跟着变：' + say().textContent);

  // 元素内容更新（流式回复、状态变化）不该再算一条新的
  $('thread').lastElementChild.textContent = '同一条消息继续写完了'; await frame();
  check(Reading.unread() === 3, '同一条消息更新内容被又算了一条');

  // 还在写的不算一条（用户 2026-11-19 10:55）：成员打字时冒出来的是草稿气泡，写完才计
  showPartial({member: 'claude', text: '我先看一下代码'}); await frame();
  const draft = $('thread').lastElementChild;
  check(draft.classList.contains('writing'), '正在写的消息没有标成 writing');
  check(Reading.unread() === 3, '刚开始写的字就被算成一条未读');
  showPartial({member: 'claude', text: '我先看一下代码，再动手改这三处'}); await frame();
  check(Reading.unread() === 3, '同一段继续往里写字，未读又涨了');
  draft.replaceWith(msg('写完了：改了三处')); await frame();   // 真实回复也是把草稿换成正消息
  check(Reading.unread() === 4, '写完之后没有算成一条未读');
  check(say().textContent.trim() === '4 条新消息', '写完后的条数不对：' + say().textContent);

  // 写到一半被停掉（草稿直接扔掉）也不算一条
  showPartial({member: 'gpt', text: '我也说两句'}); await frame();
  const stopped = $('thread').lastElementChild;
  check(Reading.unread() === 4, '第二个人刚开始写就算了未读');
  dropPartial('gpt'); await frame();
  check(!stopped.isConnected && Reading.unread() === 4, '没写完就被停掉的那条不该算未读');

  // 点提示才下去，并清零
  say().click(); await frame();
  check(bottom() <= 1, '点了提示没有回到最下面');
  check(Reading.unread() === 0 && pill().hidden, '回到最下面以后未读没有清掉');

  // 本来就在底部时，新消息照旧跟着走
  add(msg('第 4 条')); await frame();
  check(bottom() <= 1, '在底部时新消息没有跟下去');
  check(pill().hidden, '在底部还弹未读提示');

  // 自己滚回底部也算读过了
  $('scroller').scrollTop = 0; await frame();
  add(msg('第 5 条')); add(msg('第 6 条')); await frame();
  check(Reading.unread() === 2, '两条未读没有记成 2');
  $('scroller').scrollTop = $('scroller').scrollHeight; await frame();
  check(Reading.unread() === 0 && pill().hidden, '自己滚到底以后未读没有清掉');

  // 换空间／重开软件会清空重铺，这时必须跟到底，不能停在顶上
  $('scroller').scrollTop = 0; await frame();
  $('thread').innerHTML = ''; await frame();
  for (let i = 0; i < 6; i++) $('thread').appendChild(msg('新空间的第 ' + (i + 1) + ' 条'));
  toBottom(); await frame();
  check(bottom() <= 1 && pill().hidden, '换空间重铺以后没停到底部');

  // 从旧位置重铺（清空时 scrollTop 已经不在了）也要回到跟随
  $('scroller').scrollTop = 0; await frame();
  check(Reading.follow() === false, '重铺前没进入阅读状态');
  $('thread').innerHTML = ''; await frame();
  check(Reading.follow() === true, '清空重铺后没有回到跟随');

  // 提示在窄屏也不漏到框外
  add(msg('第 7 条')); say().click(); await frame();
  document.getElementById('main').style.width = '360px'; await frame();
  $('scroller').scrollTop = 0; await frame();
  add(msg('第 8 条')); add(msg('第 9 条')); await frame();
  const n = say().getBoundingClientRect();
  check(n.left >= 0 && n.right <= innerWidth, '窄屏上提示溢出屏幕');
  say().click(); await frame();
  check(pill().hidden, '窄屏上点了提示没消失');

  // 跟着的时候内容晚到变高（图片载完）也停在底部（用户 11-19 21:37：从附栏切回来停在上面一截）
  document.getElementById('main').style.width = ''; await frame();
  $('thread').innerHTML = ''; await frame();
  for (let i = 0; i < 12; i++) $('thread').appendChild(msg('主栏第 ' + (i + 1) + ' 条'));
  toBottom(); await frame();
  $('thread').lastElementChild.style.minHeight = '600px'; await frame(); await frame();
  check(bottom() <= 1 && Reading.follow(), '内容晚到撑高以后没停在底部：' + bottom());
  // 往上翻着读的时候内容变高，不能把人拽下去
  $('scroller').scrollTop = 0; await frame();
  $('thread').firstElementChild.style.minHeight = '500px'; await frame(); await frame();
  check($('scroller').scrollTop === 0 && !Reading.follow(), '读着的时候内容变高被拽到底部了');
  // A real viewport resize, not just a change to the width of a child element.
  const pane = document.createElement('iframe');
  pane.style.cssText = 'position:fixed;inset:0;width:1040px;height:780px';
  const loaded = new Promise(resolve => pane.onload = resolve);
  pane.src = '/?resize'; document.body.append(pane); await loaded;
  const w = pane.contentWindow, t = w.document.getElementById('thread');
  const scroll = w.document.getElementById('scroller');
  const visibility = el => w.getComputedStyle(el.querySelector('.md')).contentVisibility;
  for (let i = 0; i < 24; i++) {
    if (i === 2) w.showPartial({member: 'gpt', text: '还在写'});
    t.append(w.messageBody({member: 'claude', text: '## 第 ' + i + ' 条\n\n' + '窗口改变宽度时文字需要换行。'.repeat(22)}, false));
  }
  w.Reading.jump(); await frame();
  const resize = width => new Promise(resolve => {
    w.addEventListener('resize', () => resolve(visibility(t.firstElementChild)), {once: true});
    pane.style.width = width + 'px';
  });
  check(await resize(840) === 'auto', '缩放时没有延后旧回复排版');
  check(visibility(t.lastElementChild) === 'visible', '最近的回复被延后排版');
  w.showPartial({member: 'gpt', text: '还在写，继续显示'});
  const live = t.querySelector('.writing');
  check(visibility(live) === 'visible' && live.textContent.includes('继续显示'), '缩放时草稿没有正常更新');
  await frame();
  check(w.Reading.atBottom() && w.Reading.follow(), '缩小窗口后没有跟在底部');
  await resize(1020); await new Promise(r => setTimeout(r, 220)); await frame();
  check(visibility(t.firstElementChild) === 'visible', '停止缩放后没有恢复完整排版');
  check(w.Reading.atBottom() && w.Reading.follow(), '恢复完整排版后丢失了跟随');
  scroll.scrollTop = 0; await frame();
  check(await resize(870) === 'visible', '上翻阅读时不应延后排版');
  await frame();
  check(scroll.scrollTop === 0 && !w.Reading.follow(), '阅读时缩放被拉回了底部');
  pane.remove();
  return {ok: true, checks};
};
if (window === top) window.scrollCheck().catch(e => ({ok: false, error: e.stack}))
  .then(async result => { await realFetch('/result', {method: 'POST', body: JSON.stringify(result)}); });
</script>
'''


if __name__ == '__main__':
    unittest.main()
