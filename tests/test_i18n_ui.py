"""The window in English (user 2026-11-19): the real index.html, i18n.js and app.js renderers in headless Edge.

What people wrote stays as written; the window's own words switch both ways without reloading.
"""
import functools
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from memorynet import progress
from memorynet.net import MemoryNet
from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'


def backend_run(folder):
    """A member's round as the software records and shows it: activity lines made by progress.py, not written here."""
    net = MemoryNet(folder / 'space')
    try:
        eid = progress.create(net, 'y', 'project', '保存')
        calls = (('Read', {'file_path': 'C:\\p\\a.py；正在读：删除.py'}), ('Grep', {'pattern': '保存；正在读：删除'}),
                 ('Grep', {'pattern': '资料'}), ('Grep', {}),
                 ('command_execution', {'command': 'rg "保存；正在读：删除"; Get-Content \'a.py；正在读：删除.py\''}))
        for i, (name, args) in enumerate(calls):
            progress.observe(net, eid, '工具调用', {'id': f't{i}', 'name': name, 'arguments': json.dumps(args)})
        return progress.view(net, progress.get(net, eid))
    finally:
        net.close()


def prepare(root):
    run = json.dumps(backend_run(root), ensure_ascii=False).replace('</', '<\\/')
    for name in ('style.css', 'i18n.js', 'progress.js', 'files.js', 'brands.js', 'space-wizard.js',
                 'voice.js', 'imported-transcript.js'):
        shutil.copyfile(SOURCE / name, root / name)
    shutil.copytree(SOURCE / 'file-icons', root / 'file-icons')
    app, marker, _ = (SOURCE / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
    if not marker:
        raise AssertionError('Window startup marker changed')
    (root / 'app.js').write_text(app, encoding='utf-8')
    page = (SOURCE / 'index.html').read_text(encoding='utf-8')
    if '<script src="i18n.js"></script>' not in page:
        raise AssertionError('index.html no longer loads i18n.js')
    scripts = re.compile(r'<script src="[a-z0-9-]+\.js"></script>\s*')
    sources = ('i18n.js', 'progress.js', 'files.js', 'brands.js', 'app.js', 'space-wizard.js',
               'imported-transcript.js')
    window_scripts = ''.join(f'<script src="{name}"></script>' for name in sources)
    page = scripts.sub('', page).replace('</body>', BEFORE + f'<script>const BACKEND_RUN = {run};</script>'
                                       + window_scripts + CHECK + '</body>')
    (root / 'index.html').write_text(page, encoding='utf-8')


class EnglishWindowTests(unittest.TestCase):
    def test_every_english_entry_is_english(self):
        text = (SOURCE / 'i18n.js').read_text(encoding='utf-8')
        table = text[text.index('const EN = {'):text.index('};', text.index('const EN = {'))]
        pairs = re.findall(r"'((?:[^'\\]|\\.)*)':\s*'((?:[^'\\]|\\.)*)'", table)
        self.assertGreater(len(pairs), 300)
        for zh, en in pairs:
            with self.subTest(zh=zh):
                self.assertRegex(zh, r'[一-鿿]')
                self.assertNotRegex(en, r'[　-〿一-鿿＀-￯]')
        keys = [zh for zh, _ in pairs]
        self.assertEqual(len(keys), len(set(keys)), 'the same Chinese string is listed twice')

    def test_every_template_keeps_its_slots(self):
        text = (SOURCE / 'i18n.js').read_text(encoding='utf-8')
        block = text[text.index('const TEMPLATES = ['):text.index('].map(', text.index('const TEMPLATES = ['))]
        pairs = re.findall(r"\['((?:[^'\\]|\\.)*)',\s*'((?:[^'\\]|\\.)*)'((?:,\s*\d+)*)\]", block)
        self.assertGreater(len(pairs), 100)
        for zh, en, translated in pairs:
            with self.subTest(zh=zh):
                self.assertEqual(zh.count('{}'), en.count('{}'))
                self.assertNotRegex(en, r'[　-〿一-鿿＀-￯]')
                self.assertTrue(all(1 <= int(i) <= zh.count('{}') for i in re.findall(r'\d+', translated)))

    def test_window_words_switch_and_written_words_stay(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行英文界面检查')
        with tempfile.TemporaryDirectory(prefix='leswi-i18n-') as folder:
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
                # Use the review runner's low-integrity token for this loopback-only fixture.
                # Edge's own sandbox cannot load the page under that token on Windows.
                review_flags = ['--no-sandbox'] if os.environ.get('LESWI_REVIEW_TESTS') == '1' else []
                with (root / 'edge.log').open('wb') as log:
                    process = subprocess.Popen([edge, *HEADLESS, *review_flags, '--no-first-run', '--disable-extensions',
                        '--disable-background-networking', '--window-size=1100,900', '--lang=zh-CN',
                        '--user-data-dir=' + str(root / 'profile'),
                        f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(45), '英文界面检查未回传结果')
                        self.assertEqual(len(results), 1, results)
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 25, results)
                        print('I18N_OK:', results[0]['checks'], 'browser assertions')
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


# The saved choice is read before the first paint: start the page in English.
BEFORE = r'''<script>localStorage.setItem('leswi-language', 'en');</script>'''

CHECK = r'''<script>
S = {life: false, members: [{id: 'gpt', label: 'GPT', avatar: ''}], avatar_members: []};
const tick = () => new Promise(r => setTimeout(r, 0));
(async () => {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  const text = id => $(id).textContent.trim();
  try {
    // the frame from index.html, read before the first paint
    check(I18N.lang === 'en' && document.documentElement.lang === 'en', 'saved English not applied');
    check($('newSpace').title === 'New space' && $('newSpace').getAttribute('aria-label') === 'New space', 'plus button name');
    check([...$('newSpaceMenu').querySelectorAll('button')].map(b => b.textContent.trim()).join('|') === 'New work area|New companion area', 'space creation choices');
    check(text('newGroup') === 'Start a group chat' && $('companionActions').querySelector('summary').title === 'Companion area actions', 'companion group entry');
    check(text('stopAll') === 'Stop all', 'stop all: ' + text('stopAll'));
    check(text('historyBtn') === 'History', 'history');
    check($('input').placeholder === 'Type a message…' , 'placeholder: ' + $('input').placeholder);
    check($('send').title === 'Enter to send, Shift+Enter for a new line' && $('send').getAttribute('aria-label') === 'Send', 'send title / aria-label');
    check($('progressToggle').textContent === 'Hide the right column', 'progress toggle');
    check(!/[一-鿿]/.test($('topbar').innerText + $('sidebar').innerText), 'Chinese left in the frame: ' + $('topbar').innerText + $('sidebar').innerText);
    check($('newSpace').querySelector('svg'), 'icon lost when the text changed');
    // drawn later by the window's code
    const b = document.createElement('button'); b.className = 'ghost'; b.textContent = '保存'; document.body.append(b);
    await tick();
    check(b.textContent === 'Save', 'button added later: ' + b.textContent);
    b.textContent = '全部停止'; await tick();
    check(b.textContent === 'Stop all', 'text set again later');
    b.title = '改名'; await tick();
    check(b.title === 'Rename', 'title set later');
    b.textContent = '这句不在表里'; await tick();
    check(b.textContent === '这句不在表里', 'unknown text changed');
    // a template whose slot is not in the table comes back as it went in: writing it again would wake the observer forever
    let echoes = 0;
    const apiNote = document.createElement('span'); document.body.append(apiNote); await tick();
    const echo = new MutationObserver(list => { echoes += list.length; });
    echo.observe(apiNote, {attributes: true, characterData: true, childList: true, subtree: true});
    apiNote.title = 'API · 合成数据'; apiNote.textContent = 'API · 合成数据';
    for (let i = 0; i < 20; i++) await tick();
    echo.disconnect(); apiNote.remove();
    check(apiNote.title === 'API · 合成数据' && apiNote.textContent === 'API · 合成数据' && echoes <= 3,
      'unchanged template written back again: ' + echoes + ' mutations');
    // what people wrote stays as written, even when it equals one of the window's words
    const mine = messageEl({id: 1, member: null, text: '设置'}), theirs = messageEl({id: 2, member: 'gpt', text: '全部停止\n\n- 保存', model: '第 3 次'});
    $('thread').append(mine, theirs); await tick();
    const model = theirs.querySelector('.who .when');
    check(model.textContent === '第 3 次' && !/[一-鿿]/.test(model.title), 'the model beside a reply: ' + model.textContent + ' / ' + model.title);
    check(mine.querySelector('.bubble').textContent === '设置', 'the user\'s words were translated');
    check(theirs.querySelector('.md').textContent.includes('全部停止') && theirs.querySelector('li').textContent === '保存', 'a member\'s words were translated');
    const space = document.createElement('button'); space.className = 'space'; space.title = '设置'; space.textContent = '设置';
    const busy = document.createElement('span'); busy.className = 'working-tag'; busy.textContent = '工作中'; space.append(busy);
    $('spaces').append(space); await tick();
    check(space.firstChild.nodeValue === '设置' && space.title === '设置', 'a space name was translated');
    check(busy.textContent === 'Working', 'the tag inside a space row');
    const typed = document.createElement('textarea'); typed.value = '保存'; typed.textContent = '保存'; document.body.append(typed); await tick();
    check(typed.value === '保存', 'typed text changed');
    // favourites are told apart by data, not by the label (the label is English now)
    const fig = document.createElement('figure');
    fig.innerHTML = figureHtml({id: 3, task: 1, version: 1, full: true, days_left: null, final: true,
      favorite: false, url: 'x.png', subject: '图片'});
    document.body.append(fig); await tick();
    const fav = fig.querySelector('[data-g="favorite"]');
    check(fav.textContent === 'Favourite' && fav.dataset.on === '1', 'favourite button: ' + fav.outerHTML);
    check(fig.querySelector('.badges').textContent.includes('Version 1') && fig.querySelector('img').alt === '图片',
      'gallery badge or authored description');
    const imported = ImportedTranscript.element('sample', {items: [
      {key: 'a', line: 1, role: 'user', text: '已取消导入。', media: [{kind: 'voice', stored: false}]},
      {key: 'b', line: 2, role: 'other', sent_at: '设置', speaker: '生活区', text: '以下是在这里的新聊天',
        media: [{index: 0, kind: 'image', stored: true}]},
    ]});
    $('thread').append(imported); await tick();
    check(imported.firstElementChild.textContent === 'Latest 2 imported messages with their original timestamps'
      && imported.lastElementChild.textContent === 'New chats in this space', 'imported chat section labels');
    check(imported.querySelector('.when').textContent === 'Original time unknown · Imported'
      && imported.querySelector('.imported.ai .when').textContent === '设置 · Imported'
      && imported.querySelector('.nm').textContent === '生活区', 'imported timestamps and speaker');
    check(imported.querySelector('.bubble').textContent === '已取消导入。'
      && imported.querySelector('.md').textContent === '以下是在这里的新聊天', 'imported words were translated');
    check(imported.textContent.includes('(Voice message unavailable)') && imported.querySelector('img').alt === 'Image',
      'imported audio status or image description');
    check(I18N.t('附栏「生活区」：在这里说的话，成员就在这条附栏里接着聊').includes('"生活区"'),
      'legacy wording replaced part of a side thread name');
    check(I18N.t('取消') === 'Cancel' && I18N.t('不在表里') === '不在表里', 'I18N.t');
    check(I18N.t('一共 3 个，勾上 2 个。') === '3 in total, 2 ticked.', 'pattern with numbers');
    // back to Chinese without reloading
    I18N.set('zh'); await tick();
    check(document.documentElement.lang === 'zh-CN' && text('stopAll') === '全部停止' && $('newSpace').title === '新建空间', 'not switched back');
    check($('input').placeholder === '输入消息…' && $('send').title === 'Enter 发送，Shift+Enter 换行', 'attributes not switched back');
    check(b.title === '改名' && busy.textContent === '工作中', 'later rows not switched back');
    check(imported.querySelector('.when').textContent === '原时间不详 · 导入' && imported.querySelector('img').alt === '图片'
      && fig.querySelector('.badges').textContent.includes('第 1 版'), 'imported chat or gallery did not switch back');
    imported.remove();
    check(localStorage.getItem('leswi-language') === 'zh', 'choice not kept');
    const later = document.createElement('button'); later.textContent = '保存'; document.body.append(later); await tick();
    check(later.textContent === '保存', 'still translating after switching to Chinese');
    // and to English again; "auto" follows the system language (Edge started in Chinese here)
    I18N.set('en'); await tick();
    check(text('stopAll') === 'Stop all' && later.textContent === 'Save', 'second switch to English');
    I18N.set('auto'); await tick();
    check(I18N.choice === 'auto' && I18N.lang === 'zh' && text('stopAll') === '全部停止', 'auto did not follow the system language');
    // settings, startup and notifications reach the translator as window.I18N (a top-level const is not on window)
    check(window.I18N === I18N, 'the translator is not on window');
    window.I18N?.set('en'); await tick();
    check($('newSpace').title === 'New space', 'window.I18N.set did not switch to English');
    // names people gave stay as written in every list the real renderers draw, even when one equals a window word
    const early = document.createElement('b'); early.textContent = '设置'; document.body.append(early); await tick();
    check(early.textContent === 'Settings', 'window word before it was a name: ' + early.textContent);
    Object.assign(S, {space: {id: 'a', name: '工作'}, spaces: [{id: 'a', name: '工作'}], lanes: ['设置', '全部停止', '发布出错'], lane_titles: {}, joint_members: [],
      project: 'C:/demo', projects: [{id: 'p', name: '设置', folder: 'C:/demo'}],
      members: [{id: 'gpt', label: 'GPT', avatar: '', enabled: true}, {id: 'x', label: '保存', nicks: ['删除'], avatar: '', enabled: true}]});
    const host = document.createElement('button'); host.className = 'space current'; host.textContent = '工作'; $('spaces').append(host);
    S.progress = {members: [{member: 'x', label: '保存', status: '空着'}]};
    renderLanes(); renderProject();
    // Drive the progress poll explicitly below. Its timer can otherwise fire into an unrelated action recorder.
    const schedule = window.setInterval;
    let progressTimer;
    window.setInterval = (fn, ...args) => {
      const id = schedule(fn, ...args);
      if (fn === ProgressUI.fetchProgress) progressTimer = id;
      return id;
    };
    try { ProgressUI.setState(S); }
    finally { window.setInterval = schedule; clearInterval(progressTimer); }
    check(progressTimer, 'the progress panel registers its background poll');
    pickDiscussion(); await tick();
    const quote = '请保留这一句，我说的是删除两个字。';
    const originalApi = api;
    api = async (path, body) => path === '/api/do/rename_lane' ? {lane_titles: {[body.lane]: body.title}} :
      [{id: 4, member: null, label: '保存', text: quote, created: '07:40'}];
    histQuery = '删除'; await loadSearch(); await tick();
    const hit = $('histList').querySelector('.hit');
    const excerpt = hit.querySelector('.hit-text'), highlight = excerpt.querySelector('mark');
    check(excerpt.textContent === quote && highlight.textContent === '删除' && text('openSettings') === 'Settings',
      'search quote / highlight / same-named Settings button: ' + [excerpt.textContent, highlight.textContent, text('openSettings')].join(' / '));
    check(early.textContent === 'Settings' && text('stopAll') === 'Stop all', 'names changed existing UI words');
    check([...document.querySelectorAll('.lane-name')].map(n => n.textContent).includes('设置'), 'a side thread name was translated');
    check($('dialog').querySelector('.discussion-members').textContent.includes('保存')
      && !$('dialog').querySelector('.discussion-members').textContent.includes('Save'), 'a member name was translated');
    check($('dialog').querySelector('h2').textContent === 'Choose discussion participants', 'the picker title was not translated');
    $('dialog').querySelector('[data-close]').click();
    check(text('projectBtn') === 'Project: 设置' && $('projectPanel').querySelector('[data-pick="p"]').textContent.includes('设置'), 'a project name was translated');
    check(!$('progressIdle').querySelector('[data-idle]') && $('progressIdle').textContent === '', 'idle members still repeat in the right panel');
    check(!$('composerOptions') && $('mode').getAttribute('aria-label') === 'Reply mode', 'the mode pill is folded or its name untranslated: ' + $('mode').getAttribute('aria-label'));
    wireMentions(); $('input').value = '@删除'; $('input').setSelectionRange(3, 3);
    $('input').dispatchEvent(new Event('input')); await tick();
    check($('mentionPick').querySelector('.opt').textContent === '保存删除', 'a nickname was translated');
    $('input').value = ''; $('input').dispatchEvent(new Event('input'));
    const save = document.createElement('button'); save.textContent = '保存'; document.body.append(save); await tick();
    check(save.textContent === 'Save', 'the member name blocked a button drawn later');
    await openFound(4, histQuery); await tick();
    check($('histList').querySelector('.found .bubble').textContent === quote && $('histList').querySelector('.found mark').textContent === '删除',
      'opening the result changed the saved message');
    laneSpace = S.space.id;
    const renaming = renameLane('设置'); $('askValue').value = '复检小屋'; $('askOk').click(); await renaming; await tick();
    clearTimeout(previewTimer); api = originalApi;
    check($('spaces').querySelector('.lane-name').textContent === '复检小屋' && text('openSettings') === 'Settings', 'renaming the side thread changed the Settings button');
    check($('newSpace').title === 'New space' && !document.getElementById('jointBtn'), 'window words stopped switching or the old picker returned');
    // step 2: long help text wrapped in the source, sentences around a name or a number, lead-ins before a reason
    const help = document.createElement('p'); help.className = 'muted';
    help.textContent = '真实花费和订阅折算分开算，从不相加。命中缓存是重复送进去的旧内容，比未命中便宜很多（大约十分之一）；改项目时来回很多次，\n      这一段会很长。【WORK】是改项目的轮次。金额要等填好单价才算得出，没有单价的显示“未提供”。';
    document.body.append(help); await tick();
    check(help.textContent.startsWith('Real spending') && !/[一-鿿]/.test(help.textContent), 'wrapped help text: ' + help.textContent);
    check(I18N.t('已切换到新空间「家里」。') === 'Switched to the new space "家里".', 'a name inside a sentence: ' + I18N.t('已切换到新空间「家里」。'));
    check(I18N.t('关掉附栏「保存」？\n\n只是收起这个标签，里面的话和记忆都不删：翻历史、搜索照样找得到。以后再开一个同名附栏，原来的话会回来。').startsWith('Close side thread "保存"?\n\n'),
      'a name equal to a window word stays inside a sentence');
    check(I18N.t('{}，现在用的版本不受影响。'.replace('{}', '发布出错')) === 'Release error; the version in use is not affected.', 'a window word inside a sentence');
    check(I18N.t('没有保存：文件地址不正确') === 'Not saved: Bad file address', 'lead-in and known reason: ' + I18N.t('没有保存：文件地址不正确'));
    check(I18N.t('没有保存：磁盘满了') === 'Not saved: 磁盘满了', 'lead-in and unknown reason');
    check(I18N.t('GPT：保存') === 'GPT：保存' && I18N.t('画图平均 5 秒') === 'Drawing avg 5 s' && I18N.t('12 秒') === '12 s', 'colons and units');
    // step 2, second half: what the service sends back (errors, notices) and the In progress panel
    const said = s => I18N.t(s);
    check(said('没有保存：密钥格式不对。') === 'Not saved: The key format is wrong.', 'a reason from the service: ' + said('没有保存：密钥格式不对。'));
    check(said('保存 未能回答：Codex 返回了空回复。') === '保存 could not answer: Codex returned an empty reply.', 'a failed answer: ' + said('保存 未能回答：Codex 返回了空回复。'));
    check(said('未能回答：ChatGPT 官方服务拒绝了本次请求（HTTP 400）。\n错误码：invalid_image_format。\n出错字段：input[0].content[1].image_url。') ===
          'Could not answer: The ChatGPT service rejected this request (HTTP 400).\nError code: invalid_image_format.\nField: input[0].content[1].image_url.',
          'GPT request diagnostics did not translate with their identifiers intact');
    check(said('保存 回复了') === '保存 replied' && said('已打开 设置 的官方登录窗口，完成后回到这里。').includes('window for 设置;'), 'a name in a service notice');
    check(said('删除 正忙，保存 的交代排着队，她忙完就接着做。') === '删除 is busy; the request from 保存 is queued and she takes it when free.', 'nothing after the queued line: ' + said('删除 正忙，保存 的交代排着队，她忙完就接着做。'));
    check(said('3 人工作中 · 4 项等你处理') === '3 working · 4 waiting for you', 'a longer line taken by a shorter template: ' + said('3 人工作中 · 4 项等你处理'));
    check(said('本条用时 1 分 · 翻了 2 次记忆') === 'This one took 1 min · looked through memory 2 times', 'reply time: ' + said('本条用时 1 分 · 翻了 2 次记忆'));
    // the import usage line: the restart and resend sentences come and go, the rest stays English (Codex 12-04)
    const usage = document.createElement('p'); document.body.append(usage);
    for (const extra of [{}, {restarted: true, retry_requests: 9}]) {
      usage.innerHTML = importUsageHtml({requests: 3, chars: 1200, tokens_low: 800, tokens_high: 1600, output_chars: 300, retry_requests: 3, ...extra}); await tick();
      check(!/[一-鿿]/.test(usage.textContent) && usage.textContent.includes('Expected output about 300 characters.')
        && usage.textContent.includes('Actual usage') && usage.textContent.includes('at most 9 requests') === !!extra.restarted
        && !/[.!?][A-Z]/.test(usage.textContent), 'import usage: ' + usage.textContent);
    }
    usage.remove();
    // a ； inside a file name or a search word is theirs: no generic split on ； (Codex 11-20)
    check(said('正在读：a.py；删除') === 'Reading: a.py；删除', 'a file name holding ；: ' + said('正在读：a.py；删除'));
    check(said('最近聊天：轮数') === 'Recent chat: rounds' && said('磁盘满了；不在表里') === '磁盘满了；不在表里', 'settings field / unknown joined lines');
    const run = {id: 'e9', member: 'x', kind: 'review', ended: null, started: Date.now() / 1000 - 90, updated: Date.now() / 1000, seconds: 90, phase_seconds: 30,
      inactive_seconds: 700, title: '先核对；删除', task: '删除', why: '保存', said: '设置', activity: '正在读：a.py；删除、b.py 等 4 个；正在搜索：「保存；设置」；正在跑测试：tests.x',
      activity_parts: [{say: '正在读：', names: ['a.py；删除', 'b.py'], more: 4}, {say: '正在搜索：', names: ['「保存；设置」']}, {say: '正在跑测试：', names: ['tests.x']}], status: '进行中', task_status: '进行中',
      activities: [], segments: [], observed_files: ['a.py'], tests: [], unverified: [], round: 2, pulse: null,
      metadata: {review_tier: '单独审', review_reason: '保存', relay_review: ['a', 0]}};
    const backend = {...BACKEND_RUN, metadata: {...BACKEND_RUN.metadata, relay: ['b', 0]}};
    S.progress = {members: [{member: 'y', label: 'DeepSeek', busy: true, execution: backend}, {member: 'x', label: '保存', busy: true, execution: run,
      next: [{after: ['gpt'], task: '保存'}, {after: ['x'], task: '删除'},
        {after: ['gpt'], assignment: 'join-build', lane: '素材', task: '接入游戏', prerequisites: ['制作素材']}],
      waits: [{reason: '发布'}, {holder: 'gpt', files: ['删除；设置.py']}]}], executions: [run],
      relay: {runs: {
        a: {steps: [{id: 'A', member: 'y', status: '完成', reviewer: 'x', review: '待验收'},
          {id: 'B', member: 'gpt', status: '等待', needs: ['A']}, {id: 'C', member: 'x', status: '等待', needs: ['A']}]},
        b: {steps: [{id: 'D', member: 'y', status: '进行中', reviewer: 'x', review: '待验收'}]}
      }},
      queued_handoffs: [{id: 'q', from: 'gpt', candidates: ['gpt', 'x'], position: 2, task: '删除', tier: '单独审', reason: '设置'}]};
    ProgressUI.setState(S); await tick();
    const dependencyCard = $('progressMembers').querySelector('[data-detail="queue-x-join-build"]');
    check(dependencyCard?.textContent.includes('Waiting for prerequisites')
      && dependencyCard.textContent.includes('Waiting for: GPT · 制作素材')
      && dependencyCard.querySelector('.progress-title').textContent === '接入游戏', 'delegated task prerequisites');
    const card = $('progressMembers').querySelector('[data-card="x"]');
    check(card.querySelector('.progress-title').textContent === '先核对；删除' && card.querySelector('.progress-full').textContent === '删除', 'a task was translated');
    const doing = card.querySelector('.progress-doing');
    check(doing.textContent === 'Reading: a.py；删除、b.py (4 in all); Searching: 「保存；设置」; Running tests: tests.x' && doing.title === run.activity,
      'activity line: ' + doing.textContent + ' / ' + doing.title);
    // the lines the software itself made (progress.py): a name holding "；正在读：" stays whole, a real search for 资料
    // stays as written, and only the stand-in for "no word" is the window's (Codex 11-20)
    const real = $('progressMembers').querySelector('[data-card="y"]');
    const realDoing = real.querySelector('.progress-doing').textContent;
    check(realDoing === 'Reading: a.py；正在读：删除.py; Searching: 「保存；正在读：删除」' && real.querySelector('.progress-doing').title === BACKEND_RUN.activity,
      'backend activity line: ' + realDoing);
    const log = [...real.querySelectorAll('.progress-log p')].map(p => p.textContent);
    for (const want of ['Reading: a.py；正在读：删除.py', 'Searching: 「保存；正在读：删除」', 'Searching: 「资料」', 'Searching: "material"'])
      check(log.some(l => l.endsWith(want) && l.length - want.length < 20), 'backend activity log: ' + want + ' / ' + log.join(' | '));
    // only the stage word in front is set as a fixed-width label; the verb and the names run on as one line
    check(getComputedStyle(real.querySelector('.progress-log p > span:first-child')).display === 'inline-block'
      && getComputedStyle(real.querySelector('.progress-log p > span:nth-child(2)')).display === 'inline', 'log line styling');
    check(log.length === 5 &&!log.some(l => /material.+material|Reading: 删除/.test(l)), 'backend activity log split: ' + log.join(' | '));
    const lines = [...card.querySelectorAll(':scope > .progress-more > small, :scope > .progress-more > p')].map(n => n.textContent).join(' | ');
    check(lines.includes('Next: GPT takes over; Next: 保存 takes over') && lines.includes('Queued: waiting for the release; Queued: waiting for ') && lines.includes('删除；设置.py'),
      'next / queued lines: ' + lines);
    check([...real.querySelectorAll(':scope > .progress-more > small')].some(n => n.textContent === 'Next: 保存 reviews'),
      'the review line or reviewer name was changed: ' + real.textContent);
    check($('progressRelay').textContent.includes('Awaiting review'), 'the review status did not switch languages');
    const bar = $('workingBar').querySelector('[data-goto="x"]');
    check(bar.title === '先核对；删除' && /· Queue ·|· Queued ·|· [A-Z]/.test(bar.textContent), 'working bar: ' + bar.title + ' / ' + bar.textContent);
    check(card.querySelector('.progress-why').textContent === 'Why: 保存' && card.querySelector('.progress-said').textContent === 'She said: 设置',
      'why / said: ' + card.querySelector('.progress-why').textContent + ' / ' + card.querySelector('.progress-said').textContent);
    const ours = el => { const c = el.cloneNode(true); c.querySelectorAll('[data-i18n-skip]').forEach(n => n.remove()); return c.textContent; };
    // the name and the file name inside the next / queued lines are checked as written above
    for (const id of ['progressMembers', 'progressTasks', 'progressRelay']) check(!/[一-鿿]/.test(ours($(id)).replace('Next: 保存 takes over', '').replace('Next: 保存 reviews', '').replace('删除；设置.py', '')), 'Chinese left in ' + id + ': ' + ours($(id)));
    check($('progressRelay').textContent.includes('删除') && $('progressRelay').textContent.includes('设置') && $('progressRelay').textContent.includes('保存'), 'a queued task / reason / name was translated');
    const reviewLane = lane;
    lane = '测试2';
    const reviewRequest = messageEl({id: 9001, text: '@Codex 验收一下'});
    add(reviewRequest);
    onEvent('notice', {kind: 'review_feedback', lane, after: 9001, text: '你想验收哪一份交付？'});
    const reviewQuestion = $('thread').querySelector('[data-request-feedback="9001"]');
    check(reviewQuestion && reviewRequest.nextElementSibling === reviewQuestion, 'review clarification must stay under its request in the chat');
    requestFeedback(9001, '你想验收哪一份交付？');
    check($('thread').querySelectorAll('[data-request-feedback="9001"]').length === 1, 'live and restored review question duplicated');
    reviewRequest.remove(); reviewQuestion.remove();
    const relayRequest = messageEl({id: 9002, text: '@Codex 开始第二步'});
    add(relayRequest);
    const relayNotice = {kind: 'relay_feedback', lane, after: 9002, text: '第 2 步已在接力单里排队，等 Claude 验收第 1 步。'};
    onEvent('notice', {...relayNotice, lane: '其他附栏'});
    check(!$('thread').querySelector('[data-request-feedback="9002"]'), 'relay feedback leaked into another lane');
    onEvent('notice', relayNotice);
    const relayFeedback = $('thread').querySelector('[data-request-feedback="9002"]');
    check(relayFeedback && relayRequest.nextElementSibling === relayFeedback, 'relay wait must stay under its request');
    relayRequest.remove(); relayFeedback.remove();
    const pluginRequest = messageEl({id: 9003, text: '查一下'});
    add(pluginRequest);
    const problem = {kind: 'plugin_start_failed', lane, after: 9003, text: 'GPT：插件 test 没有启动：模拟超时'};
    onEvent('notice', {...problem, lane: '其他附栏'});
    const pluginNotes = () => [...$('thread').querySelectorAll('[data-request-feedback^="plugin:9003:"]')];
    check(pluginNotes().length === 0, 'plugin startup failure leaked into another lane');
    onEvent('notice', problem);
    const secondProblem = {...problem, text: 'DeepSeek：插件 demo 没有启动：模拟连接失败'};
    onEvent('notice', secondProblem);
    await tick();
    const noticesEn = ['GPT: Plugin test failed to start: 模拟超时', 'DeepSeek: Plugin demo failed to start: 模拟连接失败'];
    const staysInOrder = (expected = noticesEn) => pluginNotes().map(el => el.textContent).join('\n') === expected.join('\n')
      && pluginRequest.nextElementSibling === pluginNotes()[0];
    check(staysInOrder(), 'plugin failures should follow their arrival order under the request');
    onEvent('notice', problem);
    onEvent('notice', secondProblem);
    await tick();
    check(staysInOrder(), 'replayed plugin failures must not duplicate or move');
    I18N.set('zh'); await tick();
    check(staysInOrder([problem.text, secondProblem.text]), 'plugin failures did not switch back');
    I18N.set('en'); await tick();
    pluginNotes().forEach(el => el.remove()); pluginRequest.remove();
    const blockedRequest = messageEl({id: 9004, text: '做这一步'});
    add(blockedRequest);
    const blocked = {kind:'tool_blocked', lane, after:9004, text:'Claude：Claude 的安全检查拦截了工具调用。工具回执未给出具体规则。'};
    onEvent('notice', {...blocked, lane:'其他附栏'});
    const blockNotes = () => [...$('thread').querySelectorAll('[data-request-feedback^="blocked:9004:"]')];
    check(!blockNotes().length, 'a blocked tool leaked to another lane');
    onEvent('notice', blocked);
    onEvent('notice', blocked);
    await tick();
    check(blockNotes().length === 1 && blockedRequest.nextElementSibling === blockNotes()[0]
      && blockNotes()[0].textContent.includes('safety check blocked a tool call'), 'blocked tool missing its translated reason, anchor or deduplication');
    blockNotes().forEach(el => el.remove()); blockedRequest.remove();
    lane = reviewLane;
    // the life area's working line above the input: the task and a path stay as written (Codex 11-20)
    S.life = true; S.dev = true; S.space = {id: 'a', name: '工作'}; lane = null;
    S.members.find(m => m.id === 'x').task = '先核对；删除';
    const now = Date.now() / 1000;
    buildProgress.x = {started: now - 75, updated: now - 130, activity: '读 保存；删除.py'}; showBuildProgress('x');
    setTyping('gpt', '正在回答'); await tick();
    // the line is drawn again every second: read it fresh
    const workingNow = () => typing.x.querySelector('span[title]');
    let working = workingNow();
    check(/^保存 Working on the project: 先核对；删除 · 1 min 1\d s so far · latest activity: Reading 保存；删除\.py · no new activity to show for 2 min$/.test(working.textContent)
      && working.title === '先核对；删除', 'life working line: ' + working.textContent + ' / ' + working.title);
    check(typing.gpt.textContent.startsWith('GPT Answering'), 'life typing line: ' + typing.gpt.textContent);
    // developer mode: the settings group and the lines in the chat; names, search words and what she wrote stay
    // a model may be called anything, here like a count of attempts: its name stays as written (Codex 11-20)
    const info = {versions: [{label: '保存', member: 'x', current: '第 3 次', seen: [{model: '第 3 次', replies: 3}], can_pin: true, pinned: ''}], fields: [],
      stats: [{label: '保存', n: 4, recent_n: 3, recent_c: 900, mem: 100, prompt: 3000, chat_secs: 12.3, build_n: 2, build_secs: 300, draw_n: 1, draw_secs: 40, fetch_rate: 0.5, fail_rate: 0, stop_rate: null, limit_rate: 0.1}],
      errors: [{created: '11-20 08:00', label: '保存', stage: 'chat', attempt: 2, retried: true, text: '取记忆请求不是有效的 JSON 对象。'}],
      caretaker: {current: {model: '第 3 次', gpu: false}, models: [{path: 'p', name: '第 3 次', mb: 900}], gpu_available: true},
      misjudges: [{created: '11-20', kind: 'draw_missed', text: '删除'}], previous: '0.1.147'};
    const devBox = document.createElement('div'); devBox.innerHTML = devSection(info); document.body.append(devBox); await tick();
    // an option holds one line of text: the model name in it stays as written next to the translated size
    check(!/[一-鿿（）、]/.test(ours(devBox).replace('第 3 次 (900 MB)', '')) && devBox.textContent.includes('第 3 次 (3 replies)') && devBox.textContent.includes('2 · 5.0 min')
      && devBox.textContent.includes('Chat  attempt 2, retried automatically\nThe memory request is not a valid JSON object.') && devBox.textContent.includes('In use: 第 3 次 (CPU)')
      && devBox.querySelector('#ctModel option').textContent === '第 3 次 (900 MB)' && !devBox.textContent.includes('attempt 3'), 'developer settings: ' + ours(devBox));
    check([...devBox.querySelectorAll('[data-i18n-skip]')].map(n => n.textContent).join('|') === '保存|第 3 次|第 3 次|保存|保存|第 3 次|删除', 'a name, a model or her words in developer settings');
    const before = $('thread').children.length;
    onEvent('fetch', {member: 'x', request: '', problems: ['不认识的取记忆项：删除'], parts: [{say: '打开 ', ours: true, sep: '、', names: ['第 3 章', '第 5 章']},
      {say: '搜索 ', sep: '、', names: ['“保存；删除、设置”']}, {say: '读技能 ', sep: '、', names: ['删除']}]});
    // pictures as rounds.py sends them: numbers and descriptions apart; a wrong number is what she wrote
    const PICTURE_ADVICE = '不是图片编号（照聊天记录里写的，比如“图12-1”或“画廊7”；想按描述找就写 "找"），没有取。';
    onEvent('fetch', {member: 'x', request: '', problems: ['“第 3 次”' + PICTURE_ADVICE], parts: [{say: '取图 ', sep: ' ', names: ['画廊7', '图12-1']},
      {say: '按描述找 ', sep: '、', names: ['“第 3 章”', '“删除”']}]});
    onEvent('fetch', {member: 'x', request: '', problems: ['取图的写法不对。'], parts: [{say: '取图 ', sep: ' ', names: []}]});
    onEvent('memory', {caught_up: false, waited_ms: 2000, lit: [3, 5]});
    onEvent('memory', {caught_up: true, waited_ms: 3, lit: [], trace: {space: 'a', round: 4, members: {x: '工作：第 3 章、原话 #5 · 家园（换边带一句）：无章节或旧原话'}}});
    onEvent('memory_delivery', {space: 'a', member: 'x', home: false, round: 4, confirmed: false, found: '工作：第 3 章', summary: '陪伴区：原话 #5'});
    onEvent('joint_draft', {member: 'x', text: '删除'}); await tick();
    const devLines = [...$('thread').children].slice(before).map(n => n.textContent);
    check(devLines.join('\n') === ['保存 is looking through memory: Open chapter 3, chapter 5; Search “保存；删除、设置”; Read skills 删除 (bad request: Unknown memory item: 删除)',
      '保存 is looking through memory: Fetch pictures 画廊7 图12-1; Find by description “第 3 章”, “删除” (bad request: “第 3 次” is not a picture number (copy one as written in the chat, or ask to find by description); not fetched.)',
      '保存 is looking through memory: Fetch pictures  (bad request: The picture request is not written correctly.)',
      'Opened this round: chapter 3, chapter 5 (early lookup was late, waited 2000 ms)',
      'Found this round #4 (early lookup was in time, waited 3 ms)\n保存 · Work: chapter 3, message #5 · Home (one line across sides): no chapters or older messages',
      'Round #4 · Delivery not confirmed 保存\nFound · Work: chapter 3\nTo deliver · Companion area: message #5', '保存 · inner notes (developer mode only; kept as written, only she can see them):\n删除'].join('\n'),
      'developer lines in the chat: ' + devLines.join(' | '));
    // a companion chat's broken card: the reason plugins.py wrote switches too, her name stays (Codex 12-06)
    const keepAbsent = S.life_absent;
    S.life = true; S.life_absent = [{id: 'yao', label: '保存', why: '角色卡出错：plugin.json 不是有效的 JSON', plugin: true}];
    renderSide(); await tick();
    const broken = $('members').querySelector('.member-connect');
    check(broken.querySelector('b').textContent === '保存: Character card error: plugin.json is not valid JSON'
      && broken.querySelector('[data-i18n-skip]').textContent === '保存' && broken.querySelector('small').textContent === 'Fix it in "Skills and plugins"'
      && !broken.disabled && broken.onclick === openPluginSettings, 'broken card in the companion chat: ' + broken.textContent);
    check(said('角色卡出错：人设读不出来：缺少 persona.md（她是谁）') === 'Character card error: the persona could not be read: persona.md (who she is) is missing'
      && said('角色卡出错：内容和你同意时不一样了，没有载入；请重新确认。') === 'Character card error: its content changed since you agreed, so it was not loaded; confirm it again.'
      && said('角色卡出错：不认识的插件类型：') === 'Character card error: unknown plugin type: ', 'card errors: ' + said('角色卡出错：人设读不出来：缺少 persona.md（她是谁）'));
    S.life = false; S.life_absent = keepAbsent; renderSide(); await tick();
    // the whole window after startup (GPT 11-20): a name, a model, a file, a skill or its text that equals a window
    // word stays as written; the window's words around it switch
    const realApi = api;
    S.life = false;
    Object.assign(S.members.find(m => m.id === 'x'), {selected_model: '第 3 次', effort: 'low', ok: true, can_choose_model: true});
    renderSide(); await tick();
    const row = [...$('members').querySelectorAll('.member')].find(r => r.querySelector('.name').textContent === '保存');
    check(row.querySelector('small').textContent === '第 3 次 · Low' && row.querySelector('small').title === '第 3 次 · Low'
      && row.querySelector('.member-choice').getAttribute('aria-label') === '保存: Idle. Set model and thinking effort', 'member row: ' + row.querySelector('small').textContent);
    const sendTo = document.createElement('p'); document.body.append(sendTo);
    sendTo.innerHTML = sendToHtml({line: '', parts: {names: ['保存', '删除'], how: '，各答一遍', why: '按窗口的回答方式'}}); await tick();
    check(sendTo.textContent === 'Goes to: 保存, 删除, each answers (by the window\'s reply mode)' && sendTo.querySelector('.send-reason').hidden,
      'recipient names or folded reason: ' + sendTo.textContent);
    check(said('自由…  @某个成员就只跟它说') === 'Free…  @ a member to talk to only them' && said('最大权限：关') === 'Full permission: off'
      && said('合作：几位一起商量，一人写定稿').startsWith('Together: ') && said('保存 说的') === 'Said by 保存', 'modes / full permission / history views');
    quotaRows = [{member: 'x', billing: 'subscription', main: 'p', updated: Date.now() / 1000, note: '打开软件时后台查询，之后随正常调用更新；没有收到的额度显示未提供。',
      windows: [{bucket: 'p', minutes: 300, used_percent: 25, resets_at: Date.now() / 1000 + 3600}, {bucket: '第 3 次', minutes: 10080, used_percent: 50, resets_at: null}], message: '可以使用'}];
    row.querySelector('[data-quota]').dataset.quota = 'x'; renderMemberQuotas(); await tick();
    const quota = row.querySelector('[data-quota]');
    check(/^75% left · resets .+$/.test(quota.title) && quota.textContent === quota.title
      && quota.getAttribute('aria-label') === quota.title + ', click for stats'
      && !/[一-鿿]/.test(quota.title + quota.getAttribute('aria-label')), 'quota: ' + quota.textContent + ' / ' + quota.title + ' / ' + quota.getAttribute('aria-label'));
    const quotaWindow = quotaRows[0].windows[0], quotaResetAt = quotaWindow.resets_at;
    quotaWindow.used_percent = 23.45; quotaWindow.resets_at = null; renderMemberQuotas(); await tick();
    check(quota.title === '77% left' && quota.getAttribute('aria-label') === '77% left, click for stats',
      'rounded quota without reset: ' + quota.title + ' / ' + quota.getAttribute('aria-label'));
    const checkUnknownQuota = why => check(quota.title === 'Quota not updated' && quota.textContent === quota.title
      && quota.getAttribute('aria-label') === 'Quota not updated, click for stats'
      && !/[一-鿿]/.test(quota.title + quota.getAttribute('aria-label')), why + ': ' + quota.title + ' / ' + quota.getAttribute('aria-label'));
    quotaWindow.resets_at = Date.now() / 1000 - 1; renderMemberQuotas(); await tick(); checkUnknownQuota('expired quota');
    quotaWindow.resets_at = quotaResetAt; quotaRows[0].failed = true; renderMemberQuotas(); await tick(); checkUnknownQuota('failed quota');
    delete quotaRows[0].failed; quotaFailed = true; renderMemberQuotas(); await tick(); checkUnknownQuota('quota fetch failed');
    quotaFailed = false;
    const knownQuotas = quotaRows; quotaRows = []; renderMemberQuotas(); await tick(); checkUnknownQuota('missing quota');
    quotaRows = knownQuotas; quotaWindow.used_percent = 25; renderMemberQuotas(); await tick();
    const englishQuotaTitle = quota.title;
    window.I18N.set('zh'); await tick();
    check(/^剩 75% · .+ 重置$/.test(quota.title) && quota.getAttribute('aria-label') === quota.title + '，点击查看统计',
      'quota not back in Chinese: ' + quota.title + ' / ' + quota.getAttribute('aria-label'));
    window.I18N.set('en'); await tick();
    check(quota.title === englishQuotaTitle && quota.getAttribute('aria-label') === englishQuotaTitle + ', click for stats'
      && row.querySelector('.name').textContent === '保存', 'quota round-trip or member name: ' + quota.title);
    const cards = document.createElement('div'); cards.innerHTML = quotaCards(quotaRows); document.body.append(cards); await tick();
    check(!/[一-鿿：]/.test(ours(cards)) && cards.textContent.includes('第 3 次: 50% used'), 'quota cards: ' + ours(cards));
    // an API account can list a spent currency beside one with money, and a 0 that needs a second look (user 2026-11-23)
    const subscription = quotaRows.slice();
    Object.assign(S.members.find(m => m.id === 'x'), {api: true});
    quotaRows = [{member: 'x', billing: 'api', updated: Date.now() / 1000, note: '账户余额，所有空间共用；打开软件时查一次，之后每回答完一条再查一次。',
      balances: [{currency: 'USD', total: '0.00'}, {currency: 'CNY', total: '12.30'}], balance: {currency: 'CNY', total: '12.30'},
      available: true, verifying: true}];
    renderMemberQuotas(); await tick();
    check(quota.textContent === '¥12.30' && !quota.classList.contains('quota-warning'), 'api balance in the bar: ' + quota.textContent);
    const apiCards = document.createElement('div'); apiCards.innerHTML = quotaCards(quotaRows); document.body.append(apiCards); await tick();
    check(apiCards.textContent.includes('12.30') && apiCards.textContent.includes('checking once more') && !/[一-鿿]/.test(ours(apiCards)),
      'a doubted zero keeps the last reading: ' + ours(apiCards));
    // a note the table does not know (GPT 12-06: "合成数据" froze the switch to English); the bar settles, it is not rewritten forever
    quotaRows[0].note = '合成数据'; renderMemberQuotas();
    for (let i = 0; i < 5; i++) await tick();
    const settled = quota.title;
    for (let i = 0; i < 5; i++) await tick();
    check(quota.textContent === '¥12.30' && quota.title === settled, 'unknown api note: ' + quota.title);
    Object.assign(S.members.find(m => m.id === 'x'), {api: false});
    quotaRows = subscription; renderMemberQuotas(); await tick();
    check(said('4 轮（聊天 3、改项目 1、画图 1）') === '4 rounds (chat 3, project work 1, drawing 1)' && said('每次发给 AI 的字数（每天平均）') === 'Characters sent to the AI each time (Daily average)'
      && said('这 7 天：+0 字，0 条') === 'Last 7 days: +0 characters, 0 messages' && said('2 条') === '2 results' && said('0 章') === '0 chapters', 'statistics and search counts');
    api = async path => path.endsWith('member_models') ? {label: '保存', model: '第 3 次', home_effort: null,
      models: [{model: '', label: '使用渠道默认模型', efforts: []}, {model: '第 3 次', label: '第 3 次', efforts: [{value: 'low', label: '低'}]}]} : {};
    await openMemberModels({id: 'x', busy: false}); await tick();
    const choices = [...$('memberModel').options].map(o => o.textContent);
    check(!/[一-鿿]/.test(choices[0]) && choices[1] === '第 3 次', 'model choice: ' + [...$('memberModel').options].map(o => o.textContent).join('|'));
    $('dialog').querySelector('[data-close]').click();
    const fileBox = document.createElement('div'); document.body.append(fileBox);
    FileCards.mount(fileBox, [{name: '第 3 次', url: '/api/file/1/0', original: 1, index: 0, size: 2048}, {name: '保存.docx', url: '/api/file/1/1', original: 1, index: 1, size: 10}]); await tick();
    const [plain, word] = fileBox.querySelectorAll('.file-card');
    check(plain.querySelector('.file-card-name').textContent === '第 3 次' && plain.querySelector('.file-card-open').title === '第 3 次'
      && plain.querySelector('.file-card-open').getAttribute('aria-label') === 'Open 第 3 次 · 2.0 KB' && word.querySelector('.file-card-size').textContent === '· 10 bytes'
      && word.querySelector('.file-card-open').title === '保存.docx' && !plain.querySelector('a, summary')
      && [...plain.querySelectorAll('.file-card-actions button')].map(b=>b.textContent).join('|') === 'Copy file|Open|▾|Open in default app|Show in folder|Save as',
      'attachment cards: ' + fileBox.textContent);
    const settings = {attention: {sound: true, popup: true, language: 'en'}, dev: false, version: 'dev', pending: null, previous: null, failed: null,
      presets: [], added: [], builtin: [{id: 'x', label: '保存', hidden: false}], names: [], draw_engine: 'codex', watch: {state: {x: {tool: '第 3 次', model: '保存'}}, repairs: false},
      standing: [], backups: {items: [{id: 'b', label: '11-19 21:17 升级前', spaces: ['设置']}], pending: null}, power: [{on: false, fixed: false, member: 'x', label: '保存'}], joins_work: [],
      skills: [{id: 's', name: '保存', description: '全部停止', builtin: false, state: 'pending', author: 'x', body: '全部停止\n删除', prev: '设置', spaces: null, changed: true, plugin: false}],
      skill_spaces: [{id: 'a', name: '设置'}],
      plugins: [{id: 'p', name: '删除', type: 'mcp', description: '设置', builtin: false, state: 'on', problem: '', author: 'x', changed: false, spaces: null, picked: null,
        keys: [{name: 'k', label: '设置', filled: false}], url: '', paid: false, kind: 'MCP 插件', tools: [{name: '保存', description: '全部停止'}]},
        {id: 'p2', name: '陪伴', type: 'persona', description: '从一张角色卡转来', builtin: false, state: 'on', problem: '', author: '', changed: false,
        model: '', spaces: null, picked: null, keys: [], url: '', paid: false, kind: '陪伴人设'}],  // a card from elsewhere: no model yet
      drawers: [{id: 'x', label: '保存'}], default_drawer: 'x', gallery: {usage: 0, cap: 2048, count: 0}};
    // Codex 11-22: opened from the life area (S.members: only her), the built-in cards and the power list still
    // follow every member's connection; an API member without her key is not among the connected ones.
    const lifeSettings = Object.assign({}, settings, {builtin: [{id: 'x', label: '保存', hidden: false}, {id: 'gpt', label: 'GPT', hidden: false}],
      connections: [{id: 'x', label: '保存', ok: true, status: '已登录', by_key: false}, {id: 'gpt', label: 'GPT', ok: false, status: '未登录', by_key: false}],
      added: [{id: 'k', label: 'Kimi', model: 'kimi-k2', preset: 'kimi', has_key: false}],
      power: [{on: false, fixed: false, member: 'x', label: '保存'}, {on: false, fixed: false, member: 'gpt', label: 'GPT'}]});
    const workMembers = S.members; S.members = [{id: 'p2', label: '陪伴', avatar: '', enabled: true}];
    api = async path => path.startsWith('/api/settings?space=') ? lifeSettings : {cards: [], installed: []};
    await openSettings(); await tick();
    S.members = workMembers;
    const [liveGrid, addGrid] = $('dialog').querySelectorAll('[data-set-tab="members"] .brand-grid');
    check(liveGrid?.querySelector('[data-connect="x"]') && !liveGrid.querySelector('[data-connect="gpt"]') && addGrid?.querySelector('[data-connect="gpt"]')
      && !liveGrid.querySelector('[data-rekey="k"]') && addGrid.querySelector('[data-rekey="k"]')?.textContent === 'Add key',
      'member cards from the life area: ' + [liveGrid?.textContent, addGrid?.textContent].join(' | ').replace(/\s+/g, ' '));
    check($('dialog').querySelector('[data-power="x"]') && !$('dialog').querySelector('[data-power="gpt"]'), 'power list from the life area');
    check(!$('appUpdateCheck') && $('appUpdateBtn').hidden, 'public updates were exposed in the development edition');
    await $('dialog').querySelector('[data-close]')?.onclick();
    {
      const publicSettings = {...lifeSettings, app_updates: true, version: '0.1.280'};
      const opened = [];
      let update = {state: 'unconfigured'}, finishCheck;
      let version = '';
      api = async (path, body) => {
        if (path.startsWith('/api/settings?')) return publicSettings;
        if (path.endsWith('/app_update_check')) return update ?? new Promise(resolve => { finishCheck = resolve; });
        if (path.endsWith('/app_update_open')) { opened.push(body); return {ok: true}; }
        if (path.endsWith('/ping')) return {app_update: version};
        return {cards: [], installed: []};
      };
      await openSettings();
      $('dialog').querySelector('[data-set-nav="about"]').click(); await tick();
      const button = $('appUpdateCheck');
      const manualCheck = () => button.onclick({currentTarget: button});
      check(text('appUpdateCheck') === 'Check for Leswi updates' && !$('dialog').querySelector('[data-set-tab="about"]').hidden,
        'public release check is missing from About');
      await manualCheck(); await tick();
      check(text('appUpdateStatus') === 'The Leswi update source is not configured.', 'unconfigured update source');
      update = null;
      const waiting = manualCheck(); await tick();
      check(button.disabled && text('appUpdateStatus') === 'Checking for Leswi updates…', 'manual check does not show progress');
      finishCheck({state: 'failed'}); await waiting; await tick();
      check(!button.disabled && text('appUpdateStatus') === 'Could not check for Leswi updates. Try again later.', 'failed check claimed success');
      update = {state: 'current'}; await manualCheck(); await tick();
      check(text('appUpdateStatus') === 'No Leswi updates are available.', 'current release status');
      update = {state: 'available', version: '0.1.281'};
      await manualCheck(); await tick();
      check(!opened.length && !$('appUpdateDownload').hidden && text('appUpdateStatus') === 'Leswi 0.1.281 is available.',
        'manual discovery opened a browser or failed to offer its download page');
      const selection = $('appUpdateDownload').onclick(); await tick();
      check(text('yes') === 'Open download page' && $('dialog').querySelector('[data-close]').textContent === 'Later'
        && $('dialog').textContent.includes('Leswi 0.1.281 is available. Open its download page in your browser?'),
        'opening the download page did not ask for confirmation');
      $('dialog').querySelector('[data-close]').click(); await selection; await tick();
      check(!opened.length && !$('appUpdateDownload').hidden, 'cancelling opened a browser or lost the download option');
      $('dialog').querySelector('[data-close]').click();
      version = '0.1.282'; await checkUpgrade(); await checkUpgrade(); await tick();
      check(!$('appUpdateBtn').hidden && text('appUpdateBtn') === 'Leswi 0.1.282 available' && $('modal').hidden && !opened.length,
        'background discovery failed to show a persistent indicator without interruptions');
      const confirmed = openAppUpdate(); await tick();
      $('yes').click(); await confirmed;
      check(opened.length === 1 && opened[0].version === '0.1.282' && !('url' in opened[0]), 'confirmation did not open exactly the selected version');
      version = ''; await checkUpgrade();
      check($('appUpdateBtn').hidden, 'stale release indicator');
      settingsTab = 'general';
    }
    let releaseInbox;
    api = async path => {
      if (path === '/api/do/plugin_inbox') return new Promise(resolve => { releaseInbox = resolve; });
      return lifeSettings;
    };
    const openingSettings = openSettings(true); await tick();
    check(releaseInbox && !$('modal').hidden && $('dialog').querySelector('[role="status"]')?.textContent === 'Loading…',
      'settings provided no feedback while waiting for the inbox');
    $('dialog').querySelector('[data-close]').click();
    releaseInbox({cards:[], installed:[]});
    await openingSettings;
    check($('modal').hidden, 'slow settings request reopened a dismissed window');
    let releaseTick, settingsReads = 0, pluginRefreshes = 0;
    const refreshBeforePlugin = refresh;
    refresh = async () => { pluginRefreshes++; };
    api = async (path, body) => {
      if (path.startsWith('/api/settings?space=')) { settingsReads++; return lifeSettings; }
      if (path === '/api/do/plugin_state') {
        check(body.id === 'p' && body.on === false, 'plugin toggle sent the wrong choice');
        return new Promise(resolve => { releaseTick = resolve; });
      }
      return {cards:[], installed:[]};
    };
    await openSettings();
    const pluginTick = $('dialog').querySelector('[data-plugin-tick="p"]');
    pluginTick.click();
    check(releaseTick && !pluginTick.checked && pluginTick.disabled, 'the plugin checkbox did not react while saving');
    releaseTick({...lifeSettings, plugins:lifeSettings.plugins.map(p=>p.id==='p' ? {...p, state:'off'} : p)});
    await tick();
    const savedTick = $('dialog').querySelector('[data-plugin-tick="p"]');
    check(settingsReads === 1 && pluginRefreshes === 1 && savedTick !== pluginTick && !savedTick.checked && !savedTick.disabled,
      'plugin redraw reloaded settings instead of using the action result');
    const awake = $('keepAwakeAC');
    check(awake.checked && awake.parentElement.textContent.includes('Keep the computer awake while members work') &&
      text('keepAwakeHint').includes('Only when plugged in'), 'sleep preference missing, untranslated or off by default');
    let awakeChoice;
    api = async (path, body) => {
      check(path === '/api/do/attention_settings', 'unexpected sleep request');
      awakeChoice = body.keep_awake_ac;
      return {...attentionPrefs, ...body};
    };
    awake.click(); await tick();
    check(awakeChoice === false && attentionPrefs.keep_awake_ac === false && !awake.disabled && !awake.checked, 'sleep switch did not save');
    api = async () => { throw new Error('not saved'); };
    awake.click(); await tick();
    check(!awake.checked && !awake.disabled, 'sleep switch did not roll back');
    const language = $('uiLanguage'), languageChoices = [];
    api = async (path, body) => {
      if (path !== '/api/do/attention_settings') throw new Error('Unexpected language action: ' + path);
      check(body.system_language === I18N.system(), 'the prompt service did not receive the browser system language');
      languageChoices.push(body.language);
      return {language: body.language};
    };
    language.value = 'zh';
    language.dispatchEvent(new Event('change')); await tick();
    check(!language.disabled && text('stopAll') === '全部停止', 'settings did not switch the window to Chinese');
    language.value = 'en';
    language.dispatchEvent(new Event('change')); await tick();
    check(languageChoices.join(',') === 'zh,en' && !language.disabled && text('stopAll') === 'Stop all',
      'settings did not save the selection and switch back to English');
    const theme = $('uiTheme'), previousAppearance = attentionPrefs;
    api = async (path, body) => {
      check(path === '/api/do/attention_settings' && body.theme === 'light', 'appearance sent the wrong request');
      return {...attentionPrefs, theme: body.theme};
    };
    theme.value = 'light';
    theme.dispatchEvent(new Event('change')); await tick();
    check(document.documentElement.dataset.theme === 'light' && !theme.disabled &&
      text('toast') === 'The title bar color will update after you quit and reopen Leswi.', 'appearance did not apply or explain the title bar');
    attentionPrefs = previousAppearance; applyTheme(attentionPrefs.theme);
    refresh = refreshBeforePlugin;
    $('dialog').querySelector('[data-close]')?.click();
    api = async path => path.startsWith('/api/settings?space=') ? lifeSettings : {cards: [], installed: []};
    showFirstScreen();
    check(!$('firstScreen').open, 'welcome appeared with members connected');
    S.welcome = true;
    showFirstScreen(); await tick();
    check($('firstScreen').open && text('firstScreenTitle') === 'Welcome to Leswi' &&
      text('firstScreenAdd') === 'Add a member' && document.activeElement === $('firstScreenAdd'), 'welcome title, action, or focus');
    const guideSettings = {...lifeSettings,
      builtin: [{id: 'codex', label: 'Codex'}, {id: 'claude', label: 'Claude'}, {id: 'gpt', label: 'GPT'}],
      connections: [...lifeSettings.connections, ...['codex', 'claude'].map(id => ({id, ok: false, status: '未登录'}))],
      presets: [{id: 'openai', replaces: 'gpt'}, {id: 'deepseek', label: 'DeepSeek'}, {id: 'gemini', label: 'Gemini', hint: 'test'},
        {id: 'ollama', label: 'Ollama', local: true}]};
    api = async path => path.startsWith('/api/do/welcome') ? {ok: true, welcome: {step: 2}}
      : path.startsWith('/api/settings?space=') ? guideSettings : {cards: [], installed: []};
    $('firstScreenAdd').click(); await tick(); await tick(); await tick();
    check($('firstScreen').open && $('firstScreen').querySelector('h2')?.textContent === 'Add a member'
      && $('firstScreen').querySelector('[data-guide-member="gpt"]')?.textContent === 'Sign in or use a key'
      && $('guideNext')?.disabled, 'welcome did not move on to the member screen: ' + $('firstScreen').textContent);
    check($('firstScreen').querySelector('[data-guide-member="gemini"]')?.textContent === 'Enter key'
      && $('firstScreen').querySelector('[data-guide-member="ollama"]')?.textContent === 'Add'
      && !$('firstScreen').querySelector('[data-guide-member="openai"]') && text('guideCustom') === 'Add',
      'the guide did not reuse the settings presets and custom API entry');
    // DeepSeek is a preset, but keeps its portrait like the three built-in members.
    const mark = id => $('firstScreen').querySelector(`[data-guide-member="${id}"]`)?.closest('.guide-member');
    check(['codex', 'claude', 'gpt', 'deepseek'].every(id => mark(id)?.querySelector('img.av')?.dataset.av === id),
      'the guide did not show all four bundled portraits');
    check(mark('gemini')?.querySelector('.brand-initials')?.textContent === 'GE'
      && mark('ollama')?.querySelector('.brand-initials')?.textContent === 'OL' && !mark('gemini').querySelector('img.av'),
      'the guide drew faces instead of the settings badges: ' + $('firstScreen').innerHTML.slice(0, 400));
    guideSettings.added = [{id: 'deepseek', label: 'DeepSeek', preset: 'custom'}];
    await renderGuide();
    check(mark('deepseek')?.querySelector('svg.brand-mark rect[fill="#2a2a2d"]') && !mark('deepseek').querySelector('img.av'),
      'a custom API named DeepSeek did not show the generic badge');
    // GPT or Claude switched to a key (or back) still runs the old way until reopened, even with another one in
    // (Codex review 2026-11-28); Codex switches at once
    const switched = (id, saved, byKey) => guideRow(id, {builtin: [{id, label: id, hidden: false}], presets: [],
      added: saved ? [{id, label: id, has_key: true}] : [], connections: [{id, label: id, ok: true, status: '已登录', by_key: byKey}]}).state;
    check(switched('gpt', true, false) === 'restart' && switched('claude', false, true) === 'restart'
      && switched('gpt', true, true) === 'ok' && switched('codex', false, true) === 'ok', 'a switched way of connecting waits for the reopen');
    $('firstScreen').close();
    {
      const original = S.welcome;
      S.welcome = {step: 3, work_name: '我的工作区', folder_root: 'C:/Leswi',
        work_choices: [{id: 'x', label: '保存'}, {id: 'gpt', label: '小光'}], companions: []};
      await renderGuide(); await tick();
      check($('firstScreen').textContent.includes('Work area') && $('firstScreen').textContent.includes('Companion area'),
        'the first-use guide offers both kinds of space');
      const wizard = {page: 'members', onboarding: true, work_name: '我的工作区', work_choices: S.welcome.work_choices};
      S.creation = {...wizard, kind: 'work'};
      await renderCreation(); await tick();
      check(text('firstScreenTitle') === 'New work area' && [...document.querySelectorAll('[name="wizard-member"]:checked')].length === 2
        && $('wizardBody').textContent.includes('保存'), 'the work step shows current names and allows multiple members');
      S.creation = {...wizard, kind: 'life'};
      await renderCreation(); await tick();
      check(text('firstScreenTitle') === 'New companion area' && document.querySelectorAll('[name="wizard-member"][type="radio"]').length === 2
        && $('wizardNext').disabled, 'the companion starts by choosing one member');
      S.creation = {...wizard, kind: 'work', page: 'route'};
      await renderCreation(); await tick();
      check($('wizardFiles').textContent.includes('Import files') && $('wizardAI').textContent.includes('Ask AI')
        && $('wizardSkip').textContent.includes('Skip'), 'work offers file import, AI search and a skip');
      check($('wizardFiles').textContent.includes('Chat exports from Codex, GPT, Claude, and others')
        && $('wizardAI').textContent.includes('Ask AI to help find your files')
        && $('wizardSkip').textContent.includes('You can import later from Settings'), 'work import option descriptions');
      I18N.set('zh'); await tick();
      check($('wizardFiles').textContent.includes('Codex、GPT、Claude 等导出的聊天'), 'work import route did not switch back');
      I18N.set('en'); await tick();
      const previousApi = api;
      const imported = {
        id: 'test-whatsapp', state: 'review', conversations: [{id: 'nora-chat', title: 'WhatsApp Chat with Nora',
          source: 'whatsapp', messages: 2, time_span: [], sample: [], speakers: ['Nora', 'Jamie']}],
        view: {card: 'nora-card', wizard_way: 'chats'},
        cards: [{id: 'nora-card', name: 'Nora', text: '<!-- leswi:structured-persona -->\n\n## Who you are\nNora\n\n<!-- /leswi:structured-persona -->',
          biography: {limits: {title: 60, text: 800, start: 60, people: 100, impact: 160, reference: 240},
            entries: [{id: 'parcel', kind: 'background', title: 'A parcel', text: 'Nora expected a parcel.', reference: ''}]}}],
        wizard_review: {id: 'nora-review', checks: ['The profile agrees with the conversation.']},
      };
      try {
        api = async path => {
          check(path === '/api/do/import_assistant_open', 'the wizard reopens the imported profile');
          return imported;
        };
        S.creation = {...wizard, kind: 'life', route: 'files', pending_card: true, page: 'pick'};
        await renderCreation(); await tick();
        check($('wizardBody').querySelector('p').textContent ===
          'Select the chats you want to bring in. After selecting a chat, confirm which speaker is the character and which is you.',
          'the imported chat and speaker selection instructions are English');
        S.creation.page = 'preview';
        await renderCreation(); await tick();
        check($('wizardBody').textContent.includes('Who you are') && !$('wizardBody').textContent.includes('leswi:structured-persona'),
          'the character card preview hides its internal markers');
        S.creation.page = 'bio';
        await renderCreation(); await tick();
        check(document.querySelector('#wizardBody summary').textContent === 'Edit entry', 'the biography edit label is English');
        const editor = $('wizardBody').querySelector('[data-bio-edit]');
        check(editor.elements.text.maxLength === 800 && editor.elements.reference.maxLength === 240,
          'the wizard biography editor uses the server character limits');
        const saved = new DOMParser().parseFromString(biographyPanel(imported.cards[0].biography), 'text/html');
        check(saved.querySelector('[data-biography-field="text"]').maxLength === 800 &&
          saved.querySelector('[data-biography-field="reference"]').maxLength === 240,
          'the saved biography editor uses the same character limits');
        S.creation.page = 'review';
        await renderCreation(); await tick();
        const result = document.querySelector('#wizardBody [data-check]');
        check(result.getAttribute('aria-label') === 'Review result 1' &&
          result.value === imported.wizard_review.checks[0], 'review labels are English and generated text stays intact');
        const running = {...imported, state: 'running', cards: [], draft_progress: {state: 'running', done: 0, total: 11}};
        api = async (path, body) => {
          if (path === '/api/do/import_assistant_open') return imported;
          if (path === '/api/do/import_assistant_view') return {};
          if (path === '/api/do/import_assistant_draft_estimate') return {
            requests: 13, chars: 166117, tokens_low: 63630, tokens_high: 215662, output_chars: 57043,
            retry_requests: 39, restarted: true, confirmation: 'approved-estimate',
          };
          if (path === '/api/do/import_assistant_draft') return running;
          if (path === '/api/do/space') return {creation: {...S.creation, page: body.page}};
          if (path === '/api/do/import_assistant_status') return {...running, draft_progress: {...running.draft_progress, done: 1}};
          throw Error('unexpected wizard request: ' + path);
        };
        S.creation.page = 'card';
        await renderCreation(); await tick();
        $('wizardAnalyze').click(); await tick();
        const usage = $('wizardApprove').closest('section').querySelector('p');
        check(usage.textContent.includes('Up to 13 requests') && usage.textContent.includes('39 requests in all') &&
          usage.textContent.includes('earlier partial progress') && usage.textContent.includes('Actual usage comes from the model.') &&
          !/[一-鿿]/.test(usage.textContent), 'the full usage estimate is English: ' + usage.textContent);
        I18N.set('zh'); await tick();
        check(usage.textContent.includes('预计最多 13 次请求'), 'the usage estimate switches back to Chinese');
        I18N.set('en'); await tick();
        $('wizardApprove').click(); await tick();
        check(text('wizardReading') === 'Reading batch 1 of 11', 'the initial reading status is English');
        await new Promise(r => setTimeout(r, 900));
        check(text('wizardReading') === 'Reading batch 2 of 11' && $('wizardReadingBar').value === 1,
          'the polled reading status stays English and updates alongside the progress bar');
        I18N.set('zh'); await tick();
        check(text('wizardReading') === '正在阅读第 2 批，共 11 批', 'the polled reading status switches back to Chinese');
        I18N.set('en'); await tick();
      } finally { api = previousApi; }
      $('firstScreen').close();
      activeWizard.close(); activeWizard = null; S.creation = null;
      S.welcome = original;
    }
    {
      const previousApi = api, nativeConfirm = window.confirm, prompts = [], actions = [];
      const estimate = {requests: 13, chars: 166117, tokens_low: 63630, tokens_high: 215662,
        output_chars: 57043, retry_requests: 39, restarted: true, confirmation: 'approved-estimate'};
      const stage = {id: 'legacy-import', state: 'review', helper: 'gpt', members: {}, cards: [], dialogue: [],
        conversations: [{id: 'chat', title: 'Nora', source: 'whatsapp', time_span: [], sample: [],
          speakers: ['Nora', 'Jamie'], messages: 2}]};
      window.confirm = message => { prompts.push(message); return false; };
      api = async path => {
        const action = path.replace('/api/do/', '');
        actions.push(action);
        if (action.endsWith('_estimate')) return estimate;
        if (action === 'import_assistant_open') return stage;
        if (action === 'chat_import_status') return {imports: []};
        if (action === 'chat_import_profile') return {title: 'Nora', traits: [], trait_conflicts: [], entries: [], can_draft: true};
        throw Error('unexpected draft confirmation request: ' + path);
      };
      try {
        for (const [open, button, action, en, zh] of [
          [() => openPersonaBiography('card', 'Nora'), 'biographyRedraft', 'persona_biography_estimate',
            'Regenerating the biography keeps locked entries.', '重新生成生平会保留已锁定的条目。'],
          [() => openImportAssistant(S.space.id, 'work'), 'importDraft', 'import_assistant_draft_estimate',
            'draft a character card?', '确认将所选聊天交给已连接的成员分批阅读并起草角色卡？'],
          [() => openChatImport('gpt', 'Nora', 1), 'draftOriginalProfile', 'chat_import_profile_estimate',
            'read the chats in batches and draft?', '确认用陪伴成员的模型分批阅读并起草？'],
        ]) {
          await open();
          for (const [language, question] of [['en', en], ['zh', zh]]) {
            I18N.set(language);
            actions.length = 0;
            await $(button).onclick();
            const message = prompts.pop() || '';
            const usage = language === 'en'
              ? ['Up to 13 requests', '39 requests in all', 'earlier partial progress', 'Actual usage comes from the model.']
              : ['预计最多 13 次请求', '最坏情况共 39 次请求', '这次从头读', '实际用量以模型回执为准。'];
            check([...usage, question].every(part => message.includes(part)) &&
              (language === 'zh' || !/[一-鿿]/.test(message)), button + ' confirmation (' + language + '): ' + message);
            check(actions.join() === action && !$(button).disabled, button + ' cancellation must leave drafting available');
          }
        }
      } finally {
        api = previousApi;
        window.confirm = nativeConfirm;
        closeBeside({target: $('modal')});
        I18N.set('en');
      }
    }
    {
      const saved = {state: S, api, refresh, fetch: window.fetch, thread: [...$('thread').childNodes], lane};
      const appearance = {members: ['gpt']}, changes = [];
      $('thread').replaceChildren(); lane = '';
      S = {...S, welcome: {step: 4}, appearance: null, avatar_members: [{id: 'gpt', label: '小光', avatar: ''}]};
      let nameError = true;
      api = async (path, body) => {
        if (path === '/api/do/member_name') {
          if (nameError) throw new Error('名字已被用过');
          changes.push(body.name);
          return {};
        }
        if (body.do === 'done') return {welcome: null, appearance, first_chat: null};
        check(body.do === 'confirm_appearance', 'unexpected guide action');
        changes.push('confirmed');
        return {welcome: null, appearance: null, first_chat: {kind: 'work'}};
      };
      window.fetch = async (url, options) => {
        if (!url.startsWith('/api/avatar?')) return saved.fetch(url, options);
        check(url.includes('/api/avatar?member=gpt&space=') && options.body.name === 'portrait.png', 'avatar upload did not reach the member');
        changes.push('avatar');
        return {ok: true};
      };
      refresh = async () => {};
      await finishGuideChat(await act('welcome', {do: 'done'})); await tick();
      const form = $('guideAppearance'), name = form.querySelector('[type="text"]');
      check($('firstScreen').open && !$('firstChat') && name.value === '小光'
        && text('guideAppearanceSkip') === 'Keep current appearance', 'appearance must come before the greeting');
      name.value = '小雨';
      const files = new DataTransfer();
      files.items.add(new File(['test'], 'portrait.png', {type: 'image/png'}));
      form.querySelector('[type="file"]').files = files.files;
      form.requestSubmit(); await tick();
      check($('firstScreen').open && !$('guideAppearanceError').hidden && !changes.length, 'failed name must leave the dialog open');
      nameError = false;
      form.requestSubmit(); await tick();
      check(!$('firstScreen').open && $('firstChat') && changes.join(',') === '小雨,avatar,confirmed', 'appearance save before the first chat');
      $('firstChat').remove(); S.appearance = appearance;
      showFirstScreen(); await $('guideAppearanceSkip').onclick();
      check(!$('firstScreen').open && changes.join(',') === '小雨,avatar,confirmed,confirmed', 'reopen unfinished confirmation and keep the current appearance');
      $('thread').replaceChildren(...saved.thread); lane = saved.lane;
      S = saved.state; api = saved.api; refresh = saved.refresh; window.fetch = saved.fetch;
    }
    // Codex review 2026-11-28: a key box closed by a click beside it answers no, so the guide is not left waiting
    const asked = ask('Key', 'Paste', '', true); await tick();
    closeBeside({target: $('modal')});  // what the window's mousedown on the dim backdrop calls
    check(await Promise.race([asked, new Promise(r => setTimeout(() => r('waiting'), 300))]) === null, 'a question closed beside it still waits');
    settingsTab = 'general'; delete S.welcome;
    settings.connections = [{id: 'x', label: '保存', ok: true, status: '已登录', by_key: false}];
    const item = (name, description) => ({name, description, status: '可用'});
    settings.inventory = {
      models: [item('test-model', '成员的聊天模型')],
      tools: [item('memory_search', '搜索记忆和以前的聊天')],
      skills: [{...item('保存', '全部停止'), authored: true}],
      plugins: [{...item('Example plugin', 'Queries documents'), authored: true, status: '不可用', reason: '当前空间未启用'}],
    };
    const reads = [];
    api = async (path, body) => {
      reads.push([path, body]);
      return path.startsWith('/api/settings?space=') ? settings : {};
    };
    await openSettings(); await tick();
    const pane = $('dialog');
    const inventoryNav = pane.querySelector('[data-set-nav="inventory"]');
    inventoryNav.click(); await tick();
    let inventory = pane.querySelector('[data-set-tab="inventory"]');
    check(!inventory.hidden && inventoryNav.textContent === 'Inventory' &&
      pane.querySelector('[data-set-tab="general"]').hidden, 'inventory tab did not open');
    check([...inventory.querySelectorAll('[data-inventory-group] b')].map(e => e.textContent).join('|') ===
      'test-model|memory_search|保存|Example plugin', 'four inventory groups: ' + inventory.textContent);
    check(inventory.textContent.includes('Search memories and previous chats') &&
      inventory.textContent.includes('Disabled in this space') && inventory.textContent.includes('全部停止'),
      'inventory descriptions and statuses: ' + inventory.textContent);
    check(!inventory.querySelector('button,input,select,textarea,form') &&
      reads.length === 1 && reads[0][1] === undefined, 'inventory offered or sent a write');
    // tools from one plugin fold under its name, closed; built-in tools stay one by one
    settings.inventory.tools = [item('memory_search', '搜索记忆和以前的聊天'),
      {...item('open_page', 'Open a page'), source: 'browser', authored: true},
      {...item('click', 'Click'), source: 'browser', authored: true, status: '不可用', reason: '工具已停用'}];
    await openSettings(); await tick();
    inventory = pane.querySelector('[data-set-tab="inventory"]');
    const folds = inventory.querySelectorAll('[data-inventory-group="tools"] details');
    check(folds.length === 1 && !folds[0].open && folds[0].querySelectorAll('b').length === 2
      && folds[0].querySelector('summary').textContent.replace(/\s+/g, ' ') === 'browser · 2 tools, 1 available'
      && inventory.querySelector('[data-inventory-group="tools"] > .review-item b')?.textContent === 'memory_search',
      'plugin tools fold: ' + inventory.querySelector('[data-inventory-group="tools"]').textContent.replace(/\s+/g, ' '));
    settings.inventory.plugins = [];
    await openSettings(); await tick();
    inventory = pane.querySelector('[data-set-tab="inventory"]');
    const empty = inventory.querySelector('[data-inventory-group="plugins"]');
    check(!inventory.hidden && empty.textContent.trim() === 'None yet', 'empty inventory group');
    I18N.set('zh'); await tick();
    check(empty.textContent.trim() === '暂无', 'empty inventory group in Chinese');
    I18N.set('en'); await tick();
    pane.querySelector('[data-set-nav="general"]').click();
    check(!/[一-鿿]/.test(ours(pane)), 'Chinese left in the settings: ' + ours(pane).replace(/\s+/g, ' ').match(/.{0,40}[一-鿿].{0,40}/)?.[0]);
    const kept = [...pane.querySelectorAll('[data-i18n-skip]')].map(n => n.textContent.trim());
    for (const want of ['保存', '全部停止', '全部停止\n删除', '设置', '删除', '第 3 次'])
      check(kept.includes(want), 'skill or plugin text not kept as written: ' + want + ' / ' + kept.join('|'));
    check(pane.textContent.includes('Recorded now: 保存 Tools 第 3 次, Model 保存') && pane.textContent.includes('11-19 21:17 before upgrade'), 'about / backups: ' + pane.textContent.replace(/\s+/g, ' ').match(/Recorded now.{0,40}/)?.[0]);
    // a persona brought in from another program: her words stay as written, and the model she borrows is a pick
    check(pane.textContent.includes('Model from') && pane.textContent.includes('(not picked yet; she cannot speak)')
      && pane.textContent.includes('陪伴'), 'a card from elsewhere in the settings: ' + pane.textContent.replace(/\s+/g, ' ').match(/Model from.{0,60}/)?.[0]);
    const settingsSpace = S.space;
    const writes = [];
    api = async (path, body) => {
      if (path === '/api/do/standing') { writes.push(body); throw new Error('空间状态已变化，请确认当前空间后重试。'); }
      throw new Error('设置不应重新载入');
    };
    $('standingText').value = '还没存下的约定';
    await $('saveStanding').onclick();
    check(writes.length === 1 && writes[0].space === settingsSpace.id && writes[0].texts[0] === '还没存下的约定',
          '保存约定没有带上编辑它的空间');
    check($('standingText').value === '还没存下的约定', '保存被拒后，用户的输入丢了');
    S.space = {id: 'another', name: '另一个空间'};
    await $('saveStanding').onclick();
    check(writes.length === 1, '切到别的空间后，旧设置仍发出了保存请求');
    const buttons = [];
    api = async (path, body) => {
      if (path.startsWith('/api/settings')) return settings;
      buttons.push([path, body]);
      return {dropped: 1, usage: 0};
    };
    await $('defaultDrawer').onchange({target: $('defaultDrawer')});
    const cleaning = $('galleryClean').onclick();
    pane.querySelector('.actions .primary').click();
    await cleaning;
    check(buttons.length === 2 && buttons[0][1].space === settingsSpace.id &&
      buttons[1][0] === '/api/do/gallery' && buttons[1][1].do === 'clean' && buttons[1][1].space === settingsSpace.id,
      '旧设置的默认画手或清理确认被改派到了新空间');
    const gallery = document.createElement('div');
    const picture = {id: 2, task: 1, version: 1, full: true, favorite: false, days_left: 10, subject: '图', url: '/api/gallery/2?space=a'};
    gallery.innerHTML = galleryHtml([picture, {...picture, url: '/api/gallery/2?space=another'}]);
    document.body.append(gallery); wireGallery(gallery);
    const figures = gallery.querySelectorAll('figure');
    api = async (path, body) => {
      buttons.push([path, body]);
      return body.do === 'favorite' ? {item: {...picture, favorite: true}} : {id: 'reuse-a', name: 'a.png'};
    };
    await figures[0].querySelector('[data-g="favorite"]').onclick();
    await figures[0].querySelector('[data-g="reuse"]').onclick();
    check(buttons.slice(2).every(([, body]) => body.space === 'a') &&
      figures[0].querySelector('[data-g="favorite"]').dataset.on === '0' &&
      figures[1].querySelector('[data-g="favorite"]').dataset.on === '1',
      '同编号画廊按钮或回显串到了另一空间');
    check(pendingBySpace.get('a')?.some(x => x.id === 'reuse-a') && !pending.some(x => x.id === 'reuse-a'),
      '用旧图继续的附件出现在新空间输入框');
    pendingBySpace.delete('a'); gallery.remove();
    S.space = settingsSpace;
    pane.querySelector('[data-close]')?.click();
    const teamActions = [];
    api = async (path, body) => { teamActions.push([path, body]); return {}; };
    const teamPlan = {id: 'test-team', team_plan: true, reply_id: 901, member: 'x', label: '接力', relay_items: [
      {编号: 'A', 成员: 'x', 验收人: 'y', 做什么: '整理资料', 文件: ['a.txt']},
      {编号: 'B', 成员: 'y', 验收人: 'x', 做什么: '独立检查', 文件: ['b.txt']},
      {编号: 'C', 成员: 'x', 验收人: 'y', 做什么: '汇总', 等谁: ['A', 'B']},
    ]};
    buildCard(teamPlan);
    const team = document.querySelector('[data-build="test-team"]');
    await tick();
    const steps = [...team.querySelectorAll('li')].map(li => li.textContent.replace(/\s+/g, ' '));
    check(steps.length === 3 && steps[0].includes('Reviewer') && steps[0].includes('a.txt') &&
      steps[1].includes('No prerequisites') && steps[2].includes('After approval of A、B'), 'team plan shows owners and dependencies');
    team.style.width = '274px';
    check(team.scrollWidth === team.clientWidth && getComputedStyle(team.querySelector('ol')).whiteSpace === 'normal',
      'a narrow plan fits the window without preserving template spacing');
    check(teamActions.length === 0 && team.querySelector('[data-yes]').textContent === 'Approve and start',
      'team plan waits for approval');
    await team.querySelector('[data-yes]').onclick();
    check(JSON.stringify(teamActions) === JSON.stringify([['/api/do/build_answer',
      {space: settingsSpace.id, id: 'test-team', accept: true}]]), 'team plan uses the existing approval action');
    team.remove();
    const teamChoice = {id: 'test-team-choice', reply_id: 900, team_choice: {question: '用哪种语言？',
      options: [{label: '中文', detail: '中文交付'}, {label: '英文', detail: '英文交付'}]}};
    const languageReply = messageEl({id: teamChoice.reply_id, member: 'x', text: '选择汇总语言。'});
    $('thread').append(languageReply);
    buildCard(teamChoice);
    const choice = document.querySelector('[data-build="test-team-choice"]');
    check(choice.querySelectorAll('[data-team-option]').length === 2 &&
      choice.querySelector('[data-team-custom]'), 'team choice shows alternatives and a custom answer');
    const [chinese, english] = choice.querySelectorAll('[data-team-option]');
    choice.style.width = '480px';
    check(chinese.getBoundingClientRect().top === english.getBoundingClientRect().top &&
      chinese.textContent.includes('中文交付'), 'wide options sit side by side and their details are clickable');
    choice.style.width = '274px';
    check(chinese.getBoundingClientRect().bottom < english.getBoundingClientRect().top &&
      choice.scrollWidth === choice.clientWidth, 'narrow options stack without squeezing the buttons');
    await choice.querySelector('[data-team-option="0"]').onclick();
    check(JSON.stringify(teamActions[1]) === JSON.stringify(['/api/do/team_answer',
      {space: settingsSpace.id, id: 'test-team-choice', index: 0}]), 'team choice submits selection without approving work');
    languageReply.remove();
    api = realApi;
    window.I18N?.set('zh'); await tick(); working = workingNow();
    check(sendTo.textContent === '将发给：保存、删除，各答一遍（按窗口的回答方式）' && row.querySelector('small').textContent === '第 3 次 · 低', 'goes to / member row not back in Chinese: ' + sendTo.textContent);
    check(working.textContent ===`保存 正在改项目：先核对；删除 · 已用时 1 分 ${working.textContent.match(/1 分 (\d+) 秒/)?.[1]} 秒 · 最近活动：读 保存；删除.py · 2 分钟没有收到可显示的新活动`,
      'life working line not back in Chinese: ' + working.textContent);
    check([...$('thread').children].slice(before).map(n => n.textContent).join('\n') === ['保存 在翻记忆：打开 第 3 章、第 5 章；搜索 “保存；删除、设置”；读技能 删除（请求有问题：不认识的取记忆项：删除）',
      '保存 在翻记忆：取图 画廊7 图12-1；按描述找 “第 3 章”、“删除”（请求有问题：“第 3 次”' + PICTURE_ADVICE + '）', '保存 在翻记忆：取图 （请求有问题：取图的写法不对。）',
      '本轮翻开：第 3 章、第 5 章（预先找相关没赶上，等待 2000 毫秒）', '本轮检索 #4（预先找相关赶上了，等待 3 毫秒）\n保存 · 工作：第 3 章、原话 #5 · 家园（换边带一句）：无章节或旧原话',
      '本轮 #4 · 未确认送达 保存\n检索 · 工作：第 3 章\n拟递送 · 陪伴区：原话 #5', '保存 的内部意见（只在开发者模式显示；原样存下，只有她自己能看）：\n删除'].join('\n'),
      'developer lines not back in Chinese: ' + [...$('thread').children].slice(before).map(n => n.textContent).join(' | '));
    check(devBox.textContent.includes('第 3 次（3 句）') && devBox.textContent.includes('2 · 5.0 分') && devBox.textContent.includes('现在用的：第 3 次（CPU）'), 'developer settings not back in Chinese');
    S.life = false; S.dev = false; window.I18N?.set('en'); await tick();
    const progressApi = api;
    api = async (...args) => args[0] === '/api/do/progress' ? S.progress : progressApi(...args);
    const liveCard = member => $('progressMembers').querySelector(`[data-card="${member}"]`);
    try {
      // A progress poll replaces its cards. Check the visible replacements when switching back.
      ProgressUI.setState(S);
      const previousCard = liveCard('x');
      await ProgressUI.fetchProgress(true); await tick();
      check(!previousCard.isConnected && liveCard('x').querySelector('.progress-why').textContent === 'Why: 保存',
        'the progress poll must replace the card in English');
      window.I18N?.set('zh'); await tick();
      check($('newSpace').title === '新建空间' && early.textContent === '设置', 'window.I18N.set did not switch back');
      check(help.textContent.startsWith('真实花费'), 'wrapped help text not switched back');
      const current = liveCard('x'), currentBackend = liveCard('y');
      check(current.querySelector('.progress-why').textContent === '为什么：保存' && current.querySelector('.progress-doing').textContent === run.activity && $('workingBar').querySelector('[data-goto="x"]').title === '先核对；删除',
        'the panel did not switch back: ' + current.querySelector('.progress-why').textContent);
      check(currentBackend.querySelector('.progress-doing').textContent === BACKEND_RUN.activity
        && [...currentBackend.querySelectorAll('.progress-log p')].every((p, i) => p.textContent.endsWith(BACKEND_RUN.activities[BACKEND_RUN.activities.length - 1 - i].activity)),
        'the backend lines did not switch back: ' + currentBackend.querySelector('.progress-doing').textContent);
    } finally { api = progressApi; }
    const plannerReplies = [{id: 900, member: 'x', text: '请选择语言。'},
      {id: 901, member: 'x', text: '分工已经排好。'}, {id: 902, member: 'y', text: '后来的一条消息。'}];
    plannerReplies.forEach(reply => add(messageEl(reply)));
    onEvent('build_request', teamChoice);
    check($('thread').querySelector('[data-message-id="900"] [data-team-option]'), 'choice stays with its own reply after later messages');
    S.build_requests = [teamPlan];
    api = async path => path.startsWith('/api/messages?') ? plannerReplies : [];
    await loadThread();
    onEvent('build_request', teamPlan);
    check($('thread').querySelector('[data-message-id="901"] [data-build="test-team"] [data-yes]') &&
      document.querySelectorAll('[data-build="test-team"]').length === 1, 'reload keeps one start button under the planning reply');
    S.progress = {members: [{member: 'x', label: '保存', busy: true, execution: run}], executions: [run]};
    ProgressUI.setState(S);
    onEvent('working', {member: 'x', execution: 'starting-review', lane: '测试2', task: '独立验收'});
    let starting = $('progressMembers').querySelector('[data-execution="starting-review"]');
    check(starting?.textContent.includes('正在准备') && $('progressMembers').querySelectorAll('[data-card="x"]').length === 2,
      'a newly assigned review should show its member before polling');
    check(starting.querySelector('[data-stop]')?.dataset.stop === 'starting-review'
      && starting.dataset.execution === 'starting-review', 'a transitional stop must target only its own new execution');
    ProgressUI.setState(S);
    check($('progressMembers').querySelector('[data-execution="starting-review"]'), 'an older snapshot must not erase the new card');
    const fetchProgress = ProgressUI.fetchProgress;
    ProgressUI.fetchProgress = () => {};
    onEvent('member_call_started', {member: 'x', execution: 'starting-review'});
    ProgressUI.fetchProgress = fetchProgress;
    starting = $('progressMembers').querySelector('[data-execution="starting-review"]');
    check(starting?.textContent.includes('正在思考'), 'only a confirmed connector call changes the transitional status');
    onEvent('free', {member: 'x', execution: 'starting-review', still_busy: true});
    check(!$('progressMembers').querySelector('[data-execution="starting-review"]') &&
      $('progressMembers').querySelector('[data-execution="e9"]'), 'leaving the review must keep the original member card');
    // Missing CLI guidance: real connect dialog, both languages, no real login, key or external browser.
    const connectApi = api, installRequests = [], connectLanguage = I18N.choice, connectLocation = location.href;
    api = async (path, body) => { installRequests.push({path, body}); return {ok: true}; };
    for (const language of ['zh', 'en']) {
      I18N.set(language); await tick();
      for (const id of ['codex', 'claude']) {
        const member = {id, label: id === 'codex' ? 'Codex' : 'Claude', key_hint: id === 'codex'
          ? '在 platform.openai.com 创建的 API 密钥，以 sk- 开头' : '在 console.anthropic.com 创建的 API 密钥，以 sk-ant- 开头'};
        for (const status of ['未安装', '未登录', '已登录', '检查中']) {
          openConnect({...member, status, ok: status === '已登录' ? true : false}); await tick();
          const link = $('wayInstall'), dialogText = text('dialog');
          check(Boolean(link) === (status === '未安装'), `${id}/${status}/${language}: install visibility`);
          if (!link) continue;
          const url = id === 'codex' ? 'https://developers.openai.com/codex/cli/' : 'https://code.claude.com/docs/en/setup';
          check(link.href === url && link.textContent.includes(url), `${id}: visible official URL`);
          check(link.textContent.includes(language === 'en' ? 'Official installation guide (opens in your browser)' : '官方安装说明（在浏览器中打开）'), 'install label translated');
          check(language !== 'en' || !/[一-鿿]/.test(dialogText), `connect dialog has untranslated text: ${dialogText}`);
          check(dialogText.includes(id === 'claude'
            ? (language === 'en' ? 'Sign in installs it first. A key needs no install.' : '点登录会先自动装好；用密钥不用装。')
            : (language === 'en' ? 'Sign in installs it first. A key also needs it installed.' : '点登录会先自动装好；用密钥也要先装好它。')), 'member-specific install requirement');
          for (const type of ['click', 'auxclick']) {
            const event = new MouseEvent(type, {button: type === 'auxclick' ? 1 : 0, bubbles: true, cancelable: true});
            check(!link.dispatchEvent(event), 'external link default navigation not prevented'); await tick();
            const last = installRequests.at(-1);
            check(last.path === '/api/do/member_install' && last.body.member === id && last.body.space === S.space.id,
              'install click did not use the backend action');
            check(location.href === connectLocation && !$('modal').hidden, 'install click navigated away or closed the dialog');
          }
        }
      }
      openConnect({id:'codex', label:'Codex', status:'未安装', by_key:true, key_hint:''}); await tick();
      check($('wayInstall') && $('wayKeyBox') && !$('wayPlanBox'), 'Codex by key still needs its CLI');
      openConnect({id:'claude', label:'Claude', status:'已登录', by_key:true, ok:true, key_hint:''}); await tick();
      check(!$('wayInstall') && !$('dialog').textContent.includes('code.claude.com'), 'Claude by key must not ask for an install');
    }
    // User 2026-12-05: a link in a message goes to the default browser through the backend, not a bare Edge window.
    const chatLinks = document.createElement('div');
    chatLinks.innerHTML = inline('[看看](https://example.com/x?y=1)') + `<a href="${location.origin}/inside" target="_blank">本机</a>`;
    document.body.append(chatLinks);
    const [outside, inside] = chatLinks.querySelectorAll('a');
    for (const [type, button] of [['click', 0], ['auxclick', 1]]) {
      const before = installRequests.length;
      check(!outside.dispatchEvent(new MouseEvent(type, {button, bubbles: true, cancelable: true})), 'chat link default not prevented'); await tick();
      check(installRequests.length === before + 1 && installRequests.at(-1).path === '/api/do/open_link'
        && installRequests.at(-1).body.url === 'https://example.com/x?y=1', 'chat link not handed to the backend once');
    }
    const quiet = installRequests.length;
    outside.dispatchEvent(new MouseEvent('auxclick', {button: 2, bubbles: true, cancelable: true}));
    let insideTaken = null;  // read after the document listener, then stop the test page from opening it
    const stopInside = e => { insideTaken = e.defaultPrevented; e.preventDefault(); };
    window.addEventListener('click', stopInside);
    inside.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
    window.removeEventListener('click', stopInside);
    check(insideTaken === false, 'own-origin link was taken over');
    await tick();
    check(installRequests.length === quiet && location.href === connectLocation, 'right click or own-origin link reached open_link');
    const linkApi = api;  // Codex 12-05 review: both refusals of a chat link reach an English window translated
    for (const [error, shown] of [['只能打开 http 或 https 网址。', 'Only http or https links can be opened.'],
                                  ['没能打开浏览器，请复制网址到浏览器打开。', 'Could not open your browser. Copy the link into your browser instead.']]) {
      api = async () => { throw new Error(error); };
      outside.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true})); await tick();
      check($('toast').textContent.includes(shown) && location.href === connectLocation, `chat link failure not translated: ${$('toast').textContent}`);
    }
    api = linkApi;
    chatLinks.remove();
    api = async () => { throw new Error('没能打开浏览器，请复制安装网址到浏览器打开。'); };
    openConnect({id:'claude', label:'Claude', status:'未安装', key_hint:''}); await tick();
    await $('wayInstall').onclick(new MouseEvent('click', {cancelable:true})); await tick();
    check($('toast').textContent.includes('Could not open your browser.') && !$('modal').hidden && $('wayInstall'), 'browser failure not translated or fallback URL lost');
    $('dialog').querySelector('[data-close]').click(); api = connectApi; I18N.set(connectLanguage); await tick();
    // GPT's sign-in from the guide (user 2026-11-28: the box closed at once and the guide was back, no browser seen):
    // the box stays and shows how it goes, closes once she is in, and only then the guide comes back
    {
      const keepRefresh = refresh, keepRender = renderGuide, keepWelcome = S.welcome, keepApi = api;
      let backs = 0, logins = [], answer = null; refresh = async () => {}; renderGuide = async () => { backs++; }; S.welcome = {step: 2};
      // the request answers only when the test says so: events can come before it (Codex 11-28 review)
      api = (path, body) => path.startsWith('/api/do/login') ? (logins.push(body), new Promise((ok, no) => { answer = {ok, no}; })) : Promise.resolve({ok: true});
      const gpt = {id: 'gpt', label: 'GPT', status: '未登录', ok: false, key_hint: ''};
      if (!S.members.some(m => m.id === 'gpt')) S.members = [...S.members, {...gpt}];
      I18N.set('en'); await tick();
      guideAway(() => openConnect(gpt)); await tick();
      $('wayPlan').onclick(); await tick();
      const ticket = logins[0]?.ticket;
      check(logins.length === 1 && logins[0].member === 'gpt' && ticket && !$('modal').hidden && $('loginWait')?.dataset.ticket === ticket,
        'GPT sign-in box closed right away or waits on no ticket: ' + text('dialog'));
      check(!/[一-鿿]/.test(text('dialog')), 'sign-in wait has untranslated text: ' + text('dialog'));
      // a text the first wait line never has (Codex 11-28: that line already says ChatGPT, so a lost step passed)
      onEvent('login_step', {member: 'gpt', ticket, text: 'early-step-7f3'}); await tick();
      check($('loginWait').textContent === 'early-step-7f3', 'a step before the request answered was lost: ' + $('loginWait').textContent);
      const shown = $('loginWait').textContent;
      onEvent('login_step', {member: 'claude', ticket: 'claude-1', text: '已打开 Claude 的官方登录窗口，完成后回到这里。'});
      onEvent('notice', {text: 'ChatGPT 的通知，和这次登录无关。'}); await tick();
      check($('loginWait').textContent === shown, 'another sign-in or a plain notice wrote into the box: ' + $('loginWait').textContent);
      answer.ok({ok: true}); await tick();
      check($('loginWait')?.textContent === shown, 'the late answer changed the box');
      await new Promise(r => setTimeout(r, 900));
      check(backs === 0 && !$('modal').hidden, 'guide came back while the sign-in was still going');
      onEvent('status', {member: 'gpt', ok: true, text: '已登录'}); await tick();
      check(!$('modal').hidden, 'a status alone closed the box: only this sign-in ends it');
      // from the life area she is not in S.members: the box still closes (Codex 11-28)
      const keepMembers = S.members; S.members = S.members.filter(m => m.id !== 'gpt');
      onEvent('login_step', {member: 'gpt', ticket, ok: true, done: true}); await tick();
      S.members = keepMembers;
      await new Promise(r => setTimeout(r, 900));
      check($('modal').hidden && backs === 1, 'signed in, but the box stayed or the guide did not come back: ' + backs);
      // an error before the request answers shows in the box, with a way to ask again; a late answer
      // after the box was closed and another opened leaves that one alone
      logins = []; openConnect({id: 'claude', label: 'Claude', status: '未登录', ok: false, key_hint: ''}); await tick();
      $('wayPlan').onclick(); await tick();
      const second = logins[0].ticket;
      // a failed start offers only a new sign-in, with its reason kept (Codex 11-28: "check again" cannot reopen her window)
      onEvent('login_step', {member: 'claude', ticket: second, text: 'Claude 登录没有完成：找不到命令'});
      onEvent('login_step', {member: 'claude', ticket: second, done: true, failed: true}); await tick();
      check(!$('loginRetry').hidden && $('loginAgain').hidden && $('loginWait').textContent.includes('did not finish'),
        'a failed sign-in lost its reason or offers only a look: ' + text('dialog'));
      $('loginRetry').onclick(); await tick();
      check(logins.length === 2 && !logins[1].check && logins[1].again === true && logins[1].ticket !== second && $('loginWait').dataset.ticket === logins[1].ticket, 'sign in again sent no sign-in');
      check(!logins[0].again, 'the first sign-in asked to replace one still waiting');
      const third = logins[1].ticket;
      check($('loginRetry').hidden, 'sign in again shown before anything was heard');
      onEvent('login_step', {member: 'claude', ticket: third, text: 'Claude 装了 15 分钟还没装完。看一眼安装窗口；要重新装，先关掉那个窗口，再点「重新登录」。', retry: false}); await tick();
      check($('loginRetry').hidden && $('loginWait').textContent.includes('close that window'), 'the reopened box lost the install warning: ' + text('dialog'));
      // a reopened box following a sign-in still waiting on her window: that window may be closed, so it can start over
      onEvent('login_step', {member: 'claude', ticket: third, text: 'Claude 的登录还在进行，在已经打开的窗口里登完就行。', retry: true}); await tick();
      check(!$('loginRetry').hidden && $('loginAgain').hidden, 'a followed sign-in offers no way to start over: ' + text('dialog'));
      // ran out of time: she may be in already (check once) or closed the window (sign in again)
      onEvent('login_step', {member: 'claude', ticket: third, text: '还没查到 Claude 登上。登好了的话，点「再查一次」；登录窗口关掉了，就点「重新登录」。', done: true}); await tick();
      check(!$('loginAgain').hidden && !$('loginRetry').hidden && !/[一-鿿]/.test(text('dialog')), 'no way to ask again, or untranslated: ' + text('dialog'));
      $('loginAgain').onclick(); await tick();
      check(logins.length === 3 && logins[2].check === true && $('loginWait').dataset.ticket === logins[2].ticket, 'check again sent no check');
      $('dialog').querySelector('[data-close]').click(); await tick();
      dialog('<h2>Other</h2><p id="otherBox">x</p><div class="actions"><button data-close>OK</button></div>'); await tick();
      answer.no(new Error('boom')); await tick();
      onEvent('login_step', {member: 'claude', ticket: logins[2].ticket, ok: true, done: true}); await tick();
      check($('otherBox') && !$('modal').hidden, 'a late sign-in answer touched another box');
      $('dialog').querySelector('[data-close]').click(); await tick();
      refresh = keepRefresh; renderGuide = keepRender; S.welcome = keepWelcome; api = keepApi;
      I18N.set(connectLanguage); await tick();
    }
    // the guide's card follows Leswi's state: a card enabled since turns it into "go to the life area", no reload
    const keepFirst = S.first_chat, keepLife = S.life, keepS = S, keepLanes = [laneSpace, draftSpace, threadNeedsRefresh];
    S.life = false; S.first_chat = {kind: 'life', life: null}; showFirstChat(false);
    const noCompanion = $('firstChat')?.querySelector('h2')?.textContent;
    laneSpace = draftSpace = S.space.id; threadNeedsRefresh = false;  // the same space, no chat reload: as on a tick
    try { await showSpace(Object.assign({modes: []}, S, {first_chat: {kind: 'life', life: 'life-x'}})); }
    catch (e) { check(false, 'showSpace on the test state: ' + e.stack); }
    check($('firstChat') && $('firstChat').querySelector('h2')?.textContent !== noCompanion
      && $('firstChat').dataset.shows === JSON.stringify({kind: 'life', life: 'life-x'}), 'greeting card stayed old: ' + $('firstChat')?.textContent);
    S = keepS; ProgressUI.setState(S); [laneSpace, draftSpace, threadNeedsRefresh] = keepLanes;
    // a first line refused before it went out gives the greeting back (in an empty chat, as the guide leaves it)
    const keepThread = [...$('thread').childNodes]; $('thread').replaceChildren();
    S.first_chat = {kind: 'work'}; showFirstChat(false);
    const keepApi = api; api = async path => { if (path.startsWith('/api/do/send')) throw new Error('refused'); return {}; };
    $('input').value = 'hello'; await send(); await tick();
    const failedLine = [...$('thread').querySelectorAll('.error')].pop();
    check($('firstChat') && failedLine && $('firstChat').compareDocumentPosition(failedLine) & Node.DOCUMENT_POSITION_FOLLOWING,
      'greeting not back after a refused first line: ' + $('thread').textContent.slice(-200));
    const clearSent = () => { for (const [id, entry] of [...sending]) { entry.el.remove(); sending.delete(id); } $('firstChat')?.remove(); };
    clearSent(); showFirstChat(false);
    // ... and so does one taken in, then failing in the background before it was saved
    api = async () => ({});
    $('input').value = 'hello'; await send(); await tick();
    check(!$('firstChat'), 'greeting stayed while the first line was going out');
    onEvent('failed', {request_id: [...sending.keys()].pop(), recorded: false, text: 'boom'}); await tick();
    const lateFail = [...$('thread').querySelectorAll('.error')].pop();
    check($('firstChat') && lateFail && $('firstChat').compareDocumentPosition(lateFail) & Node.DOCUMENT_POSITION_FOLLOWING,
      'greeting not back after a first line failed in the background: ' + $('thread').textContent.slice(-200));
    // ... but not while a later line may still go out
    clearSent(); showFirstChat(false);
    $('input').value = 'one'; await send(); $('input').value = 'two'; await send(); await tick();
    onEvent('failed', {request_id: [...sending.keys()][0], recorded: false, text: 'boom'}); await tick();
    check(!$('firstChat'), 'greeting put back while a later line was still going out');
    // ... nor into a chat where a line went out already
    $('thread').replaceChildren(...keepThread); S.first_chat = {kind: 'work'};
    api = async path => { if (path.startsWith('/api/do/send')) throw new Error('refused'); return {}; };
    $('input').value = 'three'; await send(); await tick();
    check(!$('firstChat'), 'greeting put back into a chat that has lines');
    clearSent();
    api = keepApi; S.first_chat = keepFirst; S.life = keepLife;
    $('input').value = '';
    // the guide stays aside while the settings page is redrawn after a question from it (a card's first tick)
    const keepRefresh = refresh, keepRender = renderGuide, keepWelcome = S.welcome;
    let backs = 0; refresh = async () => {}; renderGuide = async () => { backs++; }; S.welcome = {step: 4};
    guideAway(() => dialog('<p>settings</p>')); await tick();
    $('modal').hidden = true; pageComing++;  // the question closed, the page is on its way back
    await new Promise(r => setTimeout(r, 1000));
    check(backs === 0, 'guide came back while the settings page was being redrawn');
    pageComing--; await new Promise(r => setTimeout(r, 1000));
    check(backs === 1, 'guide did not come back after the settings closed: ' + backs);
    const installCard = document.createElement('div');
    installCard.innerHTML = readyCard({id: 'new-install', name: '新技能', look: []});
    check(installCard.querySelector('[data-install-enable]').checked, 'new installs are not ticked by default');
    check(!(await afterInstall([{say: 'ok', skills: [{id: 'new-install', name: '新技能'}], plugins: [], all_spaces: true}],
      [{id: 'a', name: 'A'}], S.space.id)) && !$('spacesOk'), 'an all-spaces install still asks for individual spaces');
    // ... and when an install's follow-up is closed by a click beside it (as openSettings runs it), the count is freed
    backs = 0;
    guideAway(async () => {
      pageComing++;
      try {
        const asked = await afterInstall([{say: 'ok', skills: [{id: 's1', name: 'x'}], plugins: [], ticked: false}], [{id: 'a', name: 'A'}], S.space.id);
        if (asked) return dialog('<p>settings</p>');
      } finally { pageComing--; }
    });
    await tick();
    check(!!$('spacesOk'), 'install follow-up not showing');
    closeBeside({target: $('modal')}); await new Promise(r => setTimeout(r, 1000));
    check(pageComing === 0 && !$('modal').hidden && backs === 0,
      'click beside the install follow-up: count ' + pageComing + ', hidden ' + $('modal').hidden + ', backs ' + backs);
    $('modal').hidden = true; await new Promise(r => setTimeout(r, 1000));
    check(backs === 1, 'guide did not come back once after the install follow-up: ' + backs);
    // ... and two installs coming back close together ask one after the other, through the real settings page
    backs = 0;
    const keepApi2 = api;
    api = async path => path.startsWith('/api/settings') ? settings : {cards: [], installed: []};
    const installed = name => ({installed: [{say: 'ok', skills: [{id: name, name}], plugins: [], ticked: false}]});
    guideAway(() => Promise.all([openSettings(false, installed('first-x')), openSettings(false, installed('second-x'))]));
    await tick(); await tick();
    check($('spacesOk') && $('dialog').textContent.includes('first-x') && !$('dialog').textContent.includes('second-x'),
      'first install question not shown alone: ' + $('dialog').textContent.slice(0, 120));
    closeBeside({target: $('modal')}); await tick(); await tick();
    check($('spacesOk') && $('dialog').textContent.includes('second-x'),
      'second install question not shown after the first: ' + $('dialog').textContent.slice(0, 120));
    closeBeside({target: $('modal')}); await new Promise(r => setTimeout(r, 1000));
    check(pageComing === 0 && !$('modal').hidden && !$('spacesOk') && $('dialog').querySelector('[data-set-nav]') && backs === 0,
      'after both install questions: count ' + pageComing + ', hidden ' + $('modal').hidden + ', backs ' + backs);
    $('modal').hidden = true; await new Promise(r => setTimeout(r, 1000));
    check(backs === 1, 'guide did not come back once after two install questions: ' + backs);
    // The next question must wait for a confirmed selection to finish saving, even if the user clicks beside it.
    backs = 0;
    let finishSave;
    const savingSpaces = new Promise(resolve => { finishSave = resolve; });
    api = async path => path.endsWith('/skill_spaces') ? savingSpaces : path.startsWith('/api/settings') ? settings : {cards: [], installed: []};
    $('modal').addEventListener('mousedown', closeBeside);
    const clickBeside = () => $('modal').dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
    guideAway(() => Promise.all([openSettings(false, installed('saving-x')), openSettings(false, installed('waiting-x'))]));
    await tick(); await tick();
    const spaceChoice = $('dialog').querySelector('[data-new-item]');
    spaceChoice.checked = true;
    $('spacesOk').click(); await tick();
    check(spaceChoice.disabled && $('spacesOk').disabled && $('dialog').querySelector('[data-close]').disabled,
      'the install selection could still be changed or dismissed while saving');
    clickBeside(); await tick();
    check(!$('modal').hidden && $('dialog').textContent.includes('saving-x') && !$('dialog').textContent.includes('waiting-x'),
      'the next install question showed before the first selection was saved');
    finishSave({}); await tick(); await tick();
    check(!$('modal').hidden && $('spacesOk') && $('dialog').textContent.includes('waiting-x'),
      'the next install question was not visible after saving');
    clickBeside(); await tick(); await tick();
    check(pageComing === 0 && !$('modal').hidden && $('dialog').querySelector('[data-set-nav]') && backs === 0,
      'settings did not return after saving and dismissing the install questions');
    clickBeside(); await new Promise(r => setTimeout(r, 1000));
    check(backs === 1, 'guide did not come back once after saving the first install question: ' + backs);
    $('modal').removeEventListener('mousedown', closeBeside);
    api = keepApi2;
    refresh = keepRefresh; renderGuide = keepRender; S.welcome = keepWelcome; $('dialog').innerHTML = '';
    I18N.set('en');
    const addonSettings = {...lifeSettings, skills: [
      {...lifeSettings.skills[0], explain: ['它教成员做什么：全部停止', '里面有脚本，Leswi 不会运行，成员只能看。', '原作者备注。']},
      {id: 'builtin:draw', builtin: true, state: 'on', name: '画图', spaces: null,
        description: '想给用户画示意图、草图、角色、场景、图标时，写申请；花用户额度，用户点了同意、选好谁来画才画'},
    ], plugins: [...lifeSettings.plugins,
      {id: 'images2', builtin: true, state: 'on', name: 'Codex 画图（Images 2）', type: 'capability', kind: '能力·画图',
        description: 'Codex 用 OpenAI 的 Images 2（gpt-image-2）画图，走用户的订阅，不用 API。'},
    ]};
    inboxCards = [
      {id: 'staged-addon', ready: true, name: '保存.zip', look: [
        {tag: '工具插件', name: '删除', does: '全部停止', power: ['会在你的电脑上运行。', '要不要联网：要'],
          risk: ['不在推荐清单里：Leswi 没见过它，确认来源可信再装。']},
      ]},
      {id: 'staged-broken', name: '旧包.zip', ready: false, say: '这个包打不开，可能没下完，或者内容已经改过了。'},
    ];
    const unexpectedAddonActions = [];
    api = async path => {
      if (path.startsWith('/api/settings?')) return addonSettings;
      if (path === '/api/do/plugin_inbox') return {cards: inboxCards, installed: []};
      if (path === '/api/do/attention') return {};
      if (path === '/api/do/progress') return {members: []};
      if (path === '/api/do/plugin_web_known') return {services: [{name: 'PixelLab', url: 'https://test.invalid/mcp',
        key_page: 'https://test.invalid/account', does: '画像素图、角色动画、游戏地图和音效'}]};
      if (path === '/api/do/plugin_web_try') return {tools: [{name: '删除', description: '全部停止'}]};
      unexpectedAddonActions.push(path);
      throw new Error('Unexpected add-on action: ' + path);
    };
    settingsTab = 'addons'; addonsTab = 'skills';
    await openSettings(); await tick();
    const builtInSkill = $('dialog').querySelector('[data-skill-tick="builtin:draw"]').closest('.review-item');
    const stagedAddon = $('dialog').querySelector('[data-card="staged-addon"]');
    check($('dialog').querySelector('input[data-pick]').accept.split(',').includes('.md')
      && $('dialog').textContent.includes('a SKILL.md file'), 'file picker leaves out standalone skills');
    check(builtInSkill.querySelector('b').textContent === 'Draw' && builtInSkill.textContent.includes('Request approval'),
      'built-in skill display');
    check(stagedAddon.textContent.includes('Tool plugin') && stagedAddon.textContent.includes('Network access: Yes')
      && stagedAddon.querySelector('dd').textContent === '全部停止' && stagedAddon.querySelector('.add-look b').textContent === '删除'
      && $('dialog').textContent.includes('Not installed: Could not open this package.'), 'installation preview and failure');
    const pendingSkill = $('dialog').querySelector('[data-skill-tick="s"]');
    pendingSkill.click(); await tick();
    const consent = $('dialog').querySelector('p');
    check(consent.textContent.includes('What it teaches members: 全部停止') && consent.textContent.includes('Contains scripts')
      && consent.textContent.includes('原作者备注。'), 'permission explanation and authored text');
    I18N.set('zh'); await tick();
    check(consent.textContent.includes('它教成员做什么：全部停止') && consent.textContent.includes('里面有脚本'), 'permission text did not switch back');
    $('dialog').querySelector('[data-close]').click(); await tick();
    check(unexpectedAddonActions.length === 0,
      'preview or cancelling permission sent unexpected actions: ' + unexpectedAddonActions.join(', '));
    I18N.set('en'); await tick();
    const builtinPlugin = $('dialog').querySelector('[data-plugin-tick="images2"]').closest('.review-item');
    check(builtinPlugin.querySelector('b').textContent === 'Codex image generation (Images 2)'
      && builtinPlugin.textContent.includes('through your subscription'), 'built-in plugin display');
    await addWebService(); await tick();
    $('dialog').querySelector('[data-web-known]').click(); await tick();
    check(text('webHelp').includes('Go to PixelLab account page') && text('webHelp').includes('copy the API key'),
      'web service key guidance: ' + text('webHelp'));
    $('webTry').click(); await tick();
    check(text('webTools').includes('It has no free tool') && $('webTools').querySelector('.errors b').textContent === '删除'
      && text('webTools').includes('全部停止'), 'web service tool text must remain as written');
    $('dialog').querySelector('[data-close]').click(); await tick();
    $('dialog').querySelector('[data-close]').click(); await tick();
    const addonLane = lane, addonApi = api, addonWrites = [];
    const chatAddon = {...inboxCards[0], id: 'chat-addon', lane: '素材', original: 203, files: ['保存.zip', '技能.zip']};
    lane = '';
    onEvent('addon_install_card', chatAddon);
    check(!$('thread').querySelector('[data-addon-install]') && S.addon_install_cards.length === 1, 'chat add-on stays on its own lane');
    lane = chatAddon.lane;
    for (const c of S.addon_install_cards) addonInstallCard(c);
    onEvent('addon_install_card', chatAddon);
    await tick();
    const chatInstall = $('thread').querySelector('[data-addon-install="chat-addon"]');
    check($('thread').querySelectorAll('[data-addon-install]').length === 1
      && chatInstall.textContent.includes('Install plugins and skills') && chatInstall.textContent.includes('技能.zip')
      && chatInstall.textContent.includes('go ahead and install')
      && !chatInstall.querySelector('input'), 'chat add-on preview, translation and default enable');
    api = async (path, body) => {
      addonWrites.push([path, body]);
      return {id: chatAddon.id, approved: true};
    };
    chatInstall.querySelector('[data-card-install]').click(); await tick();
    check(JSON.stringify(addonWrites) === JSON.stringify([['/api/do/addon_install_answer',
      {space: S.space.id, id: chatAddon.id, approve: true}]]) && S.addon_install_cards.length === 0
      && chatInstall.textContent.includes('Installed and enabled.'), 'one approval installs and clears the chat card');
    chatInstall.remove(); api = addonApi; lane = addonLane;
    inboxCards = [];
    skillCard({id: 'fake-skill-call', member: 'gpt', label: '保存', skill: '画图', count: 2,
      request: '全部停止', pictures: ['删除.png'], drawers: [{id: 'gpt', label: '保存'}]});
    await tick();
    const skillRequest = [...document.querySelectorAll('.skill-ask')].find(card => card.textContent.includes('删除.png'));
    check(skillRequest?.textContent.includes('保存 requests permission to draw 2 images:')
      && skillRequest.textContent.includes('Earlier reference images you attached: 删除.png')
      && skillRequest.querySelector('.skill-req').textContent === '全部停止',
      'drawing skill approval and original request: ' + skillRequest?.textContent);
    skillRequest.remove();
    S.space = {...S.space, members: ['gpt']};
    api = async path => {
      if (path !== '/api/do/monthly_review') throw new Error('Unexpected monthly review action: ' + path);
      return {month: '2026-12', last: '2026-12', has_data: true, reference: {}, choices: [], entries: [{
        saved_at: '2026-12-01T12:00:00', status: 'verified', difference: [{before: '保存', after: '设置'}],
      }]};
    };
    await openMonthlyReview(); await tick();
    const monthly = $('monthlyReview'), diff = monthly.querySelector('.monthly-difference');
    check(monthly.querySelector('h2').textContent === 'Monthly changes'
      && monthly.querySelector('summary').textContent.includes('Time with you · Verified'), 'monthly review labels');
    check(diff.children[0].firstChild.nodeValue.trim() === 'Before' && diff.children[1].firstChild.nodeValue.trim() === 'After'
      && diff.querySelector('del').textContent === '保存' && diff.querySelector('ins').textContent === '设置', 'monthly review diff');
    I18N.set('zh'); await tick();
    check(monthly.querySelector('h2').textContent === '每月变化'
      && diff.children[0].firstChild.nodeValue.trim() === '之前', 'monthly review did not switch back');
    I18N.set('en'); await tick();
    $('dialog').querySelector('[data-close]').click(); await tick();
    const importCard = document.createElement('div');
    importCard.dataset.chatImportCard = 'test-result';
    importCard.innerHTML = '<div data-import-fields></div><p data-import-result></p>';
    $('thread').append(importCard);
    finishChatImportCard(S.space.id, {id: 'test-result', count: 2, existing: 1, running: true});
    await tick();
    const importResult = importCard.querySelector('[data-import-result]');
    check(importResult.textContent === 'Chats imported: 2. Already imported: 1. Organizing in the background.',
      'import result with existing chats and background work');
    I18N.set('zh'); await tick();
    check(importResult.textContent === '已导入 2 段。 已有 1 段。 正在后台整理。', 'import result did not switch back');
    importCard.remove();
    I18N.set('en'); await tick();
    // Load real voice controls after the settings fixtures, which count all API calls.
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = 'voice.js';
      script.onload = resolve;
      script.onerror = reject;
      document.head.append(script);
    });
    let voiceNeedsSetup = false;
    api = async path => {
      if (path === '/api/do/voice_config') return {enabled: false, selection: 'male_3',
        voices: {female_1: true, female_2: true, female_3: true, male_1: true, male_2: true, male_3: false},
        sensevoice: true, tts: !voiceNeedsSetup, tts_setup: voiceNeedsSetup};
      if (path === '/api/do/voice_begin') return {id: 'test-voice'};
      if (path === '/api/do/voice_cancel') return {};
      throw new Error('Unexpected voice action: ' + path);
    };
    const panel = document.createElement('div');
    panel.innerHTML = '<input id="voiceEnabled" type="checkbox"><select id="voiceSelection"></select>'
      + '<p id="voiceComponents"></p><p id="voiceInstallHelp" hidden>要使用语音回复或声音克隆，请关闭 Leswi，重新运行安装程序并勾选 Qwen3-TTS。</p>'
      + '<button id="voiceSave"></button>';
    document.body.append(panel);
    await VoiceUI.setup(panel, 'sample'); await tick();
    check($('voiceSelection').options.length === 6 && $('voiceSelection').options[0].textContent === 'Female voice 1'
      && $('voiceSelection').selectedOptions[0].textContent === 'Male voice 3 (engine not installed)'
      && text('voiceComponents') === 'Local transcription is available.',
      'voice settings labels: ' + $('voiceSelection').selectedOptions[0].textContent + ' / ' + text('voiceComponents'));
    check($('voiceInstallHelp').hidden, 'installed Qwen shows setup instructions');
    voiceNeedsSetup = true;
    await VoiceUI.setup(panel, 'sample'); await tick();
    check(!$('voiceInstallHelp').hidden && text('voiceInstallHelp') ===
      'To use spoken replies or voice cloning, close Leswi, run Setup again, and select Qwen3-TTS.',
      'missing Qwen setup instructions');
    navigator.mediaDevices.getUserMedia = async () => { throw new DOMException('', 'NotAllowedError'); };
    VoiceUI.show({id: 'sample', life: 'single'}); await tick();
    $('voiceRecord').click(); await tick();
    check(text('voiceStatus') === 'Allow microphone access in your system settings to record.', 'voice permission error');
    I18N.set('zh'); await tick();
    check(text('voiceStatus') === '没有麦克风权限，请在系统设置中允许录音。'
      && $('voiceSelection').selectedOptions[0].textContent === '男声 3（未安装）', 'voice labels did not switch back');
    panel.remove();
    settingsTab = 'general';
    let tuning = {pitch: 0, speed: 100, brightness: 0}, available = true, engineReady = true, audition, playCount = 0, pauseCount = 0;
    const NativeAudio = window.Audio;
    window.Audio = class {
      paused = true;
      ended = false;
      async play() { this.paused = false; playCount++; }
      pause() { if (!this.paused) { this.paused = true; pauseCount++; this.onpause?.(); } }
    };
    api = async (path, body) => {
      if (path.startsWith('/api/settings?')) return settings;
      if (path.endsWith('/voice_config')) return {enabled: true, selection: 'clone',
        voices: {female_1: engineReady, male_1: engineReady, clone: engineReady}, sensevoice: true, tuning, tuning_available: available};
      if (path.endsWith('/voice_tuning_preview')) { audition = body; return {audio: 'fixture'}; }
      if (path.endsWith('/voice_tuning_set')) { tuning = body.tuning; return {tuning}; }
      throw new Error('Unexpected tuning action: ' + path);
    };
    I18N.set('en'); await openSettings(); await tick();
    const group = $('voiceTuning'), pitch = group.querySelector('[name="pitch"]'), speed = group.querySelector('[name="speed"]');
    check(!group.hidden && group.querySelector('h3').textContent === 'Voice tuning for this companion'
      && text('voiceTuningSave') === 'Save tuning' && $('voiceTuningSave').disabled, 'voice tuning opens at saved values');
    pitch.value = 3; pitch.dispatchEvent(new Event('input'));
    speed.value = 85; speed.dispatchEvent(new Event('input'));
    check(speed.getAttribute('aria-valuetext') === '0.85×' && !$('voiceTuningSave').disabled, 'tuning draft and range readout');
    await $('voiceTuningPreview').onclick(); await tick();
    check(audition.selection === 'clone' && audition.tuning.pitch === 3 && audition.tuning.speed === 85
      && tuning.pitch === 0 && playCount === 1 && text('voiceTuningPreview').includes('Pause'), 'tuning preview plays the draft without saving');
    $('dialog').querySelector('[data-set-nav="members"]').click(); await tick();
    check(pauseCount === 1, 'tuning preview stops on tab change');
    $('dialog').querySelector('[data-set-nav="general"]').click(); await tick();
    await $('voiceTuningSave').onclick(); await tick();
    check(tuning.pitch === 3 && $('voiceTuningSave').disabled && text('voiceTuningStatus') === 'Voice tuning saved.', 'save tuning');
    closeBeside({target: $('modal')}); await openSettings(); await tick();
    check($('voiceTuning').querySelector('[name="pitch"]').value === '3', 'saved pitch loads after reopening');
    engineReady = false; closeBeside({target: $('modal')}); await openSettings(); await tick();
    const cloneBlocked = $('voiceTuningPreview').disabled;
    $('voiceSelection').value = 'female_1'; $('voiceSelection').dispatchEvent(new Event('change'));
    check(cloneBlocked && !$('voiceTuningPreview').disabled, 'bundled voices preview without the local engine');
    engineReady = true;
    $('voiceTuningReset').click(); await tick();
    check(tuning.pitch === 3 && $('voiceTuning').querySelector('[name="speed"]').value === '100', 'reset updates the draft before save');
    await $('voiceTuningSave').onclick(); await tick();
    check(tuning.pitch === 0 && tuning.speed === 100 && tuning.brightness === 0, 'all defaults save together');
    available = false;
    closeBeside({target: $('modal')}); await openSettings(); await tick();
    check([...$('voiceTuning').querySelectorAll('input, button')].every(control => control.disabled)
      && text('voiceTuningStatus').includes('FFmpeg'), 'missing FFmpeg disables tuning controls');
    I18N.set('zh'); await tick();
    check($('voiceTuning').querySelector('h3').textContent === '当前陪伴的调音'
      && text('voiceTuningStatus') === '本机缺少 FFmpeg，暂时无法调音。', 'tuning switches back to Chinese');
    window.Audio = NativeAudio;
    await fetch('/result', {method: 'POST', body: JSON.stringify({ok: true, checks})});
  } catch (e) {
    await fetch('/result', {method: 'POST', body: JSON.stringify({ok: false, checks, error: String(e.stack || e)})});
  }
})();
</script>'''


if __name__ == '__main__':
    unittest.main()
