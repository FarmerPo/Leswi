"""What the window says while members work (2026-11-02): an API member changing files tells which file it reads or
writes (DeepSeek was stopped as hung while it was changing seven files), never a command's text."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet.members import APIMember
from memorynet.web import find_edge
from tests.edge_flags import HEADLESS


def branch_functions(source):
    """doUpgrade decides what a click does with upgradeBranch, which reads blocksPublish (DeepSeek 2026-11-13: one
    order for the button and the click). Both are pure and sit above doUpgrade in app.js, so the real ones are taken
    along instead of stubs: a test page cut from doUpgrade alone stopped at "upgradeBranch is not defined"."""
    return (source[source.index('function upgradeBranch('):source.index('function renderUpgrade(')]
            + source[source.index('function blocksPublish('):source.index('function blockedWhy(')])


class UpgradeDraftTests(unittest.TestCase):
    def test_old_window_closes_once_only_after_upgrade_and_backend_disconnect(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        functions = source[source.index('async function doUpgrade()'):source.index('// A member\'s change round stopped')]
        script = branch_functions(source) + '''
        const calls = [], notices = [], intervals = [], timeouts = [];
        let upgrade = {ready: '2', version: '1'}, draftSpace = '', draftDirty = false;
        let disconnected = false, rejectUpgrade = false, closed = 0, cleared = 0;
        const button = {}, $ = () => button;
        const confirmBox = async () => true, renderUpgrade = () => {}, toast = () => {}, checkUpgrade = () => {};
        const note = text => notices.push(text);
        const setInterval = (fn, ms) => { intervals.push({fn, ms}); return 7; };
        const clearInterval = id => { if (id !== 7) throw Error('错误的定时器'); cleared++; };
        const setTimeout = (fn, ms) => { timeouts.push({fn, ms}); };
        window.close = () => { closed++; };  // keep this test page open, as a browser refusing close would
        const act = async name => {
          calls.push(name);
          if (name === 'upgrade' && rejectUpgrade) throw Error('升级失败');
          if (name === 'ping' && disconnected) throw Error('后台已退出');
        };
        ''' + functions + '''
        (async () => {
          rejectUpgrade = true;
          await doUpgrade();
          if (intervals.length || closed) throw Error('升级失败仍然开始关窗');
          rejectUpgrade = false;
          await doUpgrade();
          if (intervals.length !== 1 || intervals[0].ms !== 1000 || !button.disabled)
            throw Error('升级后没有每秒检查后台或禁用发送');
          intervals[0].fn(); await Promise.resolve(); await Promise.resolve();
          if (closed || cleared || timeouts.length) throw Error('后台仍在就关窗');
          disconnected = true;
          intervals[0].fn(); await Promise.resolve(); await Promise.resolve();
          if (closed !== 1 || cleared !== 1 || timeouts.length !== 1 || timeouts[0].ms !== 1500)
            throw Error('断开后没有关窗、停止检查或安排备用提示');
          closeOldWindow();
          if (closed !== 1 || timeouts.length !== 1) throw Error('重复关窗');
          timeouts[0].fn();
          if (!notices.at(-1).includes('这个旧窗口可以关掉')) throw Error('没有备用提示');
          if (calls.join() !== 'upgrade,upgrade,ping,ping') throw Error('错误的升级顺序');
          document.body.textContent = 'UPGRADE_CLOSE_OK';
        })().catch(e => { document.body.textContent = 'FAILED: ' + e.message; });
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-window-close-') as folder:
            root = pathlib.Path(folder)
            page = root / 'check.html'
            page.write_text('<meta charset="utf-8"><body><script>' + script + '</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=1000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>UPGRADE_CLOSE_OK</body>', result.stdout, result.stdout[-1000:])

    def test_upgrade_waits_for_the_draft_and_does_not_restart_if_saving_fails(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        upgrade_function = source[source.index('async function doUpgrade()'):source.index('function closeOldWindow(')]
        script = branch_functions(source) + '''
        const calls = [], input = {value: '刚输入的草稿'}, button = {};
        let upgrade = {ready: '2', version: '1'}, draftSpace = 'work', draftLane = 'aside', draftDirty = true, releaseSave;
        let draftTimer = null;
        const draftCache = new Map(), draftKey = (space, tab) => tab ? space + '\\n' + tab : space;
        const $ = id => id === 'input' ? input : button;
        const confirmBox = async () => true, nextDraftSeq = () => 1;
        const renderUpgrade = () => {}, note = () => {}, toast = () => {}, checkUpgrade = () => {};
        const setInterval = () => 0;
        let act = async (name, body) => {
          calls.push(name);
          if (name === 'draft') {
            if (body.text !== input.value || body.space !== 'work' || body.lane !== 'aside') throw Error('错误的草稿');
            await new Promise(resolve => { releaseSave = resolve; });
          }
        };
        ''' + upgrade_function + '''
        (async () => {
          const running = doUpgrade();
          await Promise.resolve(); await Promise.resolve();
          if (calls.join() !== 'draft') throw Error('保存前已经升级');
          releaseSave(); await running;
          if (calls.join() !== 'draft,upgrade') throw Error('保存后没有升级');
          calls.length = 0;
          // A successful upgrade marks this window as upgrading; since 2026-11-13 (upgradeBranch) a second click then
          // does nothing. The saving-fails case starts again from a version that is ready.
          if (draftDirty) throw Error('保存后仍标着没存的字');
          upgrade = {ready: '2', version: '1'}; draftDirty = true;
          act = async name => { calls.push(name); throw Error('保存失败'); };
          await doUpgrade();
          if (calls.join() !== 'draft') throw Error('保存失败仍然升级');
          document.body.textContent = 'UPGRADE_DRAFT_OK';
        })().catch(e => { document.body.textContent = 'FAILED: ' + e.message; });
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-window-check-') as folder:
            root = pathlib.Path(folder)
            page = root / 'check.html'
            page.write_text('<meta charset="utf-8"><body><script>new Function(' +
                            json.dumps(source).replace('</', '<\\/') + ');' + script + '</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=1000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertTrue('<body>UPGRADE_DRAFT_OK</body>' in result.stdout, result.stdout[-1000:])


class WindowAttentionTests(unittest.TestCase):
    """The Edge app icon cannot show favicon dots; use native attention and browser notifications instead."""
    def test_the_publish_button_no_longer_talks_about_a_background_suite(self):
        # (11-15: the background pre-run full suite was removed; its states must not linger on the button.)
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        for gone in ('后台全套', '等成员都停下来再测', '全套通过但不能复用', 'u.background'):
            self.assertNotIn(gone, source)
        self.assertIn('发布时跑一遍测试（不含院子页面）', source)

    def test_background_attention_and_permission_invitation_stay_out_of_chat(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        root_dir = pathlib.Path(__file__).resolve().parents[1]
        source = (root_dir / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        functions = (source[source.index('let attentionPrefs ='):source.index('function listen()')]
                     + source[source.index('const lifeHidden ='):source.index('async function hideLife()')])
        script = r'''
        let focused = true, backendAway = true, backendPopup = true, backendSound = true;
        document.hasFocus = () => focused;
        Object.defineProperty(document, 'hidden', {get: () => false});
        const calls = [], popups = [], S = {life: false, spaces: [{id: 'life', life: true}]};
        const $ = id => document.getElementById(id), label = m => m, toast = text => {throw Error(text);};
        const ProgressUI = {route: el => { $('progressWaiting').appendChild(el); return true; }, fetchProgress() {}};
        const act = async (name, data) => {
          calls.push({name, data});
          return {away: backendAway, popup: backendPopup, sound: backendSound};
        };
        class FakeNotification {
          static permission = 'default';
          static async requestPermission() { this.permission = 'granted'; return this.permission; }
          constructor(title, options) { this.title = title; this.options = options; this.closed = false; popups.push(this); }
          close() { this.closed = true; }
        }
        Object.defineProperty(window, 'Notification', {value: FakeNotification});
        ''' + functions + r'''
        const ok = (condition, text) => { if (!condition) throw Error(text); };
        const flush = async () => { clearTimeout(attentionTimer); await flushAttention(); };
        (async () => {
          inviteAttention(); inviteAttention();
          ok($('progressWaiting').querySelectorAll('#attentionInvite').length === 1, '授权邀请没有进等你处理或重复出现');
          ok(!$('thread').children.length, '授权邀请留在聊天里');
          ok($('allowAttention').onclick === allowAttention, '授权不是用户点击触发');
          $('laterAttention').click();
          ok(!$('attentionInvite'), '暂不按钮没有移除邀请');
          S.life = true; inviteAttention();
          ok(!$('attentionInvite') && !$('thread').children.length, '生活网的邀请进入聊天');
          S.life = false; inviteAttention(); await allowAttention();
          ok(Notification.permission === 'granted' && !$('attentionInvite'), '授权成功后邀请没有消失');
          attentionEvent('reply', {member:'codex'}); await flush();
          ok(!calls.length && !popups.length, '前台也触发了提醒');
          focused = false;
          attentionEvent('reply', {member:'claude', label:'Claude', avatar:'/api/avatar/claude'}); attentionEvent('free', {member:'claude'});
          await flush();
          ok(calls.length === 1 && calls[0].name === 'attention' && !calls[0].data.notice, '回复和结束没有合并为一次网页弹窗和原生闪烁提醒');
          ok(popups.length === 1 && popups[0].title === 'Claude 回复了' && popups[0].options.body === '打开 Leswi'
            && popups[0].options.icon.endsWith('/api/avatar/claude') && popups[0].options.silent === false, '系统弹窗标题、正文、头像或声音不对');
          lookedBack(); ok(!popups[0].closed && calls.length === 1, '仍在后台就停止了提醒');
          focused = true; window.dispatchEvent(new Event('focus'));
          ok(popups[0].closed && calls.at(-1).data.mode === 'seen', '回到窗口没有停止闪烁和弹窗');
          focused = false; attentionPrefs.popup = false;
          attentionEvent('build_request', {id:1}); await flush();
          ok(calls.at(-1).name === 'attention' && popups.length === 1, '关闭弹窗连带关闭了原生提醒');
          attentionPrefs.popup = true; backendPopup = false;
          attentionEvent('switch_request', {id:2}); await flush();
          ok(popups.length === 1, '后端关闭弹窗仍然显示');
          backendPopup = true; backendAway = false;
          attentionEvent('skill_request', {id:3}); await flush();
          ok(popups.length === 1, '原生窗口在前台仍然显示弹窗');
          backendAway = true;
          attentionEvent('release_done', {ok:false}); await flush();
          ok(popups.at(-1).options.body.includes('发布失败'), '发布失败没有提醒');
          attentionEvent('release_done', {ok:true, version:'test'}); await flush();
          ok(popups.at(-1).options.body.includes('test'), '发布成功没有提醒');
          observeAttentionProgress({executions:[{id:1, member:'codex', metadata:{stalled:{'第几次':1}}}]});
          observeAttentionProgress({executions:[{id:1, member:'codex', metadata:{stalled:{'第几次':2}}}]});
          await flush();
          ok(popups.at(-1).options.body.includes('已卡住 2 次'), '反复卡住没有提醒');
          attentionEvent('call_held', {id:4}); focused = true; await flush();
          const count = calls.length;
          ok(!attentionPending.size, '回来后待发提醒没有清理');
          attentionEvent('release_done', {ok:false}); await flush();
          ok(calls.length === count, '回来后继续触发原生提醒');
          focused = false;
          const oldNow = Date.now;
          let time = oldNow();
          Date.now = () => time;
          const round = {member:'claude', scope:'work', execution:'one'};
          attentionEvent('build_done', round); await flush();
          ok(calls.length === count, '仍在等待本轮回复时提前提醒已结束');
          attentionEvent('reply', {...round, id:100}); await flush();
          ok(calls.length === count + 1 && popups.at(-1).title === 'claude 回复了', '本轮回复没有提示');
          time += 4500;
          attentionEvent('free', round); await flush();
          ok(calls.length === count + 1, '同一轮相隔超过两秒又弹窗了');
          attentionEvent('reply', {...round, execution:'two', id:101}); await flush();
          ok(calls.length === count + 2, '同一成员紧接的独立回复被吞了');
          attentionEvent('error', {...round, execution:'three'}); await flush();
          attentionEvent('free', {...round, execution:'three'}); await flush();
          ok(calls.length === count + 3, '失败后又弹了结束提示');
          backendSound = false;
          const relativeAvatar = '/api/avatar/imported-persona-test?v=3';
          attentionEvent('reply', {member:'imported-persona-test', label:'小岚', avatar:relativeAvatar, scope:'life', id:102});
          await flush();
          ok(popups.at(-1).title === '小岚 回复了' && popups.at(-1).options.icon.endsWith(relativeAvatar)
            && popups.at(-1).options.body === '打开 Leswi' && popups.at(-1).options.silent === true, '其他空间的导入角色通知内容或静音不对');
          time += 4500;
          attentionEvent('reply', {member:'imported-persona-test', scope:'life', id:102}); await flush();
          ok(calls.length === count + 4, '同一条分条的陪伴回复重复弹窗了');
          Date.now = oldNow;
          Notification.permission = 'default';
          Object.defineProperty(window.chrome, 'webview', {value: {}, configurable: true});
          attentionEvent('reply', {member:'codex', id:103}); await flush();
          ok(!calls.at(-1).data.notice, 'WebView2 未授权时还在发送托盘弹窗');
          delete window.chrome.webview;
          attentionEvent('reply', {member:'codex', id:104}); await flush();
          ok(!!calls.at(-1).data.notice, '外部浏览器失去了托盘兜底');
          document.body.textContent = 'WINDOW_ATTENTION_OK';
        })().catch(e => { document.body.textContent = 'FAILED: ' + e.message; });
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-window-attention-') as folder:
            root = pathlib.Path(folder)
            page = root / 'check.html'
            page.write_text('<meta charset="utf-8"><body><div id="thread"></div><div id="progressWaiting"></div>'
                            '<script>' + script + '</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=3000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>WINDOW_ATTENTION_OK</body>', result.stdout, result.stdout[-1000:])


class CallLineTests(unittest.TestCase):
    """2026-11-11: the handover line showed raw ** ("DeepSeek 叫了 Claude 接手：**一句话总结:**")."""
    def test_the_handover_line_shows_her_markdown_as_formatting(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        functions = (source[source.index('function esc('):source.index('// ----- rendering')]
                     + source[source.index('function mdNote('):source.index('// The companion reached out')]
                     + source[source.index('function elsewhere('):source.index('let threadSeq')])
        handler = source[source.index("case 'call':"):source.index("case 'call_held':")]
        script = '''
        const add = el => document.getElementById('out').appendChild(el), label = m => m;
        const S = {lanes: ['当前附栏']};
        const lane = '当前附栏', laneNews = new Set();
        const renderLanes = () => {};
        ''' + functions + 'function event(d) { switch (\'call\') {' + handler + '''}}
        event({from: 'DeepSeek', to: 'Claude', what: '**一句话总结：** F 第一阶段\\n\\n- 删了 `build.py` 的猜测\\n<b>不是标签</b>'});
        const out = document.getElementById('out'), line = out.querySelector('.msg.note.md');
        if (!line) throw Error('没有接手那一行');
        if (line.textContent.includes('**')) throw Error('还显示原始的星号');
        if (!line.querySelector('strong') || line.querySelector('strong').textContent !== '一句话总结：') throw Error('加粗没有显示');
        if (!line.querySelector('li code')) throw Error('列表和代码没有显示');
        if (line.querySelector('b') || !line.textContent.includes('<b>不是标签</b>')) throw Error('她的原文被当成网页标签');
        if (!line.textContent.startsWith('DeepSeek 交给 Claude 接手：')) throw Error('开头不对');
        // Several candidates (2026-11-13, whoever is free reviews): one line naming them all.
        out.textContent = '';
        event({lane, from: 'Codex', to: ['Claude', 'GPT'], what: '审这次改动'});
        if (!out.querySelector('.msg.note.md').textContent.startsWith('Codex 交给 Claude 或 GPT 接手：')) throw Error('几位候选人的开头不对');
        out.textContent = '';
        event({lane: '其他附栏', from: 'Codex', to: 'Claude', what: '另一栏的交接'});
        if (out.childElementCount || !laneNews.has('其他附栏')) throw Error('另一附栏的交接串栏或漏了提醒');
        event({lane: '新附栏', from: 'Codex', to: 'Claude', what: '新附栏的交接'});
        if (out.childElementCount || !laneNews.has('新附栏') || !S.lanes.includes('新附栏')) throw Error('新附栏的交接串栏、漏了提醒或没列出');
        document.body.textContent = 'CALL_LINE_OK';
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-call-line-') as folder:
            page = pathlib.Path(folder) / 'check.html'
            page.write_text('<meta charset="utf-8"><body><div id="out"></div><script>try {' + script
                            + '} catch (e) { document.body.textContent = "FAILED: " + e.message; }</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(pathlib.Path(folder) / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=1000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>CALL_LINE_OK</body>', result.stdout, result.stdout[-1000:])


class NoKeys:
    def load(self, member_id):
        return 'k'


class ActivityTests(unittest.TestCase):

    def test_bound_chat_emits_progress_only_after_writing_or_running_a_command(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        from test_caretaker import FakeModels
        from memorynet.groupchat import GroupChat
        events = []
        class Worker:
            label, can_read_project, reports_progress = 'DeepSeek', True, True
            def send(self, prompt, cancelled=None, progress=None, **options):
                progress('读 x.py')
                self_events = [d for k, d in events if k == 'build_progress']
                if self_events:
                    raise AssertionError('只读文件就显示改项目')
                progress('运行命令')
                return '完成'
        with tempfile.TemporaryDirectory() as folder:
            chat = GroupChat(pathlib.Path(folder) / 'c', members={'deepseek': Worker()}, models=FakeModels(),
                             on_event=lambda k, d: events.append((k, d)), autosave_seconds=3600).start()
            try:
                project = pathlib.Path(folder) / 'project'
                project.mkdir()
                chat.set_project(project)
                chat.busy['deepseek'] = {'task': '检查项目', 'started': 123}
                chat.converse('deepseek', '检查项目')
                shown = [d for k, d in events if k == 'build_progress']
                self.assertEqual(len(shown), 1)
                self.assertEqual(shown[0]['started'], 123)
                self.assertEqual(shown[0]['activity'], '运行命令')
            finally:
                chat.close()

    def test_file_tools_name_the_file_and_a_command_never_shows_its_text(self):
        self.assertEqual(APIMember.activity('read_file', '{"path": "memorynet/web.py"}'), '读 memorynet/web.py')
        self.assertEqual(APIMember.activity('write_file', '{"path": "a.gd", "content": "x"}'), '写 a.gd')
        self.assertEqual(APIMember.activity('replace_in_file', '{"path": "b.gd"}'), '改 b.gd')
        self.assertEqual(APIMember.activity('run_command', '{"command": "Remove-Item secret.txt"}'), '运行命令')
        self.assertEqual(APIMember.activity('list_files', '{}'), '查看项目文件')
        self.assertEqual(APIMember.activity('read_file', 'not json'), '读')

    def test_a_change_round_reports_each_tool_call_as_it_happens(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        project = pathlib.Path(t.name)
        member = APIMember('deepseek', 'DeepSeek', 'https://example.invalid', 'deepseek-flash', NoKeys())
        answers = [{'tool_calls': [{'id': '1', 'function': {'name': 'write_file',
                                                             'arguments': json.dumps({'path': 'x.gd', 'content': 'var a'})}}]},
                   {'content': '写好了'}]
        member._call = lambda body, cancelled, on_text=None: answers.pop(0)
        seen = []
        self.assertEqual(member.send('改一下', project=str(project), progress=seen.append), '写好了')
        self.assertEqual(seen, ['写 x.gd'])
        self.assertEqual((project / 'x.gd').read_text(encoding='utf-8'), 'var a')


class PicturesInChangeRoundsTests(unittest.TestCase):
    """2026-11-02: pictures that only came along from earlier messages kept DeepSeek on the chat model (flash) for
    a long change round; a member whose change model sees no pictures gets only this message's own pictures."""

    def test_pictures_from_earlier_messages_do_not_keep_her_on_the_chat_model(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        from memorynet.groupchat import GroupChat
        from test_caretaker import FakeModels

        class Switching:
            label, can_change_files, can_read_project = 'DeepSeek', True, True

            def __init__(self):
                self.seen = []

            def model_for(self, project=None, images=()):
                return 'flash' if images or not project else 'v4-pro'

            def send(self, prompt, cancelled=None, project=None, images=(), **_options):
                self.seen.append(list(images))
                return '好了'

        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        member = Switching()
        chat = GroupChat(pathlib.Path(t.name) / 'c', members={'deepseek': member}, models=FakeModels(),
                         autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        mine = ('这次附的.png', b'a', 'png')
        earlier = ('之前聊天里的.png', b'b', 'png')
        chat.busy['deepseek'] = {'since': 1, 'images': [mine, earlier], 'shared_images': 1}
        chat.converse('deepseek', '改一下', project=t.name)
        self.assertEqual(member.seen[-1], [mine])
        chat.busy['deepseek'] = {'since': 1, 'images': [earlier], 'shared_images': 1}
        chat.converse('deepseek', '改一下', project=t.name)
        self.assertEqual(member.seen[-1], [])  # nothing of its own: the change model, which sees no pictures
        chat.converse('deepseek', '看看这张')  # a chat round keeps every picture
        self.assertEqual(member.seen[-1], [earlier])


if __name__ == '__main__':
    unittest.main()
