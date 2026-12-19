"""Complete window, real HTTP actions and headless Edge; all records and profiles are synthetic and temporary."""
import base64
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from memorynet import attachments, chat_archive, chat_import, imported_history, life_material, life_voice, memory_tools, original_profile, own, paths, persona_biography, progress, usage_ledger, web, web_guide, web_import, worklog
from memorynet.chat_drafting import READ_GUIDE, WRITE_GUIDE
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from tests.edge_flags import HEADLESS
from tests.test_caretaker import FakeModels
from tests.test_chat_import import reading_note
from tests.test_groupchat import FakeMember
from tests.test_import_assistant import virtual_biography_reply
from tests.test_life_voice import wav
from tests.test_personacard import card_png


class ProgressWindowTests(unittest.TestCase):
    def test_complete_window_at_wide_and_narrow_sizes(self):
        for width in (1440, 760):
            with self.subTest(width=width):
                self.run_window(width)

    def test_life_prompt_details_open_on_history_live_reply_and_refresh_without_reply_timing(self):
        self.run_window(1200, life=True)

    def test_review_queue_and_missing_handoff_buttons(self):
        self.run_window(1200, reviews=True)

    def test_first_use_and_sidebar_share_the_space_wizard(self):
        self.run_window(1200, guide=True)

    def test_first_use_companion_uses_the_same_card_flow(self):
        self.run_window(760, guide='life')

    def test_companion_direct_read_edge_cases_at_narrow_size(self):
        self.run_window(760, guide='direct')

    def run_window(self, width, life=False, reviews=False, guide=False):
        edge = web.find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行完整窗口检查')
        source = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'
        with tempfile.TemporaryDirectory(prefix='leswi-progress-window-') as folder:
            root = pathlib.Path(folder)
            static = root / 'ui'
            static.mkdir()
            for name in ('index.html', 'app.js', 'imported-transcript.js', 'i18n.js', 'progress.js', 'files.js', 'brands.js',
                         'space-wizard.js', 'voice.js', 'notepad.js', 'reading.js', 'phone-link.js', 'style.css', 'icon.svg', 'icon.ico', 'icon.png'):
                shutil.copyfile(source / name, static / name)
            page = (static / 'index.html').read_text(encoding='utf-8')
            (static / 'index.html').write_text(page.replace('</body>', '<script src="check.js"></script></body>'), encoding='utf-8')
            with patch.object(web, 'STATIC', static), patch.object(paths, 'APP_DATA', root / 'app-data'), \
                 patch.object(web, 'data_dir', return_value=root / 'app-data'):
                self.check_window(edge, root, static, width, life, reviews, guide)

    def check_window(self, edge, root, static, width, life=False, reviews=False, guide=False):
        chat = GroupChat(spaces=Spaces(root / 'spaces'), members={'codex': FakeMember('Codex'), 'claude': FakeMember('Claude'),
                                                                **({'deepseek': FakeMember('DeepSeek')} if life else {})},
                         models=FakeModels(), autosave_seconds=3600)
        chat.release_home = root / 'release'
        chat.start()
        if not life and not guide:
            chat.room(chat.spaces.ensure_single('companion', '陪伴')['id'])
        app = web.WebApp(chat)
        app.upgrade_info = lambda: {'version': '测试版本', 'unreleased': 0}
        app.mark_healthy = lambda: None
        chat.on_event = lambda k, d: app.on_engine_event(k, d, chat)
        if guide:
            chat.spaces.set_guide({'step': 3, 'known_life': [], 'known_work': []})
            for member in chat.work_members:
                app.record_status(member, True, '已连接')
            exports = root / 'exports'
            exports.mkdir()
            custom_exports = root / 'other-chat-exports'
            nested = custom_exports / '2026' / '12' / '04'
            nested.mkdir(parents=True)
            (nested / 'save-184.json').write_text(json.dumps({'channel': {'name': '练习频道'}, 'messages': [
                {'author': {'name': '小云'}, 'content': '工作区的测试原话。', 'timestamp': '2026-11-26T11:25:00Z'}]},
                ensure_ascii=False), encoding='utf-8')

            release_review = threading.Event()
            hold_reading, release_reading = threading.Event(), threading.Event()

            def guide_reply(_net, member, _base, prompt, *_args, **_kwargs):
                if prompt.startswith((READ_GUIDE, WRITE_GUIDE)):
                    self.assertEqual(member, 'claude')
                    # every piece is held: a short chat is read twice, side by side (review 12-04)
                    if prompt.startswith(READ_GUIDE) and hold_reading.is_set():
                        self.assertTrue(release_reading.wait(15), '测试没有放开后台读取')
                    if '起草真实人物的生平。' in prompt:
                        self.assertIn('读出的记忆', prompt)
                        return virtual_biography_reply(event='从原话整理的事件')
                    return reading_note(prompt, '{"name":"小潮","text":"先听用户讲完。"}')
                if prompt.startswith('起草有出处的角色生平。'):
                    evidence = json.loads(prompt.split('\n', 1)[1])
                    if evidence['recognized_source'] == '《三体》':
                        self.assertEqual(evidence['public_sources'][0]['标题'], '公开资料')
                    return virtual_biography_reply(event='原作中的事件')
                if prompt.startswith('核对角色卡、生平和用户补充说明'):
                    fields = json.loads(prompt.split('\n', 1)[1])
                    more = fields['补充说明']
                    if more == '核对时暂存':
                        self.assertTrue(release_review.wait(15), '测试没有在核对时暂存')
                    return json.dumps({'checks': ['核对结果 ' + (more or '无补充')]}, ensure_ascii=False)
                if prompt.startswith('根据公开搜索资料核对角色卡。'):
                    return '{"text":"按公开资料核对后的角色设定。"}'
                request = json.loads(prompt.split('\n', 1)[1])
                if prompt.startswith('起草虚拟角色的角色卡。'):
                    self.assertEqual(member, 'claude')
                    self.assertNotIn('biography', request)
                    text = request['request'].splitlines()[-1]
                    name, origin = {'自己编的阿遥': ('阿遥', ''), '写设定：小雨': ('小雨', ''),
                                    '三体里的程心': ('程心', '《三体》'), '自己编的雾灯': ('雾灯', ''),
                                    '自己编的小帆': ('小帆', ''), '自己编的小雨': ('小雨', ''),
                                    '其实是《小王子》里的小王子': ('小王子', '《小王子》')}[text]
                    return json.dumps({'name': name, 'text': '角色设定。', 'reply': '角色卡做好了。',
                                       'recognized_source': origin}, ensure_ascii=False)
                if request['request'] == '找一段工作聊天':
                    return '{"reply":"是哪个平台的？"}'
                if request['request'] == 'Discord，练习频道':
                    self.assertEqual(request['dialogue'][-1]['text'], '是哪个平台的？')
                    return '{"reply":"我可以帮你找。","search":true,"terms":["练习频道"]}'
                if request['request'] == '读取 QQ 里和小乔的聊天':
                    self.assertIn('"direct":"","who":""', prompt)
                    return '{"reply":"请点读取按钮。","direct":"qq","who":"小乔"}'
                raise AssertionError('Unexpected import assistant request')

            def preview(platform, title):
                lines = [dict(c='private', n=title, me=mine, t=1767231000 + i,
                              x=f'{platform} 的预览原话 {i}', src=platform) for i, mine in enumerate((True, False))]
                raw = '\n'.join(json.dumps(line, ensure_ascii=False) for line in lines).encode('utf-8')
                return [(platform + '.jsonl', raw)], [{'file': title, 'reason': '测试预览提示'}]

            wechat = web_import.chat_direct
            qq = web_import.chat_qq
            catalog = [dict(id='private', title='小林', group=False, count=2),
                       dict(id='group', title='测试群', group=True, count=10),
                       *[dict(id=f'extra-{i}', title=f'其他会话 {i}', group=False, count=1) for i in range(29)]]

            def preview_qq(**options):
                if options.get('catalog'):
                    return 'qq-test', [dict(catalog[0], title='小乔')]
                files, warnings = preview('qq', '小乔')
                if guide == 'direct':
                    options['media'].rows[files[0][0]].append(('', 'image', '超出本批容量', None))
                return files, warnings

            finished, outcome = threading.Event(), []
            real_act = app.act

            def guide_act(action, body):
                if action == 'test_result':
                    outcome.append(body['result'])
                    finished.set()
                    return {'ok': True}
                if action == 'test_reopen_wizard':
                    with app.chat_imports.lock:
                        app.chat_imports.assistants.clear()
                    return {'ok': True}
                if action == 'test_release_review':
                    release_review.set()
                    return {'ok': True}
                if action == 'test_hold_reading':
                    hold_reading.set()
                    return {'ok': True}
                if action == 'test_release_reading':
                    release_reading.set()
                    return {'ok': True}
                if action == 'test_companions':
                    return {'members': sorted(chat.companions)}
                return real_act(action, body)

            app.act = guide_act
            png_card = card_png({'name': '图片角色', 'description': '她的头像随角色卡一起导入。'})
            script = GUIDE_CHECK.replace('__PNG_CARD__', base64.b64encode(png_card).decode('ascii'))
            script = script.replace('__FIRST_LIFE__', json.dumps(guide == 'life'))
            script = script.replace('__DIRECT_ONLY__', json.dumps(guide == 'direct'))
            speech = wav(rate=24000, frames=4 * 24000)
            script = script.replace('__VOICE_WAV__', base64.b64encode(speech).decode('ascii') if guide == 'direct' else '')
            (static / 'check.js').write_text(script, encoding='utf-8')
            try:
                with (patch.object(web_guide, 'folder_root', return_value=root / 'projects'),
                      patch.object(web_import, '_search_folders', return_value=[str(exports)]),
                      patch('tkinter.filedialog.askdirectory', return_value=str(custom_exports)),
                      patch.object(life_material, 'web_results', return_value=[{'标题': '公开资料', '链接': 'https://example.test/', '摘要': '样例'}]) as lookup,
                      patch.object(wechat, 'export', side_effect=[wechat.DirectError(wechat.NOT_RUNNING),
                                                                  ('wechat-test', []), ('wechat-test', catalog),
                                                                  ([], [{'file': '小林', 'reason': '测试空预览提示'}]),
                                                                  ('wechat-test', catalog), preview('wechat', '小林')]) as read_wechat,
                      patch.object(qq, 'export', side_effect=preview_qq) as read_qq,
                      patch.object(chat_import.Imports, 'send', side_effect=guide_reply),
                      patch.object(life_voice, 'clone_runtime', return_value=True),
                      patch.object(life_voice.Engines, 'asr_ready', return_value=True),
                      patch.object(life_voice.Engines, 'hear', return_value='测试试听'),
                      patch.object(life_voice, 'synthesize_clone', return_value=speech)):
                    self.edge_check(edge, root, width, app, finished, outcome, play_audio=guide == 'direct')
                if guide == 'life':
                    self.assertEqual(chat.spaces.guide()['kind'], 'life')
                    self.assertTrue(chat.spaces.guide()['done'])
                    return
                self.assertEqual((read_wechat.call_count, read_qq.call_count), (6, 4 if guide == 'direct' else 2))
                for read, platform, title in ((read_wechat, 'wechat', '小林'), (read_qq, 'qq', '小乔')):
                    media = read.call_args.kwargs['media']
                    self.assertEqual(media.platform, platform)
                    read.assert_called_with(selected={'private': title}, scope=platform + '-test', media=media)
                if guide == 'direct':
                    return
                work = next(space for space in chat.spaces.work() if space['name'] == '历史工作区')
                app.switch_to(work['id'])
                self.assertTrue(chat_archive.search(app.view.net, '工作区的测试原话', app.view.label, owner='claude'))
                self.assertTrue(chat_archive.search(app.view.net, '第二段工作记录', app.view.label, owner='codex'))
                self.assertTrue(chat_archive.search(app.view.net, '第三段工作记录', app.view.label, owner='claude'))
                self.assertEqual(app.view.net.db.execute('SELECT COUNT(*) FROM work_imports').fetchone()[0], 3)
                self.assertEqual(app.view.label('claude'), '工作成员新名')
                self.assertTrue(app.custom_avatar('claude'))
                lookup.assert_called_once_with('程心  三体', '')
                actual = next(m for m in chat.companions if chat.label(m) == '小潮新名字')
                self.assertIn('用户已改的角色卡。', chat.companions[actual].persona.core())
                self.assertIn('用户手改的核对结果', chat.companions[actual].persona.core())
                self.assertIn('新的补充说明', chat.companions[actual].persona.core())
                album, _ = chat._photo_album(actual)
                self.assertEqual(len(album), 2)
                self.assertEqual(pathlib.Path(chat.companions[actual].persona.avatar).read_bytes(), album[0].read_bytes())
                picture = next(m for m in chat.companions if chat.label(m) == '图片角色')
                self.assertEqual(pathlib.Path(chat.companions[picture].persona.avatar).read_bytes(), png_card)
                for label in ('小潮新名字', '小雨', '小帆'):
                    companion = next(m for m in chat.companions if chat.label(m) == label)
                    app.switch_to(chat.spaces.single_of(companion)['id'])
                    self.assertTrue(chat_archive.search(app.view.net, '这是带进来的原话', app.view.label))
                store = own.store(chat.root, True)
                for label, has_bio in (('小潮新名字', True), ('程心', True), ('小王子', True), ('阿遥', False),
                                       ('小雨', False), ('小帆', False), ('上传的角色', False)):
                    companion = next(m for m in chat.companions if chat.label(m) == label)
                    folder = chat.companions[companion].persona.folder
                    with store.lock:
                        bio = persona_biography.load(store.db, persona_biography.member_key(companion, folder))
                    self.assertEqual(bool(bio), has_bio, label)
                    if label == '小潮新名字':
                        self.assertIn('用户修正的事件', {row['text'] for row in bio['entries']})
                        self.assertNotIn('keeper', {row['id'] for row in bio['entries']})
            finally:
                chat.close()
            return
        home = chat.space_id
        other = chat.spaces.create('第二个测试空间')['id']
        project = root / 'project'
        project.mkdir()
        chat.set_project(project)
        uid = chat.net.record('user', '请检查界面')
        entry = chat.busy['codex'] = {'task': '这个标题很长，需要截短显示，点开以后能读到全部内容。' * 8,
                                      'started': time.time() - 70, 'since': uid}
        chat._taken({'codex': entry})
        eid = entry['execution_id']
        progress.record(chat.net, eid, '了解情况', '正在查看：Get-Content app.js', at=time.time()-60)
        progress.record(chat.net, eid, '动手改', '正在改：app.js', {'files': ['app.js']}, at=time.time()-50)
        progress.record(chat.net, eid, '测试', '正在跑：python -m unittest', {'test': True, 'command': 'python -m unittest', 'call_id': 't'}, at=time.time()-40)
        progress.record(chat.net, eid, '动手改', '正在改：app.js', {'files': ['app.js']}, at=time.time()-30)
        # Codex's real argv form: wrapped, escaped backslashes; the card says it in words.
        progress.observe(chat.net, eid, 'codex', {'type': 'item.started', 'item': {'id': 'w', 'type': 'command_execution', 'command':
            r'''"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command "Set-Content -LiteralPath 'C:\\Users\\someone\\project\\memorynet\\webui\\app.js' -Value x"'''}})
        progress.update(chat.net, eid, kind='review')
        old = progress.create(chat.net, 'claude', str(project), '很早以前的任务', started=time.time() - 2 * 86400)
        progress.update(chat.net, old, ended=time.time() - 2 * 86400 + 60, status='完成')
        chat.relay.create(str(project), [{'member': 'codex', 'what': '第一棒'}, {'member': 'claude', 'what': '第二棒'}])
        rid = chat.net.record('ai', '完成了检查', member='claude')
        done = progress.create(chat.net, 'claude', str(project), '审核界面', kind='review', started=time.time()-20)
        progress.record(chat.net, done, '了解情况', '读文件')
        journal = worklog.Journal(chat.net, 'claude', project, chat.net.turn)
        journal.finish('完成了检查')
        progress.update(chat.net, done, reply_id=rid, chapter=journal.id)
        progress.finish(chat.net, done, '完成')
        progress.metadata(chat.net, done, reply='完成了检查', changes={'modified': ['app.js']})
        chat.keep_notice('测试发布结果：准备完成')
        chat.keep_notice('Claude 开始做 Codex 12:00 交代的事：测试派活', 'call_started')
        chat.keep_notice('软件把 Claude 的结果交回给 Codex：测试派活', 'call_started')
        if not life and not reviews:
            chat._hold_call('codex', 'claude', '测试交接', 1, note='测试待处理卡')
        usage_ledger.ensure(chat.net.db)
        usage_ledger.record(chat.net.db, 'deepseek', 'api', None, model='test')
        chat.build_requests['ask'] = {'id': 'ask', 'member': 'claude', 'label': 'Claude', 'what': '检查另一处界面',
                                       'text': '原任务', 'user_id': uid, 'files': None, 'project': str(project)}
        for request, text in [('resend', '重新送出这条'), ('delete', '删除这条')]:
            chat.interject('codex', eid, text, request)
        chat.net.db.execute("UPDATE progress_inbox SET status='待确认'")
        real_act = app.act
        finished, outcome = threading.Event(), []
        routing_can_finish = threading.Event()
        default_choose = chat.caretaker.models.chat_json

        def choose(prompt, *args, **kwargs):
            if '群聊调度员' in prompt and '这两种排版该选哪种？' in prompt:
                if not routing_can_finish.wait(10):
                    raise TimeoutError('窗口没有看到自动分派')
                return {'方式': '单人', '成员': ['claude']}
            return default_choose(prompt, *args, **kwargs)

        chat.caretaker.models.chat_json = choose

        def act(action, body):
            if action == 'test_import_calls' and life:
                return {'calls': import_send.call_count}
            if action == 'test_mark_import_wrong' and life:
                with store.lock:
                    store.db.execute("UPDATE external_memory SET memory_state='wrong',review_note='测试核对说明' WHERE title='旧流星约定'")
                    source = store.db.execute('SELECT chat FROM external_memory WHERE title=?', ('旧流星约定',)).fetchone()[0]
                    rows = original_profile.source_rows(store.db, source)
                    imported_history.collect(store.db, source, 2, {
                        '大事': [{'内容': '第一次看日出', '日期': '2026-02', '依据': [3]}],
                        '关系变化': [{'阶段': '朋友', '开始': '2026-02-03', '依据': [3]}],
                    }, [(3, *rows[2][:3])], rows)
                    imported_history.finish(store.db, source)
                return {'ok': True}
            if action == 'test_offer_chat_import':
                room = app.chat
                member = 'dafeiyu' if life else 'codex'
                original = room.net.record('user', '用本地样本演练导入', lane='' if life else '导入演练')
                files = [attachments.from_bytes(f'{name}.json', json.dumps({
                    'source': source, 'title': name, 'messages': [
                        {'speaker': '甲', 'role': 'user', 'text': '以前的提问'},
                        {'speaker': '乙', 'role': 'assistant', 'text': '本地样本：' + name}
                    ]}, ensure_ascii=False).encode('utf-8')) for name, source in [('旧记录甲', 'codex'), ('旧记录乙', 'qq')]]
                room._keep_attachments(original, files)
                with room._task_scope({member: {'since': original}}):
                    tools = memory_tools.MemoryTools(room, member)
                    rows = json.loads(tools.run('search_chat_sources', {}))['conversations']
                    result = tools.run('request_chat_import', {'conversations': [row['id'] for row in rows]})
                location = '设置 → 技能和插件 → 插件' if room.space().get('life') == 'single' else '当前聊天'
                if not result.startswith(f'已在{location}'):
                    raise ValueError(result)
                return {'ok': True}
            if action == 'test_result':
                outcome.append(body['result'])
                finished.set()
                return {'ok': True}
            if action == 'test_finish_routing':
                routing_can_finish.set()
                return {'ok': True}
            if action == 'test_wait_stopped':
                if not chat._cancel('codex').wait(10):
                    raise ValueError('五秒倒数没有触发引擎的停止事件')
                if progress.get(chat.net, eid)['status'] != '正在停止':
                    raise ValueError('停止事件没有对应到本轮执行记录')
                return {'ok': True}
            if action == 'test_finish':
                if not chat._cancel('codex').is_set():
                    raise ValueError('五秒倒数没有真正停止')
                chat._free('codex', entry)
                return {'ok': True}
            if action == 'test_offer_action_cards':
                target = root / 'other-project'
                target.mkdir(exist_ok=True)
                chat._offer_switch('claude', {'project': chat.add_project(target, '测试另一项目'), 'what': ''},
                                   '测试切换', uid)
                chat.skill_requests['test-drawing'] = {
                    'id': 'test-drawing', 'member': 'codex', 'label': 'Codex', 'skill': '画图',
                    'request': '测试绘图处理卡', 'count': 1, 'space': home,
                }
                chat.on_event('skill_request', chat.skill_requests['test-drawing'])
                ask = chat.build_requests['test-build-action'] = {
                    'id': 'test-build-action', 'member': 'claude', 'label': 'Claude',
                    'what': '测试动手卡', 'text': '原任务', 'user_id': uid, 'files': None, 'project': str(project),
                }
                chat.on_event('build_request', chat._public_build_card(ask))
                return {'ok': True}
            if action == 'test_fail':
                chat.retry_waits = ()
                chat.members['codex'].send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('模拟服务断开 <连接>'))
                chat.send('@Codex 请回答')
                return {'ok': True}
            if action == 'test_safety_block':
                with patch.object(chat.members['codex'], 'send', side_effect=progress.ToolSafetyBlocked()):
                    chat.send('@Codex 测试确认拦截', targets=['codex'])
                return {'ok': True}
            if action == 'test_take':
                current = chat.busy['codex'] = {'task': '即将完成的任务', 'started': time.time()}
                chat._taken({'codex': current})
                return {'ok': True}
            if action == 'test_uploads':
                self.assertEqual(set(app.uploads), set(app.upload_spaces))
                return sorted(item.name for item in app.uploads.values())
            if action == 'test_fail_fallback_once':
                keep = chat._keep_attachments

                def fail_second(original, items, **options):
                    chat._keep_attachments = keep
                    keep(original, items[:1], **options)
                    raise OSError('模拟转普通消息时第二件保存失败')

                chat._keep_attachments = fail_second
                return {'ok': True}
            if action == 'test_receipt_with_save_failure':
                from memorynet.progress_control import Inbox
                current = chat.busy['codex']
                execution = current['execution_id']
                chat.interject('codex', execution, '补存原件', 'retry-save',
                               uploads={'one': attachments.from_bytes('补存.txt', b'test')})
                with patch.object(chat, '_keep_attachments', side_effect=OSError('模拟保存失败')):
                    Inbox(chat, chat.net, 'codex', execution, current).delivered(['retry-save'])
                    chat._free('codex', current)
                return {'id': chat.net.db.execute("SELECT user_id FROM progress_inbox WHERE id='retry-save'").fetchone()[0]}
            if action == 'test_project':
                other_project = root / 'other-project'
                other_project.mkdir(exist_ok=True)
                if body.get('choose'):
                    chat.set_project(project if body['choose'] == 'A' else other_project)
                if body.get('remove'):
                    chat.remove_project(str(project))
                return {'current': chat.project(), 'original': str(project), 'other': str(other_project)}
            if action == 'test_work_update':
                from tests.test_worklog import PNG
                from memorynet.gpt_tools import keep_shots
                current = chat.busy['codex']['execution_id']
                token = progress.CURRENT.set((chat.net, 'codex', current))
                try:
                    record = worklog.Journal(chat.net, 'codex', project, chat.net.turn)
                    record.event('codex', {'type': 'item.completed', 'item': {
                        'type': 'agent_message', 'phase': 'commentary', 'text': body['text']}})
                    if body.get('pictures'):
                        keep_shots(record, [('截图.png', PNG, 'png')] * 2)
                finally:
                    progress.CURRENT.reset(token)
                return {'ok': True}
            if action == 'test_complete':
                current = chat.busy['codex']
                current['progress_status'] = '完成'
                chat._free('codex', current)
                return {'ok': True}
            return real_act(action, body)
        app.act = act
        script = CHECK.replace('__HOME__', json.dumps(home)).replace('__OTHER__', json.dumps(other)).replace('__LIFE__', json.dumps(chat.spaces.ensure_single('companion', '陪伴')['id'])).replace('__HOME_NAME__', json.dumps(chat.space()['name']))
        if life:
            chat._cancel('codex').set()
            chat._free('codex', entry)
            for member, label in (('dafeiyu', '大肥鱼'), ('nuomi', '糯米')):
                persona = chat.spaces.root / 'plugins' / member
                persona.mkdir(parents=True)
                (persona / 'plugin.json').write_text(json.dumps({'id': member, 'name': label, 'type': 'persona', 'model': 'deepseek'}),
                                                     encoding='utf-8')
                (persona / 'persona.md').write_text('陪伴测试', encoding='utf-8')
            chat.plugins.load()
            for member in ('dafeiyu', 'nuomi'):
                app.act('plugin_state', {'id': member, 'on': True})
            app.switch_to(chat.spaces.single_of('dafeiyu')['id'])
            app.view.net.record('ai', '升级前的回复', member='dafeiyu')
            app.view.net.record('ai', '生活区历史回复', member='dafeiyu',
                                prompt_details={'requests': 2, 'total': 1122, 'basis': 'request',
                                                'parts': {'role': 600, 'cross_memory': 100, 'other': 22}})
            store = own.of(app.view.net)
            with store.lock:
                store.db.execute('INSERT INTO life_identity_changes(member,saved_at,space,day,reason) VALUES(?,?,?,?,?)',
                                 ('dafeiyu', '2024-11-15T12:00:00+00:00', app.view.space_id, '2024-11-15', '上个月的变化'))
                from memorynet import life_experiences
                db = store.db
                history = [db.execute("INSERT INTO life_experiences(member,source,space,ref,day,at,title,status) "
                                      "VALUES('dafeiyu','user',?,?,?,?,?, 'done')",
                                      (app.view.space_id, day, f'2024-11-{day}', f'2024-11-{day}T09:00', title)).lastrowid
                           for day, title in ((12, '一起等朋友'), (13, '提前约时间'), (14, '再确认出门'))]
                self.assertTrue(life_experiences.save_growth(
                    db, 'dafeiyu', app.view.space_id, '2024-11-14',
                    ('出门前确认', '我会提前问一声。', '三次经历', None, history[2], history[:2])))
            own.claim_diary(app.view.net, 'dafeiyu', '2026-10-27')
            own.save_diary(app.view.net, 'dafeiyu', '2026-10-27', '今天看到一颗流星。')
            chat.work_members['deepseek'].reply = ('{"标题":"旧流星约定","记忆":"曾经约好看流星。","依据":[1,2],'
                                                  '"私密":true,"小结":"曾聊过看流星的约定。",'
                                                  '"大事":[{"内容":"私密档案测试","依据":[2]}],'
                                                  '"关系变化":[{"阶段":"私密关系测试","依据":[2]}],'
                                                  '"对用户的了解":{"称呼":{"内容":"阿宁","原话":1,"逐字引用":"叫我阿宁"}}}')
            script = LIFE_CHECK
        if reviews:
            chat.members['claude'].reply = '单独审已完成，结论见报告。<交给>{"成员":"用户"}</交给>'
            for title, meta in [('缺失交接的工作', {'missing_handoff': True, 'call_authors': ['codex']}),
                                ('阶段末的工作', {'review_tier': '阶段末一起看', 'review_reason': '阶段末统一看',
                                                 'review_status': '待集中审核', 'changes': {'modified': ['example.py']}})]:
                review_id = progress.create(chat.net, 'codex', str(project), title)
                progress.metadata(chat.net, review_id, **meta)
                progress.finish(chat.net, review_id, '完成')
            chat._take_call('claude', ['codex'], '排队中的审核')
            chat._deliver_calls('claude')
            chat._take_call('claude', ['codex'], '手动处理的审核')
            chat._deliver_calls('claude')
            script = REVIEW_CHECK
        (static / 'check.js').write_text(script, encoding='utf-8')
        try:
            with patch.object(chat_import.Imports, 'send', wraps=chat_import.Imports.send) as import_send:
                self.edge_check(edge, root, width, app, finished, outcome)
            if not life and not reviews:
                self.assertEqual(chat.net.db.execute("SELECT status FROM progress_inbox WHERE id='delete'").fetchone()[0], '已删除')
        finally:
            chat.close()

    def edge_check(self, edge, root, width, app, finished, outcome, *, play_audio=False):
        selected = []
        files = root / 'selected-exports'
        files.mkdir()
        real_act = app.act

        def act(action, body):
            if action != 'test_file_selection':
                return real_act(action, body)
            self.assertFalse(selected, '上次选择的文件未交给系统选文件入口')
            for item in body['files']:
                path = files / pathlib.Path(item['name']).name
                path.write_bytes(base64.b64decode(item['base64']) if 'base64' in item else item['text'].encode('utf-8'))
                selected.append(str(path))
            return {'ok': True}

        def choose(**_):
            paths = tuple(selected)
            selected.clear()
            return paths

        app.act = act
        app.serve()
        try:
            with (patch('tkinter.filedialog.askopenfilenames', side_effect=choose),
                  (root / 'edge.log').open('wb') as log):
                audio = ['--autoplay-policy=no-user-gesture-required'] if play_audio else []
                review_flags = ['--no-sandbox'] if os.environ.get('LESWI_REVIEW_TESTS') == '1' else []
                process = subprocess.Popen([edge, *HEADLESS, *audio, *review_flags, '--no-first-run', '--disable-extensions', '--disable-background-networking',
                                            '--window-size=' + str(width) + ',960', '--user-data-dir=' + str(root / 'profile'),
                                            f'http://127.0.0.1:{app.server.server_port}/?t={app.token}'], stdout=log, stderr=log)
                try:
                    self.assertTrue(finished.wait(45), '完整窗口未回传结果')
                    self.assertEqual(outcome, ['PROGRESS_WINDOW_OK'], '\n'.join(outcome))
                    self.assertFalse(selected, '没有通过系统选文件入口读取测试文件')
                finally:
                    # Terminate only this test's fresh browser and its children; never the user's browser.
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    process.wait(timeout=15)
        finally:
            app.server.shutdown()
            app.server.server_close()
            if app._homenet:
                app._homenet.close()
            if app._home:
                app._home.close()


GUIDE_CHECK = r'''
(() => {
const wait = async (test, reason) => {
  for (let i = 0; i < 220; i++) {
    if (test()) return;
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw Error(reason + ' / ' + S?.space?.name + ' / ' + p() + ' / ' +
    ($('creationClose')?.querySelector('[role=alert]').textContent || $('firstScreen').textContent.slice(-450)));
};
const ok = (test, reason) => { if (!test) throw Error(reason); };
const click = async id => {
  await wait(() => $(id)?.checkVisibility() && !$(id).disabled, '找不到可用按钮 ' + id);
  $(id).click();
  await new Promise(resolve => setTimeout(resolve, 0));
};
const enter = (el, value, event = 'input') => {
  el.value = value;
  el.dispatchEvent(new Event(event, {bubbles: true}));
};
const chooseFile = async (id, file) => {
  await act('test_file_selection', {files: [file]});
  await click(id);
};
const exportsOf = (title, you, other, words) => JSON.stringify({channel: {name: title},
  messages: [[you, '第一次见你。'], [other, words]].map(([name, content], i) => ({
    author: {name}, content, timestamp: '2026-11-26T11:2' + i + ':00Z',
  }))});
const p = () => S.creation?.page;
const page = id => wait(() => p() === id && $('wizardBody') && !$('creationClose'), '没有进入 ' + id);
const sel = qs => document.querySelector(qs);
async function start(kind, first = false) {
  if (first) {
    await wait(() => sel('[data-onboarding="' + kind + '"]'), '首次引导未显示空间选项');
    sel('[data-onboarding="' + kind + '"]').click();
  } else {
    await click('newSpace');
    sel('[data-new-space="' + kind + '"]').click();
  }
  await page('members');
}
async function defer(reopen = false, current = p(), sidebarText = '未完成，点开继续') {
  await click('wizardClose');
  const later = sel('[data-creation-close="defer"]');
  ok(later?.textContent === '最小化', '创建对话框没有显示最小化');
  later.click();
  await wait(() => S.creation?.deferred && !$('creationClose'), '没有成功暂存');
  const text = sel('#spaces .deferred-creation')?.textContent;
  ok(text === sidebarText, '侧栏续建入口应显示「' + sidebarText + '」，实际是「' + (text || '') + '」');
  if (reopen) {
    activeWizard.close(); activeWizard = null;
    await act('test_reopen_wizard');
  }
  sel('#spaces .deferred-creation').click();
  await page(current);
}
async function nameWork(name) {
  enter($('wizardName'), name);
  await click('wizardNext');
  await page('route');
}
async function importWorkFile(name, words, owner) {
  await click('wizardFiles');
  await page('files');
  await chooseFile('wizardChoose', {name: name + '.txt', text: '小舟：你好\nAI：' + words});
  await click('wizardNext');
  await page('pick');
  const row = sel('[data-wizard-pick]');
  ok(row && !$('wizardBody').textContent.includes('练习频道'), '新一轮导入还显示上一轮的预览');
  row.click();
  enter(sel('[data-wizard-owner]'), owner, 'change');
  await click('wizardNext');
  await page('route');
}
async function finishWork(name, count) {
  await page('crew');
  await click('wizardNext');
  await page('done');
  ok($('wizardBody').textContent.includes(count ? '带进来 ' + count + ' 段聊天' : '没有导入聊天'), '完成页没有反映导入数量');
  await click('wizardNext');
  await wait(() => !S.creation && !$('firstScreen').open && S.space.name === name, '没有进入新工作区');
}
async function startLife(first = false) {
  await start('life', first);
  sel('[name=wizard-member][value=claude]').click();
  await click('wizardNext');
  await page('route');
}
async function checkDirect() {
  await click('wizardDirect');
  await page('direct');
  await wait(() => $('importWechat') && $('importQQ'), '直读页缺少平台按钮');
  // A resumed page may no longer have a pending import draft.
  const saved = S.creation;
  activeWizard.close(); activeWizard = newSpaceWizard();
  await activeWizard.open({...saved, pending_card: null, pending_import: null});
  ok($('importWechat') && $('importQQ') && !$('importDirectCatalog') && !$('wizardNext') && !$('guideError').textContent,
    '草稿缺失时直读页没有显示可重试的空面板');
  activeWizard.close(); activeWizard = null;
  await renderCreation();
  await click('importWechat');
  await wait(() => $('guideError').textContent.includes('请先打开电脑版微信并登录'), '微信未打开时缺少提示');
  await click('importWechat');
  await wait(() => $('importDirectCatalog'), '没有空会话列表');
  ok(!$('importDirectEmpty').hidden && $('importDirectEmpty').textContent.includes('没有读到会话') &&
    $('importDirectPreview').disabled, '空列表误报成搜索无匹配，或允许空预览');
  enter($('importWho'), '不存在的会话');
  ok($('importDirectEmpty').textContent.includes('没有匹配的会话'), '搜索无结果时没有说明');
  enter($('importWho'), '   ');
  ok($('importDirectEmpty').textContent.includes('没有读到会话'), '空白搜索词仍显示没有匹配');
  enter($('importWho'), '');
  await click('importWechat');
  await wait(() => document.querySelectorAll('[data-direct-pick]').length === 31, '没有完整微信会话列表');
  ok($('importDirectPreview').disabled, '还没勾选就可以预览');
  const picks = [...document.querySelectorAll('[data-direct-pick]')];
  picks.slice(0, 30).forEach(el => el.click());
  ok(picks.filter(el => el.checked).length === 30 && !$('importDirectPreview').disabled, '没有允许勾选 30 个会话');
  picks[30].click();
  ok(!picks[30].checked && picks.filter(el => el.checked).length === 30 && !$('wizardDirectLimit').hidden &&
    $('wizardDirectLimit').textContent.includes('最多勾选 30 个') && !$('importDirectPreview').disabled,
    '第 31 个会话没有拦住并提示，或破坏了原有选择');
  picks[0].click(); picks[30].click();
  ok(picks[30].checked && picks.filter(el => el.checked).length === 30 && $('wizardDirectLimit').hidden,
    '取消一个后不能重新勾选，或超限提示没有消失');
  picks.filter(el => el.checked).forEach(el => el.click());
  enter($('importWho'), '不存在的会话');
  ok(!$('importDirectEmpty').hidden && picks.every(el => el.closest('label').hidden), '无匹配时仍显示会话');
  enter($('importWho'), '');
  ok(picks.every(el => !el.closest('label').hidden) && $('importDirectEmpty').hidden && $('importDirectPreview').disabled,
    '清空搜索没有恢复全列表，或允许空选择预览');
  sel('[data-direct-pick=private]').click();
  await click('importDirectPreview');
  await wait(() => !$('importDirectCatalog') && $('wizardBody').textContent.includes('没有可预览的聊天'), '空预览缺少重试提示');
  ok(p() === 'direct' && !$('wizardNext') && $('wizardBody').textContent.includes('测试空预览提示'),
    '空预览进入了选人页，或丢了警告');
  await defer(true);
  ok(p() === 'direct' && !$('importDirectCatalog') && !$('wizardNext') &&
    $('wizardBody').textContent.includes('没有可预览的聊天'), '空预览关窗再续建没有恢复');
  await click('importWechat');
  await wait(() => document.querySelectorAll('[data-direct-pick]').length === 31, '空预览后不能重新读取');
  enter($('importWho'), '小林');
  ok(sel('[data-direct-pick=group]').closest('label').hidden, '没有按会话名称筛选');
  sel('[data-direct-pick=private]').click();
  await defer(true);
  ok($('importWho').value === '小林' && sel('[data-direct-pick=private]').checked, '续建丢了筛选或会话勾选');
  enter($('importWho'), '');
  ok(!sel('[data-direct-pick=group]').closest('label').hidden && sel('[data-direct-pick=private]').checked &&
    !$('importDirectPreview').disabled, '续建后清空搜索丢失勾选或没有恢复会话');
  enter($('importWho'), '小林');
  await click('importDirectPreview');
  await page('pick');
  await defer(true);
  const sample = sel('#wizardBody details');
  sample.querySelector('summary').click();
  ok(sel('[data-wizard-pick]').checked, '续建后预览会话没有选中');
  ok(sel('[data-role=speaker]').value === '小林' && sel('[data-role=user]').value === '用户',
    '续建后人物不符 ' + sel('[data-role=speaker]').value + '/' + sel('[data-role=user]').value);
  ok(sample.open && sample.textContent.includes('wechat 的预览原话'), '续建后缺少原话');
  ok($('wizardBody').textContent.includes('测试预览提示'), '续建后缺少预览警告');
  await click('wizardBack');
  await page('direct');
  await wait(() => $('importWechat')?.checkVisibility(), '返回后没有显示微信直读页');
  await click('wizardNext');
  await page('pick');
  await click('wizardBack');
  await page('direct');
  await click('wizardBack');
  await page('route');
  await click('wizardAI');
  await wait(() => $('wizardMessage'), '没有 AI 搜索页');
  enter($('wizardMessage'), '读取 QQ 里和小乔的聊天');
  await click('wizardSend');
  await wait(() => $('importQQ'), 'AI 建议读 QQ 后没有读取按钮');
  ok(!$('importWechat') && !$('importDirectCatalog') && $('importWho').value === '小乔', 'AI 建议时没有等用户点 QQ 读取');
  await click('importQQ');
  await wait(() => sel('[data-direct-pick=private]'), '没有 QQ 会话列表');
  sel('[data-direct-pick=private]').click();
  await click('importDirectPreview');
  await page('pick');
  ok(sel('[data-role=speaker]').value === '小乔', 'AI 入口的预览没有接回选聊天和人物');
  await click('wizardBack');
  await page('ai');
  await click('wizardBack');
  await page('route');
}
async function bring(title, other, extra = false) {
  await click(extra ? 'wizardExtra' : 'wizardFiles');
  ok(!$('importWechat') && !$('importQQ'), '向导出现了直读按钮');
  await chooseFile('wizardChoose', {name: title + '.json', text: exportsOf(title, '小舟', other, '这是带进来的原话。')});
  await click('wizardNext');
  await page(extra ? 'extra_pick' : 'pick');
  const her = sel('[data-role=speaker]'), me = sel('[data-role=user]');
  ok(her && me, '选聊天和人物不在同一屏');
  enter(her, other, 'change');
  enter(me, other, 'change');
  ok($('wizardNext').disabled && !$('wizardClash').hidden, '没有拦住同一个人');
  enter(me, '小舟', 'change');
  await click('wizardNext');
}
async function sendPersona(text, first = true) {
  enter($('wizardMessage'), text);
  await click('wizardSend');
  if (first) await click('wizardApprove');
  else ok(!$('wizardApprove'), '同一轮角色对话再次弹用量确认');
}
async function reviewLife(name, bio = false, edit = false) {
  await page('preview');
  ok($('wizardBody').textContent.includes(name), '角色卡没有出现在预览 ' + name);
  ok([...document.querySelectorAll('.wizard-steps li')].some(el => el.textContent === '生平') === bio, '生平步骤有误 ' + name);
  if (!bio) ok($('wizardBody').textContent.includes('没认出出处，不写'), '原创角色卡缺少生平说明');
  const before = (await act('test_companions')).members.join();
  await click('wizardNext');
  if (bio) {
    await page('bio');
    await wait(() => sel('[data-bio-edit=mist]'), '没有自动生成生平 ' + name);
    ok(['大事件时间线', '关系', '原生记忆'].every(label => $('wizardBody').textContent.includes(label)), '生平栏目缺失');
    if (edit) {
      let form = sel('[data-bio-edit=mist]');
      form.closest('details').open = true;
      enter(form.elements.text, '用户修正的事件');
      form.requestSubmit();
      await wait(() => !form.isConnected && $('wizardBody').textContent.includes('用户修正的事件'), '没有保存生平编辑');
      sel('[data-bio-remove=keeper]').click();
      await wait(() => !sel('[data-bio-remove=keeper]'), '没有删掉所选关系');
    }
    await click('wizardNext');
  }
  await page('more');
  if (!bio) ok($('wizardBody').textContent.includes('AI 不会替 TA 编过去'), '补充说明缺少原创提示');
  await click('wizardNext');
  await page('review');
  ok($('wizardCardName').value === name && sel('[data-check]'), '缺少可编辑的核对结果或角色卡');
  ok($('wizardBody').textContent.includes('导入的图片越多，生成的图片就越像。'), '缺少参考图提示');
  ok((await act('test_companions')).members.join() === before, '核对页提前创建了陪伴区');
}
let leaveBySkip = false;
async function finishLife(name, capacityNotice = '') {
  await page('look');
  ok($('wizardLookName').value === name, '头像和名字页的默认名有误 ' + name);
  await click('wizardNext');
  await page('voice');
  await wait(() => $('wizardVoiceKind')?.checkVisibility(), '没有显示音色选项');
  ok([...$('wizardVoiceKind').options].map(o => o.value).join() === 'female_1,female_2,female_3,female_4,female_5,female_6,female_7,male_1,male_2,male_3,clone',
     '音色页应能从十个声音和克隆里选');
  if (__DIRECT_ONLY__) {
    await wait(() => !$('wizardVoiceKind').disabled, '没有加载克隆选项');
    ok($('wizardDefaultPreview').checkVisibility() && !$('wizardDefaultPreview').disabled, '自带声音缺少试听');
    ok($('wizardVoiceSkip').checkVisibility(), '预设音色时藏起了暂不设置音色');
    const realFetch = window.fetch, realPlay = HTMLMediaElement.prototype.play;
    let answer, played = 0;
    window.fetch = (path, opts) => path === '/api/do/voice_clone_sample'
      ? new Promise(resolve => { answer = () => resolve(new Response(JSON.stringify({audio: '__VOICE_WAV__'}))); })
      : realFetch(path, opts);
    HTMLMediaElement.prototype.play = function () { played++; return realPlay.call(this); };
    try {
      $('wizardDefaultPreview').click();
      await wait(() => answer, '试听没有发出请求');
      enter($('wizardVoiceKind'), 'male_2', 'change');
      answer();
      await new Promise(resolve => setTimeout(resolve, 300));
      ok(!played && $('wizardDefaultPreview').getAttribute('aria-label') === '试听所选音色', '换了音色后旧试听仍然响起');
    } finally {
      window.fetch = realFetch;
      HTMLMediaElement.prototype.play = realPlay;
    }
    ok($('wizardTuneToggle').checkVisibility() && $('wizardTuning').hidden, '试听后面没有调音按钮');
    $('wizardTuneToggle').click();
    ok($('wizardTuning').checkVisibility() && $('wizardTuning').querySelectorAll('input[type="range"]').length === 3
       && $('wizardTuningSave').textContent === '确认并选用这个音色', '点调音没有展开三条滑轨和确认');
    let tuned;
    window.fetch = (path, opts) => {
      if (path !== '/api/do/voice_tuning_preview') return realFetch(path, opts);
      tuned = JSON.parse(opts.body);
      return Promise.resolve(new Response(JSON.stringify({audio: '__VOICE_WAV__'})));
    };
    HTMLMediaElement.prototype.play = () => Promise.resolve();
    try { await $('wizardTuningPreview').onclick(); }
    finally {
      window.fetch = realFetch;
      HTMLMediaElement.prototype.play = realPlay;
    }
    ok(tuned?.selection === 'male_2' && tuned.space === S.creation.target, '调音试听没有用当前选的声音');
    // A tuning preview still being generated is voided when the panel folds, and must not play when it lands.
    let late, latePlayed = 0;
    window.fetch = (path, opts) => path === '/api/do/voice_tuning_preview'
      ? new Promise(resolve => { late = () => resolve(new Response(JSON.stringify({audio: '__VOICE_WAV__'}))); })
      : realFetch(path, opts);
    HTMLMediaElement.prototype.play = () => { latePlayed++; return Promise.resolve(); };
    try {
      const pending = $('wizardTuningPreview').onclick();
      await wait(() => late, '调音试听没有发出请求');
      $('wizardTuneToggle').click();
      ok($('wizardTuning').hidden && $('wizardTuningStatus').textContent === '', '收起调音后仍显示正在生成试听');
      late();
      await pending;
      ok(!latePlayed, '收起调音后，晚回来的调音试听仍然响起');
    } finally {
      window.fetch = realFetch;
      HTMLMediaElement.prototype.play = realPlay;
    }
    $('wizardTuneToggle').click();
    // While a preview is generated the user can still drag a slider, and that voids the old preview.
    late = null; latePlayed = 0;
    const pitch = $('wizardTuning').querySelector('input[type="range"]');
    window.fetch = (path, opts) => path === '/api/do/voice_tuning_preview'
      ? new Promise(resolve => { late = () => resolve(new Response(JSON.stringify({audio: '__VOICE_WAV__'}))); })
      : realFetch(path, opts);
    HTMLMediaElement.prototype.play = () => { latePlayed++; return Promise.resolve(); };
    try {
      const pending = $('wizardTuningPreview').onclick();
      await wait(() => late, '调音试听没有发出请求');
      ok(!pitch.disabled, '调音试听生成中，滑轨点不了');
      pitch.value = String(pitch.valueAsNumber + 1);
      pitch.dispatchEvent(new Event('input'));
      ok(!$('wizardTuningReset').disabled && $('wizardTuningStatus').textContent === '', '拖了滑轨后旧试听没有作废');
      late();
      await pending;
      ok(!latePlayed, '拖了滑轨后，晚回来的调音试听仍然响起');
    } finally {
      window.fetch = realFetch;
      HTMLMediaElement.prototype.play = realPlay;
    }
    // Once Continue has read the choice, the tuning confirm is locked until that Continue fails.
    let fail;
    window.fetch = (path, opts) => path === '/api/do/voice_clone_default'
      ? new Promise(resolve => { fail = () => resolve(new Response(JSON.stringify({error: '测试：保存失败'}), {status: 500})); })
      : realFetch(path, opts);
    try {
      ok(!$('wizardTuningSave').disabled, '改了滑轨后确认调音点不了');
      $('wizardNext').click();
      await wait(() => fail, '继续没有保存所选音色');
      ok($('wizardTuningSave').disabled && pitch.disabled, '点了继续、页面还没切走时，仍能确认调音');
      fail();
      await wait(() => !$('wizardTuningSave').disabled, '继续失败后，确认调音没有恢复');
      ok(p() === 'voice', '保存失败后离开了音色页');
    } finally {
      window.fetch = realFetch;
    }
    enter($('wizardVoiceKind'), 'clone', 'change');
    ok(!$('wizardTuneToggle').checkVisibility() && $('wizardTuning').hidden, '切到声音克隆后还显示预设音色的调音');
    ok($('wizardNoVoiceSources').checkVisibility() && $('wizardNoVoiceSources').textContent.includes('上传音频'), '没录音时没有上传引导');
    const audio = new DataTransfer();
    const data = Uint8Array.from(atob('__VOICE_WAV__'), x => x.charCodeAt(0));
    audio.items.add(new File([data], '参考录音.wav', {type: 'audio/wav'}));
    $('wizardVoiceDrop').dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: audio}));
    ok($('wizardVoiceFileName').textContent === '参考录音.wav' && $('wizardNext').disabled, '拖入录音后缺少文件名或未要求同意');
    $('wizardVoiceConsent').click();
    await click('wizardNext');
    await wait(() => $('wizardVoicePreview').checkVisibility(), '克隆完成后没有停下来让用户试听');
    await click('wizardVoicePreview');
    await wait(() => $('wizardVoicePreview').getAttribute('aria-label') === '暂停语音', 'Edge 没有开始播放克隆试听');
    ok($('wizardNext').textContent === '使用克隆音色', '试听后没有明确的使用按钮');
    await click('wizardNext');
  } else {
    await wait(() => !$('wizardDefaultPreview').disabled, '自带声音的试听点不了');
    const realFetch = window.fetch, calls = [], media = HTMLMediaElement.prototype;
    const realPlay = media.play, realPause = media.pause, paused = [];
    let clip;
    window.fetch = (path, opts) => {
      calls.push(path);
      return path === '/api/do/voice_clone_sample' ? Promise.resolve(new Response('{"audio": ""}')) : realFetch(path, opts);
    };
    media.play = function () { clip = this; return Promise.resolve(); };
    media.pause = function () { paused.push(this); };
    leaveBySkip = !leaveBySkip;
    try {
      $('wizardDefaultPreview').click();
      await wait(() => clip, '试听没有开始播放');
      await click(leaveBySkip ? 'wizardVoiceSkip' : 'wizardNext');
    } finally {
      window.fetch = realFetch;
      media.play = realPlay;
      media.pause = realPause;
    }
    ok(paused.includes(clip), (leaveBySkip ? '点暂不设置音色' : '点继续') + '后试听还在响');
    ok(!calls.includes('/api/do/voice_clone_default'), '没动音色直接离开也存了专属音色');
  }
  await page('done');
  await wait(() => $('wizardBody').textContent.includes('和 ' + name + ' 的陪伴区建好了'), '完成页文案有误 ' + name);
  if (capacityNotice) ok($('wizardBody').textContent.includes(capacityNotice), '向导完成页缺少媒体容量提示');
  await click('wizardNext');
  await wait(() => !S.creation && !$('firstScreen').open && !spacePending && S.space.name === name, '没有进入陪伴区 ' + name);
}
async function saveLife(name, bio = false) {
  await reviewLife(name, bio);
  await click('wizardNext');
  await finishLife(name);
}
async function runWizard() {
  if (__DIRECT_ONLY__) {
    await startLife(true);
    await checkDirect();
    const notice = '有 1 个媒体原件因超出本批容量未保存，可以拆成小批再导。';
    await click('wizardAI');
    await page('ai');
    await click('wizardNext');
    await page('pick');
    await click('wizardNext');
    await page('card');
    await chooseFile('wizardUpload', {name: 'card.json', text: JSON.stringify({name: '小乔', description: '喜欢听故事。'})});
    await reviewLife('小乔', false);
    await click('wizardNext');
    await finishLife('小乔', notice);
    await openImportAssistant(S.space.id, 'life');
    await click('importQQ');
    await wait(() => sel('[data-direct-pick=private]'), '导入帮手没有 QQ 会话列表');
    sel('[data-direct-pick=private]').click();
    await click('importDirectPreview');
    await click('importCommit');
    await wait(() => $('importNext'), '导入帮手没有显示完成页');
    ok($('importAssistant').textContent.includes(notice), '导入帮手完成页缺少媒体容量提示');
    await click('importNext');
    await wait(() => $('modal').hidden, '导入完成后没关闭对话框');
    const id = S.space.id;
    const remove = () => sel('#spaces [data-space-id="' + id + '"] .del');
    await wait(() => remove(), '没有显示陪伴区删除按钮');
    remove().click();
    await wait(() => $('yes')?.checkVisibility(), '点陪伴区 X 没显示确认');
    $('dialog').querySelector('[data-close]').click();
    ok(S.space.id === id && !!remove(), '取消确认后陪伴区被删掉了');
    remove().click();
    await click('yes');
    await wait(() => !spacePending && S.space.id !== id && !remove(), '确认后没有删除当前陪伴区并回到工作区');
    return;
  }
  if (__FIRST_LIFE__) {
    await startLife(true);
    await bring('首次陪伴的聊天', '小潮');
    await click('wizardAnalyze');
    await click('wizardApprove');
    await saveLife('小潮', true);
    ok(!S.welcome, '陪伴区已经建好，首次引导仍然在');
    return;
  }
  await start('work', true);
  await nameWork('首次工作区');
  ok($('wizardBody').textContent.includes('请你电脑上的 AI'), '导入页没说明可以用本地 AI 整理');
  await click('wizardFiles');
  await page('files');
  await wait(() => $('wizardDrop')?.checkVisibility(), '导入文件页没有显示拖放区');
  const drop = new DataTransfer();
  drop.items.add(new File(['小舟：你好\nCodex：这是测试导入。'], '拖进来的对话.txt', {type: 'text/plain'}));
  const zone = $('wizardDrop');
  zone.dispatchEvent(new DragEvent('dragenter', {bubbles: true, cancelable: true, dataTransfer: drop}));
  zone.dispatchEvent(new DragEvent('dragover', {bubbles: true, cancelable: true, dataTransfer: drop}));
  ok($('dropzone').hidden && zone.classList.contains('over'), '导入拖放触发了聊天附件提示');
  zone.dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: drop}));
  await wait(() => $('wizardBody').textContent.includes('拖进来的对话.txt') && !$('wizardNext').disabled, '拖放文件没有进入导入列表');
  ok(!pending.length && !$('input').value, '拖入导入向导的文件进入了聊天输入框');
  await click('wizardNext');
  await page('pick');
  ok($('wizardBody').textContent.includes('拖进来的对话'), '拖入的文件没有走聊天预览');
  await click('wizardBack');
  await page('files');
  await click('wizardBack');
  await page('route');
  await click('wizardSkip');
  await page('crew');
  ok(!$('firstScreen').textContent.includes('勾选聊天'), '跳过后进度仍显示选聊天');
  await click('wizardBack');
  await page('route');
  await click('wizardSkip');
  await finishWork('首次工作区', 0);
  ok(!S.welcome, '首次引导未结束');
  await openImportAssistant(S.space.id, 'work');
  ok($('importFiles') && $('importWechat') && $('importQQ'), '设置里原来的导入入口不可用');
  await click('importClose');

  await start('work');
  await nameWork('历史工作区');
  ok(!$('wizardDirect'), '工作区向导出现了直读入口');
  await click('wizardAI');
  await wait(() => $('wizardMessage'), '没有 AI 搜索页');
  enter($('wizardMessage'), '找一段工作聊天');
  await click('wizardSend');
  await wait(() => $('wizardBody').textContent.includes('是哪个平台的？'), 'AI 没有追问');
  await defer(true);
  ok($('wizardBody').textContent.includes('是哪个平台的？'), '续建丢了对话');
  enter($('wizardMessage'), 'Discord，练习频道');
  await click('wizardSend');
  await wait(() => $('wizardFind'), '没有请求文件夹授权');
  ok($('wizardBody').textContent.includes('exports') && $('wizardNext').disabled, '授权前读到了记录');
  await click('wizardSearchFolder');
  await wait(() => $('wizardBody').textContent.includes('other-chat-exports'), '没有更新自选目录');
  ok($('wizardNext').disabled, '选择目录后未经过同意就开始搜索');
  await click('wizardFind');
  await wait(() => !$('wizardNext').disabled, '授权后没有找到导出文件');
  await click('wizardNext');
  await page('pick');
  const pick = sel('[data-wizard-pick]');
  ok(pick.type === 'radio' && $('wizardNext').disabled, '工作聊天应单选并待确认');
  pick.click();
  enter(sel('[data-wizard-owner]'), 'claude', 'change');
  await defer();
  ok(sel('[data-wizard-owner]').value === 'claude', '续建丢了归属');
  const stageId = S.creation.pending_import;
  await click('wizardNext');
  await page('route');
  const target = S.space.id;
  ok($('wizardBody').textContent.includes('已导入 1 段。') && $('wizardSkip'), '第一段保存后没有询问是否继续导入');
  const retry = await act('import_assistant_finish', {space: target, kind: 'work', creation: true, id: stageId});
  ok(retry.chat_count === 1, '重试完成第一段时重复计数');
  await defer(true);
  ok($('wizardBody').textContent.includes('已导入 1 段。'), '续建丢了已导入数量');
  await importWorkFile('第二段', '第二段工作记录', 'codex');
  ok(S.space.id === target && $('wizardBody').textContent.includes('已导入 2 段。'), '第二段未保存到同一个工作区');
  await importWorkFile('第三段', '第三段工作记录', 'claude');
  ok(S.space.id === target && $('wizardBody').textContent.includes('已导入 3 段。'), '第三段未保存到同一个工作区');
  await click('wizardSkip');
  await page('crew');
  const workName = sel('[data-crew=claude] input[type=text]');
  enter(workName, '工作成员新名');
  await defer(true);
  ok(sel('[data-crew=claude] input[type=text]').value === '工作成员新名', '重开后丢了未确认的名字');
  const icon = await (await fetch('/icon.png')).arrayBuffer();
  const file = sel('[data-crew=claude] input[type=file]');
  const avatarFile = new DataTransfer();
  avatarFile.items.add(new File([icon], 'avatar.png', {type: 'image/png'}));
  file.files = avatarFile.files;
  file.dispatchEvent(new Event('change'));
  await finishWork('历史工作区', 3);
  ok(S.avatar_members.find(m => m.id === 'claude').label === '工作成员新名', '全局名字没保存');

  await start('work');
  await nameWork('只导入一段的工作区');
  await importWorkFile('单段', '只带进来一段', 'codex');
  await click('wizardSkip');
  await finishWork('只导入一段的工作区', 1);

  await startLife();
  await checkDirect();
  await bring('真实旧聊天', '小潮');
  await click('wizardAnalyze');
  await wait(() => $('wizardApprove'), '没显示真实聊天读取用量');
  await click('wizardLater');
  ok(p() === 'card' && !$('wizardApprove'), '拒绝读取后离开了角色卡');
  await click('wizardAnalyze');
  const creationOrigin = S.space.id;
  const elsewhereWhileReading = S.spaces.find(space => space.name === '首次工作区');
  ok(elsewhereWhileReading && elsewhereWhileReading.id !== creationOrigin, '没有可切换的其他工作区');
  await act('test_hold_reading');
  await click('wizardApprove');
  await wait(() => $('wizardReadingBar')?.value === 0, '没有进入分批读取');
  await click('wizardClose');
  sel('[data-creation-close="defer"]').click();
  await wait(() => S.creation?.deferred && sel('.deferred-creation progress'), '后台读取没显示在侧栏');
  [...$('spaces').querySelectorAll('button.space')].find(row => row.title === '首次工作区').click();
  await wait(() => S.space.id === elsewhereWhileReading.id && !spacePending, '后台读取时无法切到其他工作区');
  ok(!$('firstScreen').open && sel('.deferred-creation progress'), '切换后弹回向导或丢了后台进度');
  await act('test_release_reading');
  await wait(() => sel('.deferred-creation')?.textContent === '读完了，点开继续', '在其他空间看不到读取完成');
  sel('.deferred-creation').click();
  await wait(() => S.space.id === creationOrigin, '点续建后没有回到原空间');
  await reviewLife('小潮', true, true);
  enter($('wizardCardText'), '用户已改的角色卡。');
  enter(sel('[data-check]'), '第一次手改');
  await click('wizardBack');
  await page('more');
  await click('wizardNext');
  await page('review');
  ok(sel('[data-check]').value === '第一次手改', '补充不变却覆盖核对编辑');
  ok($('wizardCardText').value === '用户已改的角色卡。', '角色卡编辑没有随草稿恢复');
  await click('wizardBack');
  await page('more');
  enter($('wizardMore'), '核对时暂存');
  await click('wizardNext');
  await wait(() => $('wizardBody').textContent.includes('核对中……（由 AI 帮忙核对）'), '没看到核对中');
  await defer(false, 'more');
  ok($('wizardMore').value === '核对时暂存', '核对中途恢复丢了补充说明');
  enter($('wizardMore'), '新的补充说明');
  await act('test_release_review');
  await click('wizardNext');
  await page('review');
  ok(sel('[data-check]').value === '核对结果 新的补充说明', '补充说明改了但未重新核对');
  enter(sel('[data-check]'), '用户手改的核对结果');
  const media = new DataTransfer();
  media.items.add(new File([icon], '正脸.png', {type: 'image/png'}));
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 2;
  const secondImage = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
  media.items.add(new File([secondImage], '侧脸.png', {type: 'image/png'}));
  $('wizardRefInput').files = media.files;
  $('wizardRefInput').dispatchEvent(new Event('change'));
  await wait(() => document.querySelectorAll('[data-remove-ref]').length === 2, '没有加齐两张参考图');
  await defer(true, 'review', '读完了，点开继续');
  ok(sel('[data-check]').value === '用户手改的核对结果', '重开后丢了核对编辑');
  await wait(() => $('wizardRef0')?.naturalWidth && $('wizardRef1')?.naturalWidth, '重开后没有恢复参考图');
  await click('wizardNext');
  await page('look');
  sel('[data-avatar-ref="0"]').click();
  await wait(() => $('wizardAvatar')?.naturalWidth, '没有预览参考图头像');
  enter($('wizardLookName'), '小潮新名字');
  await finishLife('小潮新名字');

  await startLife();
  await click('wizardVirtual');
  await wait(() => $('wizardMessage'), '虚拟角色没有对话页');
  await sendPersona('自己编的阿遥');
  await click('wizardNext');
  await page('extra');
  await click('wizardNoExtra');
  await saveLife('阿遥');

  await startLife();
  await click('wizardVirtual');
  await wait(() => $('wizardMessage'), '没有虚拟角色对话页');
  await sendPersona('自己编的小帆');
  await click('wizardNext');
  await page('extra');
  await bring('给原创角色补导的聊天', '小帆', true);
  await saveLife('小帆');

  await startLife();
  await click('wizardVirtual');
  await wait(() => $('wizardManual'), '没有虚拟角色手动入口');
  await click('wizardManual');
  await click('wizardSetting');
  await wait(() => $('wizardSettingText'), '没有写设定页');
  enter($('wizardSettingText'), '写设定：小雨');
  await click('wizardNext');
  ok(!$('wizardApprove'), '写设定点了生成角色卡还要再确认一次用量');
  await page('extra');
  // Writing a setting approves only that draft: back in the character chat, the first send still asks.
  await click('wizardBack');
  await page('card');
  await click('wizardBack');
  await page('persona');
  await sendPersona('自己编的小雨');
  // The setting's card is still shown, so wait for this turn's reply before moving on.
  await wait(() => $('wizardBody').textContent.split('角色卡做好了').length === 3 && !$('wizardReading'), '角色对话没有回复');
  await click('wizardNext');
  await page('extra');
  await bring('补进来的旧聊天', '小雨', true);
  await saveLife('小雨');

  await startLife();
  await click('wizardVirtual');
  await wait(() => $('wizardManual'), '没有上传角色卡入口');
  await click('wizardManual');
  await chooseFile('wizardUpload', {name: 'card.json', text: JSON.stringify({name: '上传的角色', description: '说话很直接。'})});
  await page('extra');
  await click('wizardNoExtra');
  await saveLife('上传的角色');

  await startLife();
  await click('wizardVirtual');
  await click('wizardManual');
  await chooseFile('wizardUpload', {name: 'card.png', base64: '__PNG_CARD__'});
  await page('extra');
  await click('wizardNoExtra');
  await saveLife('图片角色');

  await startLife();
  await click('wizardVirtual');
  await wait(() => $('wizardMessage'), '没有原著角色入口');
  ok($('wizardWeb').disabled && $('wizardBody').textContent.includes('先说名字和出处'), '联网按钮没解释停用原因');
  await click('wizardExample1');
  ok($('wizardMessage').value.includes('程心') && $('wizardExample0'), '缺少两个对话示例');
  await sendPersona('三体里的程心');
  await wait(() => $('wizardBody').textContent.includes('《三体》'), '没显示模型给的出处');
  await click('wizardWeb');
  await wait(() => $('wizardBody').textContent.includes('按公开资料核对后的角色设定'), '联网没有用资料核对角色卡');
  await click('wizardNext');
  await click('wizardNoExtra');
  await saveLife('程心', true);

  await startLife();
  await click('wizardVirtual');
  await wait(() => $('wizardMessage'), '没有补充出处入口');
  await sendPersona('自己编的雾灯');
  await wait(() => !$('wizardNext')?.disabled, '没有先生成原创角色卡');
  await sendPersona('其实是《小王子》里的小王子', false);
  await wait(() => $('wizardBody').textContent.includes('出处 · 《小王子》') && !$('wizardWeb').disabled, '没有采用后来说明的出处');
  await click('wizardNext');
  await click('wizardNoExtra');
  await saveLife('小王子', true);
}
addEventListener('load', () => runWizard().then(() => act('test_result', {result: 'PROGRESS_WINDOW_OK'}))
  .catch(e => act('test_result', {result: String(e.stack || e)})));
})();
'''


REVIEW_CHECK = r'''
const errors = [];
addEventListener('error', e => errors.push(e.message));
addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
const wait = async (check, why) => {
  for (let i = 0; i < 350; i++) { if (check()) return; await new Promise(r => setTimeout(r, 40)); }
  throw Error(why + ' / ' + errors.join(';'));
};
const ok = (value, why) => { if (!value) throw Error(why); };
(async () => {
  if (!sessionStorage.getItem('review-refreshed')) {
    await wait(() => document.querySelector('[data-missing-handoff]'), '缺失卡片未出现');
    sessionStorage.setItem('review-refreshed', '1'); location.reload(); return;
  }
  await wait(() => document.querySelector('[data-call-cancel]') && document.querySelector('[data-missing-handoff]'), '刷新后队列和交接卡片丢失');
  ok(!document.querySelector('[data-batch-review]') && !$('progressRelay').textContent.includes('阶段末的工作'), '旧阶段末记录仍显示集中审核');
  ok($('progressRelay').textContent.includes('等 Codex 空出来（第 1 位）'), '排队位置未显示');
  const take = [...document.querySelectorAll('[data-call-take]')];
  ok(take.length === 2, '排队项缺少接办按钮');
  const queuedId = take[1].dataset.callTake;
  take[1].click();
  await wait(() => document.querySelector('[data-call-take]')?.dataset.callTake === queuedId, '接办没有移动原交接');
  document.querySelector('[data-call-handled]').click();
  await wait(() => document.querySelectorAll('[data-call-take]').length === 1, '已处理的交接还留在队列里');
  await wait(() => document.body.textContent.includes('已处理：手动处理的审核'), '未显示已处理记录');
  ok($('progressWaiting').textContent.includes('Codex 这轮结束了，没有交给任何人'), '缺失卡片没进等你处理：' + $('progressWaiting').textContent);
  await openLane('复验附栏');
  ok($('progressWaiting').querySelector('[data-missing-handoff]'), '换附栏时当前空间的补交接卡消失');
  await openLane('');
  const missing = document.querySelector('[data-missing-handoff]');
  ok([...missing.querySelector('select').options].map(o => o.value).join() === ',claude', '作者未从补交接人选排除或缺少自动分配');
  ok(missing.querySelector('select').value === '', '默认不是交给空闲成员');
  document.querySelector('[data-call-cancel]').click();
  await wait(() => !document.querySelector('[data-call-cancel]'), '不用了未撤掉排队交接');
  document.querySelector('[data-handoff]').click();
  await wait(() => !document.querySelector('[data-missing-handoff]'), '补交接后卡片未消失');
  await wait(() => S.members.find(m => m.id === 'claude') && !document.querySelector('[data-card="claude"]'), '补交接没有结束');
  const real = await act('progress');
  const now = Date.now() / 1000;
  const failure = {id: 'relay-failure', member: 'claude', title: '接力原失败', started: now - 30, ended: now,
    task_status: '已停止', status: '失败', tests: [], unverified: [], metadata: {relay: ['failed', 0]}};
  const stuck = {...failure, id: 'stuck', ended: null, task_status: '进行中', status: '进行中',
    metadata: {stalled: {'第几次': 2, '步骤': '测试', '分钟': 2}}};
  const draw = (resumed, ended) => ProgressUI.setState({...S, progress: {...real,
    members: [], executions: [failure, {...stuck, ended: ended ? now : null}], relay: {runs: {
      failed: {halted: true, steps: [{member: 'claude', status: '失败', resumed_to: resumed ? 'new' : undefined}]},
      review: {steps: [{member: 'codex', status: '完成', reviewer: '用户', review: ended ? '通过' : '待验收',
        what: '测试待验收', output: {'交付': '测试交付'}}]}
    }}}});
  draw(false, false);
  draw(false, false);
  ok($('progressIssues').querySelector('[data-resume="relay-failure"]'), '接力尚未确认恢复，原失败卡已丢失');
  ok($('progressWaiting').querySelectorAll('[data-stalled="stuck"] [data-stop]').length === 1, '卡住提醒重绘后重复或丢了停止入口');
  ok($('progressWaiting').querySelectorAll('[data-user-review="review"] [data-verdict]').length === 2, '待验收卡重绘后重复或丢了验收按钮');
  draw(true, true);
  ok(!$('progressIssues').querySelector('[data-resume="relay-failure"]') && $('progressOldTasks').textContent.includes('已经接着做了'),
    '确认恢复接力后原失败卡没有归档');
  ok(!$('progressWaiting').querySelector('[data-stalled],[data-user-review]'), '结束和已验收的卡还在等你处理');
  ok(!errors.length, errors.join(';'));
  await act('test_result', {result:'PROGRESS_WINDOW_OK'});
})().catch(e => act('test_result', {result:String(e.stack || e)}));
'''


CHECK = r'''
const errors = [];
const report = result => fetch('/api/do/test_result', {method:'POST', headers:{'Content-Type':'application/json',
  'X-Leswi-Token':new URLSearchParams(location.search).get('t')}, body:JSON.stringify({result, space:S?.space?.id})});
addEventListener('error', e => errors.push(e.message));
addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
// Listen before checking, so a fast event cannot fall between the check and the subscription.
// The deadline only diagnoses a missing event; no sleep or retry count decides when to assert.
const appEvent = onEvent;
onEvent = (kind, data) => { const result = appEvent(kind, data); dispatchEvent(new Event('progress-test-event')); return result; };
const wait = (check, description) => new Promise((resolve, reject) => {
  const finish = error => {
    observer.disconnect(); clearTimeout(deadline); removeEventListener('progress-test-event', inspect);
    if (error) reject(error); else resolve();
  };
  const inspect = () => { try { if (check()) finish(); } catch (error) { finish(error); } };
  const observer = new MutationObserver(inspect);
  observer.observe(document, {subtree:true, childList:true, attributes:true, characterData:true});
  addEventListener('progress-test-event', inspect);
  const deadline = setTimeout(() => finish(Error('等待失败：' + description + ' / ' + errors.join(';'))), 10000);
  inspect();
});
const ok = (v, text) => { if (!v) throw Error(text); };
// Codex's own buttons. The window's send to @Claude starts a real Claude round; while its card is up it sorts first,
// so a bare querySelector('[data-stop]') could stop or interject Claude's short round instead (flaky until 11-12).
const codex = sel => document.querySelector('[data-card="codex"] ' + sel);
const interjectBox = () => document.querySelector('#progressMembers .interjection');
function typeInterjection(text) {
  const field = interjectBox().querySelector('textarea');
  field.value = text;
  field.dispatchEvent(new Event('input', {bubbles:true}));
  return field;
}
function dropInterjectionText(name, text) {
  const transfer = new DataTransfer();
  transfer.items.add(new File([text], name, {type:'text/plain'}));
  interjectBox().dispatchEvent(new DragEvent('drop', {dataTransfer:transfer, bubbles:true, cancelable:true}));
}
(async () => {
  if (sessionStorage.getItem('progress-refreshed')) return;
  await wait(() => document.querySelector('[data-interject]') && document.querySelector('[data-build="ask"]'), '完整页面');
  ok(!$('progressPanel').hidden, '面板默认展开');
  ok($('progressPanel').getBoundingClientRect().right <= innerWidth, '面板超出窗口');
  ok(getComputedStyle($('progressPanel')).position === (innerWidth <= 1100 ? 'fixed' : 'static'), '宽窄布局没有切换');
  ok($('working').textContent === '', '工作状态仍在输入框上面');
  const callNotes = [...$('thread').querySelectorAll('.note')];
  ok(callNotes.length === 2 && callNotes[0].textContent.includes('Claude 开始做 Codex 12:00 交代的事：测试派活') && callNotes[1].textContent.includes('软件把 Claude 的结果交回给 Codex：测试派活'), '开工和交回提示未恢复到聊天里，或普通系统提示留在聊天里');
  ok(callNotes[0].previousElementSibling.dataset.messageId && callNotes[0].previousElementSibling.textContent.includes('完成了检查') && callNotes[1].previousElementSibling === callNotes[0], '恢复的派活提示没有放在对应回复后');
  ok(callNotes[0].previousElementSibling.querySelector('.reply-timing').textContent.includes('工作记录 工1'), '回复下面没有实际工作记录编号');
  ok(!$('progressBody').textContent.includes('测试派活'), '开工和交回提示重复放进面板');
  ok($('progressWaiting').textContent.includes('等你同意'), '待同意卡片没有迁移');
  const order = [...$('progressBody').querySelectorAll('#progressWaitBox, #progressMembers, #progressRelay, #progressTasks, #progressHistory')].map(el => el.id);
  ok(order.join() === 'progressWaitBox,progressMembers,progressRelay,progressTasks,progressHistory', '等你处理没有放在最上面：' + order);
  ok(getComputedStyle($('progressWaiting').firstElementChild).backgroundColor === 'rgba(226, 180, 95, 0.09)', '等你处理没有灯光黄底');
  ok(!$('progressHistory').open, '历史默认没有折起');
  ok($('progressOldTasks').textContent.includes('很早以前的任务') && !$('progressTasks').textContent.includes('很早以前的任务'), '更早的任务没有收进历史');
  ok(!$('progressBody').textContent.includes('暂无下一棒'), '还显示暂无下一棒');
  ok(/Codex\s*→\s*Claude/.test($('progressRelay').textContent), '接力链没有成员名字：' + $('progressRelay').textContent);
  ok(!$('progressBody').querySelector('[data-idle]') && !$('progressMembers').querySelector('[data-card="claude"]'), '右栏仍在重复列空闲成员');
  ok(!$('progressDetails').open && $('progressRelay').closest('#progressDetails'), '交接和任务没有合并收起');
  const compactCard = document.querySelector('[data-card="codex"]');
  ok(!compactCard.classList.contains('open') && !compactCard.querySelector('.progress-more').checkVisibility()
    && compactCard.querySelector('[data-stop]').checkVisibility(), '进度详情未收起或停止键被藏住');
  ok(document.querySelector('[data-card="codex"] img.av'), '卡片没有头像');
  const mainWorker = document.querySelector('#spaces .space.current .lane-workers [data-av="codex"]');
  ok(mainWorker && getComputedStyle(mainWorker.nextElementSibling).animationName === 'pulse', '主栏没显示在干活的头像和闪烁黄点');
  const doing = document.querySelector('[data-card="codex"] .progress-doing');
  ok(doing.textContent === '正在写：app.js', '正在做什么没有说人话：' + doing.textContent);
  ok(!/powershell|\\\\|C:\\/.test(document.querySelector('[data-card="codex"]').textContent), '卡片里还有原始命令或路径');
  ok([...document.querySelectorAll('.progress-card')].every(c => c.scrollWidth <= c.clientWidth + 1), '文字挤出了卡片');
  ok([...document.querySelectorAll('[data-card="codex"] .progress-segments small')].map(s => s.textContent).join('/') === '分析/生成/检查/交付', '四段名字不对');
  // 2026-11-12: who is working shows above the input too; buttons with white text keep their coloured face.
  ok(!$('workingBar').hidden && $('workingBar').querySelector('[data-goto="codex"] img.av') && $('workingBar').textContent.includes('Codex'), '输入框上方没有干活状态栏');
  const yes = $('progressWaiting').querySelector('button.primary');
  ok(yes && getComputedStyle(yes).backgroundColor !== getComputedStyle(yes).color && yes.textContent.trim(), '按钮白字白底看不见');
  const held = $('progressWaiting').querySelector('[data-held]');
  ok(held?.querySelector('[data-close-held]')?.textContent === '关闭', '待处理卡没有关闭按钮');
  held.querySelector('[data-close-held]').click();
  ok(!held.closest('#progressWaiting') && held.closest('#progressDone') && held.querySelector('[data-yes]'),
    '关闭待处理卡后还在提醒，或丢掉了继续入口');
  // A decision handed to the user leaves once the user answers through the window's own send.
  const decision = {from:'claude', reason:'交给用户等决定', text:'交给用户等决定：Claude；等待用户回话，本棒不再派发。', resumable:false};
  onEvent('call_stopped', decision);
  ok($('progressWaiting').textContent.includes('交给用户等决定'), '交给用户等决定没有进等你处理');
  // That send starts Claude's real round about half a second later. Let it end before going on: while her card is up
  // it counts as a second worker and a second active stage (flaky until 2026-11-12). Her reply text and her card are
  // updated separately, so only the engine's own 'free' for her, heard from before the send, says the round is over.
  let claudeFree = false;
  const engineEvent = onEvent;
  onEvent = (kind, d) => { if (kind === 'free' && d && d.member === 'claude') claudeFree = true; return engineEvent(kind, d); };
  $('input').value = '@Claude 我在窗口里回话了';
  $('send').click();
  await wait(() => !$('progressWaiting').textContent.includes('交给用户等决定'), '正常发送确认后卡片没有消掉');
  await wait(() => claudeFree && !$('progressMembers').querySelector('[data-card="claude"]'), 'Claude 这一轮结束');
  onEvent = engineEvent;
  // The same words handed over again later are a new decision, not a replay.
  onEvent('call_stopped', decision);
  ok($('progressWaiting').textContent.includes('交给用户等决定'), '同内容的新待决定提示被吞掉');
  // Work and history replies share one renderer, with local pictures placed at the relevant paragraph.
  const richText = ['结论先看命中率。','| 成功次数 | 概率 |','| --- | ---: |','| 0 次 | 34.87% |','',
    '```leswi-bars','[["零次",34.87],["一次",38.74]]','```','','图例：','![参考图](attachment:1)','下面继续。'].join('\n');
  const richFiles = [
    {image:true, original:899987, index:1, url:'/icon.png', name:'reference.png'},
    {image:true, original:899987, index:2, url:'/icon.png', name:'unused.png'},
  ];
  for (const compact of [false, true]) {
    const rich = messageEl({id:899987, member:'codex', text:richText, files:richFiles}, compact);
    const body = rich.querySelector('.md'), table = body.querySelector('table');
    ok(body.firstElementChild.tagName === 'P' && table.tHead.rows.length === 1 && table.tBodies[0].rows.length === 1
       && table.rows[1].cells[1].dataset.align === 'end', '紧接正文的表格或数字列对齐没有生效');
    ok(body.querySelectorAll('.reply-bars li').length === 2 && body.querySelectorAll('.reply-bar > span')[1].style.width === '100%', '柱状图缺值或比例错误');
    const inBody = body.querySelector('.pics');
    ok(inBody.nextElementSibling.textContent === '下面继续。' && inBody.textContent.includes('参考图')
       && rich.querySelectorAll('img[data-full]').length === 2 && rich.querySelectorAll('img[alt="reference.png"]').length === 1,
       '图片未按正文位置显示、有重复，或未定位图片丢了');
  }
  const invalidRich = md('```leswi-bars\n[["<img>",-2]]\n```\n\n![备用说明](attachment:99)');
  ok(invalidRich.includes('<pre>') && invalidRich.includes('备用说明') && !invalidRich.includes('<img>'), '坏图表和缺失图片没有安全回退');
  // A simple Mermaid flowchart draws as rows of cards; anything rows and arrows cannot say exactly stays code.
  const flowHost = document.createElement('div');
  flowHost.innerHTML = md(['```mermaid','flowchart TD','  A[主 Leswi<br>写剧本] --> B[演示版<br>自动打字]','  A --> C["OBS 录制"]',
    '  B & C --> D[剪辑<script>]','  D -->|不合格| E(审核)','```'].join('\n'));
  const flowRows = [...flowHost.querySelectorAll('.reply-flow-row')].map(row => row.children.length);
  ok(flowRows.join() === '1,2,1,1' && flowHost.querySelector('.reply-flow-card span').textContent === '写剧本'
     && flowHost.querySelectorAll('.reply-flow-arrow')[2].textContent === '↓不合格' && !flowHost.querySelector('script')
     && !flowHost.querySelector('pre'), '简单流程图没有画成卡片、分行或标注不对');
  for (const odd of ['flowchart TD\n  A --> B\n  B --> A', 'flowchart TD\n  A --> B\n  A --> C\n  B --> D\n  C --> E',
                     'flowchart TD\n  A --> B --> C\n  A --> C', 'flowchart TD\n  subgraph X\n  A --> B\n  end', 'sequenceDiagram\n  A->>B: hi',
                     'flowchart TD\n  A --- B', 'flowchart TD\n  A ==> B\n  A -.-> C',
                     'flowchart TD\n  A --> B\n  A --> B\n  C[独立备注]'])
    ok(md('```mermaid\n' + odd + '\n```').startsWith('<pre>'), '画不准的流程图没有照旧显示成代码：' + odd);
  // Work openings keep their original position; another member and the user can speak before the final report.
  onEvent('partial', {member:'codex', text:'我先读文件。', opening:true});
  const opening = writing.codex, beforeOpening = [...$('thread').children].indexOf(opening);
  onEvent('user', {id:899990, text:'动手期间的新消息', files:[]});
  const middleUser = $('thread').lastElementChild;
  onEvent('reply', {member:'claude', id:899991, text:'另一位成员先说完了。'});
  const middleReply = $('thread').lastElementChild;
  onEvent('partial', {member:'codex', text:'我先读文件。\n\n收到，保留原做法。', opening:true});
  onEvent('build_done', {member:'codex', changes:{}});  // Completion clears panel status before the reply arrives.
  onEvent('reply', {member:'codex', id:899992, text:'正式完成报告。'});
  const finalReply = $('thread').lastElementChild;
  ok(finalReply.dataset.messageId === '899992' && finalReply.querySelector('.md').textContent === '正式完成报告。', '动手正式回复没有追加到最底下');
  ok([...$('thread').children].indexOf(opening) === beforeOpening && opening.nextElementSibling === middleUser && middleUser.nextElementSibling === middleReply && middleReply.nextElementSibling === finalReply, '开工气泡原位或期间消息顺序改变');
  ok(opening.querySelector('.md').textContent === '我先读文件。收到，保留原做法。' && !opening.classList.contains('writing') && !writing.codex, '开工和插话回应未完整保留或仍被当作草稿');
  onEvent('free', {member:'codex'});
  ok(opening.isConnected && finalReply.isConnected, '本轮释放时删掉了保留气泡或正式回复');
  // A late interjection can stream a final body before the server knows the step has no tools.
  onEvent('partial', {member:'codex', text:'先核对。\n\n收到最后的补充。正式正文。', opening:true});
  const correctedOpening = writing.codex;
  onEvent('partial', {member:'codex', text:'先核对。\n\n收到最后的补充。', opening:true});
  onEvent('reply', {member:'codex', id:899995, text:'正式正文。'});
  ok(correctedOpening.isConnected && correctedOpening.querySelector('.md').textContent === '先核对。收到最后的补充。', '尾段去重丢掉插话回应');
  ok([...$('thread').querySelectorAll('.md')].filter(el=>el.textContent.includes('正式正文。')).length === 1, '正式正文仍留在两个气泡');
  onEvent('partial', {member:'codex', text:'只有最终报告。', opening:true});
  const finalOnlyDraft = writing.codex;
  onEvent('partial', {member:'codex', text:'', opening:true});
  onEvent('reply', {member:'codex', id:899996, text:'只有最终报告。'});
  ok(!finalOnlyDraft.isConnected && !writing.codex && $('thread').lastElementChild.dataset.messageId === '899996', '纯正式正文的草稿未清掉');
  // 2026-12-11: a held final stays on screen through the file checks, then the reply takes its place.
  onEvent('partial', {member:'codex', text:'晚上好！', opening:true});
  const heldDraft = writing.codex, heldAt = [...$('thread').children].indexOf(heldDraft);
  onEvent('partial', {member:'codex', text:'', opening:true, held:true});
  ok(heldDraft.isConnected && heldDraft.querySelector('.md').textContent === '晚上好！', '写完的字在正式回复到之前消失了');
  onEvent('reply', {member:'codex', id:899997, text:'晚上好！'});
  ok(!heldDraft.isConnected && !writing.codex && [...$('thread').children][heldAt].dataset.messageId === '899997', '正式回复没有原位换掉保留的字');
  onEvent('partial', {member:'codex', text:'先核对。\n\n最后的正文。', opening:true});
  const heldOpening = writing.codex;
  onEvent('partial', {member:'codex', text:'先核对。', opening:true, held:true});
  ok(heldOpening.querySelector('.md').textContent === '先核对。最后的正文。', '开工后写的正文在正式回复到之前消失了');
  onEvent('reply', {member:'codex', id:899998, text:'最后的正文。'});
  ok(heldOpening.isConnected && heldOpening.querySelector('.md').textContent === '先核对。' && $('thread').lastElementChild.dataset.messageId === '899998', '正式回复到了以后开工气泡没有只留开工说明');
  // No spoken opening means no empty bubble, including explicit whitespace-only partial events.
  const countBeforeSilent = $('thread').children.length;
  onEvent('partial', {member:'codex', text:' \n ', opening:true});
  ok($('thread').children.length === countBeforeSilent && !writing.codex, '静默开工留下空气泡');
  onEvent('reply', {member:'codex', id:899993, text:'静默开工的正式回复。'});
  ok($('thread').children.length === countBeforeSilent + 1 && $('thread').lastElementChild.dataset.messageId === '899993', '无开工说明时没有只追加正式回复');
  // The next plain chat still replaces only its own draft, not the previous retained opening.
  onEvent('partial', {member:'codex', text:'普通聊天草稿。', opening:false});
  const chatDraft = writing.codex, countBeforeChat = $('thread').children.length;
  onEvent('reply', {member:'codex', id:899994, text:'普通聊天正式回复。'});
  ok(!chatDraft.isConnected && $('thread').children.length === countBeforeChat && $('thread').lastElementChild.dataset.messageId === '899994' && opening.isConnected, '普通聊天被改成重复气泡或覆盖旧开工说明');
  // A decision handed to the user waits until the user speaks, then leaves.
  onEvent('user', {id: 900000, text: '我回话了', files: []});
  ok(!$('progressWaiting').textContent.includes('交给用户等决定') && $('progressDone').textContent.includes('交给用户等决定'), '用户回话后卡片没有消掉');
  // A streamed reply replaces its draft; the same words handed over after each of two such replies are two decisions.
  const handed = {from:'codex', reason:'交给用户等决定', text:'交给用户等决定：Codex；流式回复之后', resumable:false};
  for (const id of [900001, 900002]) {
    onEvent('partial', {member:'codex', text:'写到一半'});
    onEvent('reply', {member:'codex', text:'正式回复' + id, id, session:S.session});
    onEvent('call_stopped', handed);
  }
  ok([...$('progressWaiting').children].filter(n => n.textContent.includes('流式回复之后')).length === 2, '流式回复后同内容的新待决定提示被吞掉');
  onEvent('user', {id: 900003, text: '都看到了', files: []});
  ok(!$('progressWaiting').textContent.includes('流式回复之后'), '用户回话后流式回复后的卡片没有消掉');
  $('progressWaiting').querySelector('[data-no]').click();
  await wait(() => $('progressDone').textContent.includes('你没有同意') && !$('progressWaiting').textContent.includes('你没有同意'), '点了按钮的卡片离开等你处理');
  const power = S.power_on; S.power_on = false;
  onEvent('build_start', {member:'claude', project:S.project, what:'已同意的任务', started:Date.now()/1000});
  S.power_on = power;
  const startNote = document.querySelector('.member-notices[data-member="claude"]');
  ok(startNote.textContent.includes('你已同意，开始动手') && !startNote.textContent.includes('开着最大权限'), '单独同意误说成最大权限');
  onEvent('notice', {member:'claude', text:'停止没有生效：她已经开始了新的一步', stop_invalidated:true});
  ok(!$('toast').hidden && $('toast').textContent === '停止没有生效：她已经开始了新的一步', '停止失效没有即时提示');
  const title = document.querySelector('[data-card="codex"] .progress-title');  // the long title, not whichever card is first
  ok(title.scrollWidth > title.clientWidth, '标题没有截短');
  title.click();
  const opened = title.closest('[data-card]');
  ok(opened.classList.contains('open') && opened.querySelector('.progress-full').textContent.length > 100, '点卡片不能展开看全文');
  ok(opened.querySelector('.progress-log').textContent.includes('正在改：app.js'), '展开后没有活动记录');
  ok(opened.querySelectorAll('.progress-segments .active').length === 1, '当前段数量');
  ok([...opened.querySelectorAll('.progress-segments .active small')].some(x => x.textContent === '生成'), '再次修改后阶段没有回退');
  ok(![...opened.querySelectorAll('.progress-segments .done small')].some(x => x.textContent === '检查'), '旧测试仍标绿');
  ok($('progressTasks').textContent.includes('再次修改前运行'), '旧测试提示丢失');
  ok($('thread').textContent.includes('本条用时'), '逐条回复用时缺失');
  ok($('progressRecords').textContent.includes('测试发布结果'), '刷新后系统提示未恢复');
  const beforeWake = api;
  let wakeShown = false, releaseWakePoll;
  const wakePoll = new Promise(resolve => { releaseWakePoll = resolve; });
  api = async (path, body) => {
    if (path === '/api/do/progress' && wakeShown) await wakePoll;
    const result = await beforeWake(path, body);
    if (path === '/api/do/progress') {
      const task = result.members.find(m => m.member === 'codex').execution;
      Object.assign(task, {waking: true, pulse: null, seconds: 12});
      wakeShown = true;
    }
    return result;
  };
  try {
    await ProgressUI.fetchProgress(true);
    ok(codex('.progress-doing').textContent.includes('电脑已唤醒，等待任务响应'), '唤醒后仍显示思考');
    ok($('workingBar').textContent.includes('等待响应'), '输入框上方没有显示等待响应');
    const clock = codex('.progress-time [data-seconds]');
    clock.dataset.live = Date.now() - 679 * 60_000;
    await wait(() => clock.textContent === '14 秒', '唤醒后等待计时刷新');
    ok(!codex('.progress-time').textContent.includes('分'), '页面把电脑休眠时间加回任务用时');
  } finally {
    api = beforeWake;
    releaseWakePoll();
    await ProgressUI.fetchProgress(true);
  }
  $('input').value = '普通草稿';
  codex('[data-interject]').click();
  ok(codex('.interjection') && document.activeElement === codex('.interjection textarea'), '插话没有在对应工作卡中聚焦');
  ok(interjectBox().textContent.includes('等她接收确认后会显示已送到'), '插话文案不准确');
  dropInterjectionText('填满.txt', '字'.repeat(2000));
  await wait(() => interjectBox().textContent.includes('填满.txt'), '插话附件上传');
  await upload(new File(['普通附件'], '普通.txt'));
  ok(pending[0].chars === 4, '插话附件占了普通草稿的正文额度');
  const realFetch = window.fetch;
  let resumeUpload, uploadReturned;
  const hold = new Promise(resolve => resumeUpload = resolve), returned = new Promise(resolve => uploadReturned = resolve);
  const discarded = [];
  window.fetch = async (url, options) => {
    const response = await realFetch(url, options);
    if (String(url).includes('/api/upload?')) { uploadReturned(); await hold; }
    if (String(url).includes('/progress_discard_uploads')) {
      discarded.push(response.ok);
      dispatchEvent(new Event('progress-test-event'));
    }
    return response;
  };
  dropInterjectionText('迟到.txt', '迟到');
  await returned;
  interjectBox().querySelector('[data-interject-cancel]').click();
  ok(!interjectBox(), '取消插话失败');
  codex('[data-interject]').click();
  resumeUpload();
  await wait(() => discarded.length === 2, '取消后清理已上传和迟到的文件');
  ok(discarded.every(Boolean) && (await act('test_uploads')).join() === '普通.txt', '取消后残留了文件或清掉了普通附件');
  const field = typeInterjection('等这一轮结束后再看到的插话');
  const photo = new DataTransfer(), files = new DataTransfer();
  photo.items.add(new File([await (await fetch('/icon.png')).arrayBuffer()], '参考.png', {type:'image/png'}));
  field.dispatchEvent(new ClipboardEvent('paste', {clipboardData:photo, bubbles:true, cancelable:true}));
  await wait(() => interjectBox().querySelector('img'), '粘贴插话图片');
  const imageDrag = new DataTransfer();
  imageDrag.setData('text/uri-list', interjectBox().querySelector('img').src);
  field.dispatchEvent(new DragEvent('drop', {dataTransfer:imageDrag, bubbles:true, cancelable:true}));
  await wait(() => interjectBox().querySelectorAll('img').length === 2, '拖入窗口内的图片');
  interjectBox().querySelector('.attachment-remove').click();
  ok(interjectBox().querySelectorAll('img').length === 1, '移除插话附件失败');
  await wait(() => discarded.length === 3, '移除插话附件后释放服务端文件');
  window.fetch = realFetch;
  ok((await act('test_uploads')).sort().join() === ['普通.txt','参考.png'].sort().join(), '移除了错误的附件');
  files.items.add(new File(['插话资料'], '说明.txt', {type:'text/plain'}));
  for (const name of ['dragenter','dragover','drop']) {
    field.dispatchEvent(new DragEvent(name, {dataTransfer:files, bubbles:true, cancelable:true}));
  }
  await wait(() => interjectBox().textContent.includes('说明.txt'), '拖入插话文件');
  ok($('dropzone').hidden && pending.length === 1 && pending[0].name === '普通.txt', '拖放误入普通输入框');
  field.focus(); field.setSelectionRange(1, 3);
  await ProgressUI.fetchProgress(true);
  ok(document.activeElement === field && field.selectionStart === 1 && field.selectionEnd === 3, '轮询丢失插话选区');
  ok(interjectBox().scrollWidth <= interjectBox().clientWidth + 1, '插话框超宽');
  interjectBox().querySelector('[data-interject-send]').click();
  await wait(() => $('progressInbox').textContent.includes('等这一轮结束后再看到的插话'), '插话入队');
  const queuedFiles = (await act('progress')).inbox.find(r => r.text === '等这一轮结束后再看到的插话').files;
  ok(queuedFiles.map(f => f.name).join() === '参考.png,说明.txt', '插话的图片或文件不对');
  ok(!interjectBox() && $('input').value === '普通草稿' && pending.length === 1 && pending[0].name === '普通.txt',
    '插话发送后普通草稿或附件丢失');
  $('input').value = ''; $('chips').querySelector('.attachment-remove').click();
  ok(!$('thread').textContent.includes('等这一轮结束后再看到的插话'), '未送达的插话提前进入聊天');
  document.querySelector('[data-inbox="resend"]').click();
  await wait(() => !document.querySelector('[data-inbox="resend"]'), '插话重新送出');
  document.querySelector('[data-delete="delete"]').click();
  await wait(() => !$('progressInbox').textContent.includes('删除这条'), '插话删除');
  codex('[data-stop]').click();
  await wait(() => codex('[data-stop]').textContent.includes('立即停止'), '停止倒数');
  codex('[data-stop-undo]').click();
  await wait(() => codex('[data-stop]').textContent === '停止', '撤销停止');
  codex('[data-interject]').click();
  $('progressToggle').click();
  ok($('progressPanel').classList.contains('collapsed') && getComputedStyle($('progressBody')).display === 'none', '收起没有生效');
  for (const text of ['Claude 开始做 Codex 12:01 交代的事：实时派活', '软件把 Claude 的结果交回给 Codex：实时派活']) {
    onEvent('notice', {text, kind:'call_started', kept:true});
    const line = $('thread').lastElementChild;
    ok(line.textContent === text && line.checkVisibility(), '面板收起时实时派活提示不可见');
  }
  ok(!$('progressBody').textContent.includes('实时派活'), '实时派活提示重复放进面板');
  onEvent('notice', {kind:'call_started', lane:'另一个附栏', text:'只属于另一栏的交接记录'});
  onEvent('call_stopped', {lane:'另一个附栏', reason:'交给用户等决定', text:'交给用户等决定：另一栏待确认', resumable:false});
  ok(!$('thread').textContent.includes('只属于另一栏') && !$('progressWaiting').textContent.includes('另一栏待确认'),
    '另一附栏的实时交接或待处理卡出现在当前栏');
  ok($('progressCounts').textContent.includes('1 人工作中'), '收起后人数丢失');
  ok(!$('workingBar').hidden, '收起后输入框上方没有状态栏');
  $('workingBar').querySelector('[data-goto="codex"]').click();
  ok(!$('progressPanel').classList.contains('collapsed') && document.querySelector('[data-card="codex"]').classList.contains('flash'), '点状态栏没有展开面板并找到她的卡片');
  $('progressToggle').click();
  if (!sessionStorage.getItem('progress-refreshed')) {
    sessionStorage.setItem('progress-refreshed', '1'); location.reload(); return;
  }
})().catch(e => report('PROGRESS_WINDOW_FAILED: ' + e.stack));
if (sessionStorage.getItem('progress-refreshed')) (async () => {
  await wait(() => S && document.querySelector('[data-interject]') && $('progressRecords').textContent.includes('测试发布结果'), '刷新后的状态');
  ok($('progressPanel').classList.contains('collapsed'), '刷新丢失收起状态');
  const restoredCalls = [...$('thread').querySelectorAll('.note')].filter(n => n.textContent.includes('测试派活'));
  ok(restoredCalls.length === 2 && restoredCalls.every(n => n.checkVisibility()), '面板收起并刷新后开工和交回提示丢失或不可见');
  ok(!$('progressWaiting').textContent.includes('测试待处理卡') && $('progressDone').querySelector('[data-held] [data-yes]'),
    '刷新后关闭的待处理卡重新弹出，或丢掉了继续入口');
  $('progressToggle').click();
  // The first scenario only runs before the reload.
  codex('[data-stop]').click();
  await wait(() => codex('[data-stop]').textContent.includes('立即停止'), '再次停止倒数');
  await act('test_wait_stopped');
  await refresh();
  ok(codex('[data-stop]').textContent === '正在停止', '真实五秒停止事件没有显示在窗口');
  await act('test_finish'); await ProgressUI.fetchProgress();
  ok([...$('progressTasks').querySelectorAll('h4')].some(h => h.textContent === '已停止') && $('progressTasks').querySelector('[data-resume]'), '已停止或接着做按钮丢失');
  ok($('progressTasks').querySelector('[data-dismiss]').textContent === '不用了', '已停止的任务没有「不用了」');
  ok(![...$('progressTasks').querySelectorAll('h4')].some(h => h.textContent === '进行中'), '停下的任务还算进行中');
  document.querySelector('[data-resume]').click();
  await wait(() => !document.querySelector('[data-resume]') && $('progressCounts').textContent.includes('0 人工作中'), '接着做完成');
  const otherButton = [...$('spaces').querySelectorAll('button')].find(b => b.textContent.includes('第二个测试空间'));
  otherButton.click();
  await wait(() => S.space.id === __OTHER__ && document.querySelector('#spaces button.current').title === '第二个测试空间' && !$('progressMembers').textContent.includes('这个标题很长'), '切换空间');
  ok(!interjectBox() && !$('progressRecords').textContent.includes('测试发布结果'), '空间数据混到另一空间');
  const homeButton = [...$('spaces').querySelectorAll('button')].find(b => b.title === __HOME_NAME__);
  homeButton.click();
  await wait(() => S.space.id === __HOME__ && $('progressRecords').textContent.includes('测试发布结果'), '切回原空间');
  $('statsBtn').click();
  await wait(() => !$('modal').hidden && $('dialog').textContent.includes('分类用时'), '统计');
  ok($('dialog').textContent.includes('干活（动手、审核）'), '审核用时未单列');
  ok($('dialog').textContent.includes('花费仅含有价格及完整用量记录的调用；未计价 1 次'), 'DeepSeek 计价说明缺失');
  $('modal').hidden = true;
  const sendApi = api, sentText = '@Claude 改  然后我挨个界面测试 直到一切都简单通畅';
  let sawDirectSend = false;
  api = async (path, body) => {
    if (path === '/api/do/send' && body.text === sentText) {
      const card = $('progressSending');
      ok(card.hidden, '明确点名的消息显示了自动分派');
      ok(!$('progressMembers').textContent.includes('正在思考'), '还没调用就显示正在思考');
      sawDirectSend = true;
      throw new Error('本地模拟拒绝发送');
    }
    return sendApi(path, body);
  };
  $('input').value = sentText;
  await send(); api = sendApi;
  ok(sawDirectSend && $('progressSending').hidden && $('input').value === sentText, '发送失败后未清除分派状态或恢复输入');
  $('input').value = ''; grow(); editDraft();
  await act('mode', {mode: 'auto'}); await refresh();
  const pendingBeforeRouting = sending.size;
  $('input').value = '这两种排版该选哪种？'; await send();
  await wait(() => $('progressSending').checkVisibility(), '实际选人时显示分派');
  ok($('progressSending').textContent === '已收到，正在分派', '实际选人时的进度提示异常');
  await act('test_finish_routing');
  await wait(() => $('progressSending').hidden && sending.size === pendingBeforeRouting, '选人结束后清除分派状态');
  // Complete the selected execution between choosing the target and pressing send.
  const originalEvent = onEvent;
  let ordinaryUser = null, ordinaryDone = false, ordinaryText = '', ordinaryFailure;
  onEvent = (kind, data) => {
    if (kind === 'failed') ordinaryFailure = data;
    if (kind === 'user' && data.text === ordinaryText) ordinaryUser = data;
    if (kind === 'done' && ordinaryUser) ordinaryDone = true;
    originalEvent(kind, data);
  };
  for (const [mode, text, retry] of [['joint', '这一条要作为普通消息', 'same'], ['joint', '取消掉的草稿', 'cancel'],
      ['joint', '改之前的内容', 'edit'], ['discuss', '这一条仍然发给原成员'], ['free', '看看 Claude 上次说的那处']]) {
    await act('mode', {mode});
    await act('test_project', {choose:'A'});
    await act('test_take'); await refresh();
    if (mode === 'joint') { await act('test_project', {choose:'B'}); await refresh(); }
    codex('[data-interject]').click();
    if (mode !== 'joint') { await act('test_project', {choose:'B'}); await refresh(); }
    await act('test_complete');
    ordinaryUser = null; ordinaryDone = false; ordinaryFailure = null; ordinaryText = text;
    S.talking_to = {member:'claude'};
    $('input').value = '别清掉这份草稿';
    typeInterjection(text);
    if (mode === 'joint') {
      dropInterjectionText('跟随.txt', '跟着原任务');
      await wait(() => interjectBox().textContent.includes('跟随.txt'), '转普通消息前添加附件');
      dropInterjectionText('第二件.txt', '一起发送');
      await wait(() => interjectBox().textContent.includes('第二件.txt'), '转普通消息前添加第二件');
      await act('test_fail_fallback_once');
      interjectBox().querySelector('[data-interject-send]').click();
      await wait(() => ordinaryFailure || ordinaryUser, '转普通消息时保存失败');
      ok(ordinaryFailure?.text === '模拟转普通消息时第二件保存失败' && !ordinaryFailure.recorded,
        '转普通消息保存失败回执不符：' + JSON.stringify(ordinaryFailure));
      ok($('progressRecords').textContent.includes(ordinaryFailure.text), '工作记录区没有提示保存失败');
      ok(!ordinaryUser && !interjectBox().querySelector('[data-interject-send]').disabled &&
        interjectBox().querySelector('textarea').value === text && interjectBox().querySelectorAll('.attachment-remove').length === 2 &&
        $('input').value === '别清掉这份草稿', '失败后丢失草稿或附件');
      await loadThread();
      ok(!$('thread').textContent.includes(text), '重新载入聊天后看到了发送失败的插话');
      if (retry === 'cancel') {
        interjectBox().querySelector('[data-interject-cancel]').click();
        await loadThread();
        ok(!interjectBox() && !$('thread').textContent.includes(text) && $('input').value === '别清掉这份草稿',
          '取消后残留插话或影响了普通草稿');
        continue;
      }
      if (retry === 'edit') {
        ordinaryText = '最终改好的内容';
        typeInterjection(ordinaryText);
      }
    }
    interjectBox().querySelector('[data-interject-send]').click();
    await wait(() => ordinaryDone && !interjectBox(), '过期插话转普通消息：' + mode);
    ok(ordinaryUser.invited.length === 1 && ordinaryUser.invited[0] === 'codex', '普通消息没有发给原来选中的成员：' + mode);
    if (mode === 'joint') ok(ordinaryUser.files[0].name === '跟随.txt' && !(await act('test_uploads')).includes('跟随.txt'),
      '转普通消息后丢了附件或没有释放临时文件');
    if (mode === 'joint') {
      if (retry === 'edit') {
        await loadThread();
        ok(!$('thread').textContent.includes(text), '改发后聊天中还有失败的旧稿');
      }
      const lines = [...$('thread').querySelectorAll('[data-message-id]')].filter(el => el.textContent.includes(ordinaryText));
      ok(lines.length === 1 && lines[0].querySelectorAll('.file-card').length === 2 &&
        !(await act('test_uploads')).includes('第二件.txt'), '重试后没有仅保留一条含两个附件的消息');
    }
    ok($('toast').textContent === '她已经做完了，作为普通消息发给她', '没有提示普通消息');
    ok($('input').value === '别清掉这份草稿', '转普通消息覆盖了普通输入框');
    const projects = await act('test_project');
    ok(projects.current === projects.other, '插话改了普通消息的项目');
    const sent = (await act('progress')).executions.find(e => e.user_id === ordinaryUser.id);
    ok(sent?.project === projects.original, '插话没有使用原任务的项目：' + mode);
    $('input').value = '';
  }
  await act('test_project', {choose:'A'});
  await act('test_take'); await refresh();
  codex('[data-interject]').click();
  const refused = typeInterjection('保留给原项目');
  await act('test_complete');
  await act('test_project', {choose:'B', remove:true});
  interjectBox().querySelector('[data-interject-send]').click();
  await wait(() => $('toast').textContent.includes('原项目已不在清单里'), '原项目移除时拦截发送');
  ok(refused.value === '保留给原项目' && !refused.readOnly && refused.isConnected, '原项目移除后没有保留草稿');
  interjectBox().querySelector('[data-interject-cancel]').click();
  await act('test_project', {choose:'A'});
  await act('test_take');
  const receipt = await act('test_receipt_with_save_failure');
  await loadThread(); await ProgressUI.fetchProgress(true);
  const savedLine = '#thread [data-message-id="' + receipt.id + '"]';
  ok(document.querySelector(savedLine) && !document.querySelector(savedLine + ' .file-card'), '模拟保存失败后没有保留原话');
  ok(!document.querySelector('[data-inbox="retry-save"]'), '已送到的插话仍可重发');
  document.querySelector('[data-save-inbox="retry-save"]').click();
  await wait(() => !document.querySelector('[data-save-inbox="retry-save"]') &&
    document.querySelector(savedLine + ' .file-card-name')?.textContent === '补存.txt', '补存后原消息中显示附件');
  ok(document.querySelectorAll(savedLine).length === 1, '补存产生了第二条消息');
  // A real journal, progress poll and room-bound HTTP images. The default card stays compact.
  await act('test_take');
  await act('test_work_update', {text:'先核对 <b>页面</b>。', pictures:true});
  await ProgressUI.fetchProgress(true);
  const feed = () => codex('.progress-updates'), entries = () => codex('.progress-entries');
  await wait(() => feed()?.open && entries().querySelectorAll('img').length === 2, '工作过程没有自动展开');
  const updatesId = codex('[data-stop]').dataset.stop;
  I18N.set('en');
  ok(feed().querySelector('summary').textContent === 'Work updates' && entries().textContent.includes('先核对'),
    '英文界面没有翻译标题或改写了成员原话');
  I18N.set('zh');
  for (const space of [__OTHER__, __LIFE__]) {
    let blocked = false;
    try { await api(spacePath('/api/progress/' + updatesId, space)); } catch { blocked = true; }
    ok(blocked, '工作过程跨空间可读');
  }
  ok(!entries().querySelector('b') && entries().textContent.includes('<b>页面</b>') &&
    !$('thread').textContent.includes('先核对'), '过程内容被当作标签或混入聊天');
  entries().scrollIntoView();
  await wait(() => entries().querySelector('img').naturalWidth > 0, '截图没有从工作记录加载');
  entries().querySelector('button').click();
  ok(!$('viewer').hidden && $('viewer').querySelector('[data-v="count"]').textContent === '1 / 2', '同一轮截图不能一起放大');
  $('viewer').querySelector('[data-v="next"]').click();
  ok($('viewerImg').src === entries().querySelectorAll('img')[1].src, '截图翻页错位');
  Viewer.close();
  feed().querySelector('summary').click();
  const longUpdate = '完整进度内容。'.repeat(100) + '结尾仍在';
  await act('test_work_update', {text:longUpdate});
  await ProgressUI.fetchProgress(true);
  await wait(() => entries()?.textContent.includes('结尾仍在'), '长说明被截断');
  ok(!feed().open && entries().querySelectorAll('img').length === 2, '刷新强制展开或重复添加截图');
  feed().querySelector('summary').click();
  ok(entries().scrollTop > 0, '展开时没有跟到最新进度');
  await ProgressUI.fetchProgress(true);
  ok(entries().scrollHeight - entries().clientHeight - entries().scrollTop < 2, '展开后第一次刷新丢失了最新进度');
  entries().scrollTop = 0; entries().focus();
  await act('test_work_update', {text:'核对完毕'});
  await ProgressUI.fetchProgress(true);
  await wait(() => entries()?.textContent.includes('核对完毕'), '第三段说明未送到');
  ok(!entries().scrollTop, '刷新移动了阅读位置：' + entries().scrollTop);
  ok(document.activeElement === entries(), '刷新丢掉键盘焦点：' + document.activeElement.outerHTML.slice(0, 80));
  ok(entries().querySelectorAll('p').length === 3, '未按顺序显示三段进度：' + entries().textContent.slice(0, 80));
  await switchSpace(__OTHER__);
  ok(S.space.id === __OTHER__ && !feed(), '切走后仍显示原空间的工作过程');
  await switchSpace(__HOME__);
  await wait(() => entries()?.textContent.includes('核对完毕'), '切回后工作过程丢失');
  ok(!feed().open, '切回空间自动展开了正在进行的工作过程');
  feed().querySelector('summary').click();
  await ProgressUI.fetchProgress(true);
  ok(feed().open && entries().querySelectorAll('img').length === 2, '切回后手动展开的工作过程未保留');
  await act('test_complete'); await ProgressUI.fetchProgress(true);
  $('progressDetails').open = true;
  const past = () => document.querySelector('[data-detail="task-' + updatesId + '"]');
  ok(!feed() && !past().open, '做完后没有收起');
  past().open = true;
  await wait(() => past()?.querySelector('.progress-updates')?.textContent.includes('核对完毕'), '已完成的工作过程没有保留');
  past().querySelector('.progress-updates > summary').click();
  ok(past().textContent.includes(longUpdate) && past().querySelectorAll('.progress-entries img').length === 2,
    '回看丢失长文字或图片');
  past().open = false; $('progressDetails').open = false;
  // Receive the real queue acknowledgement after the user has switched spaces.
  await act('test_take'); await refresh();
  codex('[data-interject]').click();
  const originalApi = api;
  api = async (path, body) => {
    const result = await originalApi(path, body);
    if (path === '/api/do/progress_interject') {
      S = await originalApi('/api/do/space', {do:'switch', id:__LIFE__});
      ProgressUI.setState(S); await openDraft(S.space.id); renderSide(); renderTop();
      $('input').value = '新空间正在写的字';
    }
    return result;
  };
  typeInterjection('切空间时已经送出的插话');
  interjectBox().querySelector('[data-interject-send]').click();
  await wait(() => $('toast').textContent === '插话已登记，请回原空间查看是否送达。', '插话登记后切换空间');
  api = originalApi;
  ok($('toast').textContent === '插话已登记，请回原空间查看是否送达。', '切换空间后没有区分登记和送达：' + $('toast').textContent);
  ok($('input').value === '新空间正在写的字', '发送完成清掉了新空间的输入');
  S = await act('space', {do:'switch', id:__HOME__});
  ProgressUI.setState(S); await openDraft(S.space.id); renderSide(); renderTop();
  ok(!interjectBox(), '切回原空间仍保留已送出的插话框');
  const queued = (await act('progress')).inbox.filter(r => r.text === '切空间时已经送出的插话');
  ok(queued.length === 1 && queued[0].status === '排队中', '插话没有只排队一次');
  await act('test_complete');
  await wait(() => $('progressCounts').textContent.includes('0 人工作中'), '切空间时排队的插话送达');
  await act('test_take'); await refresh();
  const quickStop = codex('[data-stop]');
  const stopReplies = [];
  api = (path, body) => {
    const reply = originalApi(path, body);
    if (path === '/api/do/progress_stop' && body.execution === quickStop.dataset.stop) stopReplies.push(reply);
    return reply;
  };
  try {
    quickStop.click(); quickStop.click();
    ok(stopReplies.length === 2, '快速连点没有送出两次停止操作');
    ok((await Promise.all(stopReplies)).filter(r => r.deadline == null).length === 1, '第二次点击没有立即结束倒数');
  } finally { api = originalApi; }
  await wait(() => codex('[data-stop]')?.textContent === '正在停止', '连续两次停止没有送达');
  await act('test_complete');
  await act('test_take'); await refresh();
  const stillRunning = codex('[data-stop]').dataset.stop;
  for (const text of ['@Codex 发错人的测试消息', '@Codex 另一条照常排队']) {
    await act('send', {text});
  }
  const queuedCards = () => [...$('progressMembers').querySelectorAll('.progress-queued')];
  await wait(() => queuedCards().length === 2, '同一主栏的两条消息排队');
  const wrongCard = queuedCards().find(c => c.querySelector('.progress-title').textContent.includes('发错人'));
  const cancelQueued = wrongCard.querySelector('[data-queue-cancel]');
  ok(!wrongCard.open && cancelQueued?.checkVisibility(), '排队卡片折叠时看不到取消按钮');
  cancelQueued.click();
  await wait(() => queuedCards().length === 1, '取消的消息没有从队列消失');
  ok(queuedCards()[0].textContent.includes('另一条照常排队') && codex('[data-stop]').dataset.stop === stillRunning,
    '取消排队消息影响了另一条消息或正在运行的任务');
  await act('test_complete');
  await wait(() => $('progressCounts').textContent.includes('0 人工作中'), '剩下的排队消息照常完成');
  await act('test_offer_action_cards');
  const buildAction = () => $('progressWaiting').querySelector('[data-build="test-build-action"]');
  await wait(() => $('progressWaiting').textContent.includes('测试绘图处理卡') &&
    $('progressWaiting').querySelector('[data-switch]') && buildAction(), '实时收到绘图、项目切换和动手确认卡');
  await openLane('测试卡片重开'); await openLane('');
  const drawCard = () => [...$('progressWaiting').querySelectorAll('.skill-ask')].find(el => el.textContent.includes('测试绘图处理卡'));
  const switchCard = () => $('progressWaiting').querySelector('[data-switch]');
  ok(drawCard() && switchCard() && buildAction(), '尚未处理的绘图、项目切换或动手确认卡在切附栏后丢失');
  let releaseCards;
  const answeredCards = new Promise(resolve => { releaseCards = resolve; });
  const beforeCardAnswer = api;
  api = async (path, body) => {
    const result = await beforeCardAnswer(path, body);
    if (['/api/do/skill_answer', '/api/do/switch_answer', '/api/do/build_answer'].includes(path)) await answeredCards;
    return result;
  };
  drawCard().querySelector('[data-no]').click();
  switchCard().querySelector('[data-no]').click();
  buildAction().querySelector('[data-no]').click();
  try {
    await openLane('测试卡片重开');
    ok(drawCard() && switchCard(), '切附栏过程中没有重建尚未确认完成的绘图或项目切换卡');
  } finally { api = beforeCardAnswer; releaseCards(); }
  await wait(() => !drawCard() && !switchCard() && !buildAction(), '拒绝绘图、项目切换或动手后卡片没有收起');
  await openLane('测试卡片重开'); await openLane('');
  ok(!drawCard() && !switchCard() && !buildAction(), '已经处理的卡切回后重新弹出');
  await refresh(); await loadThread();
  ok(!drawCard() && !switchCard() && !buildAction(), '刷新后已处理的卡重新弹出');
  await act('test_fail'); await ProgressUI.fetchProgress();
  await wait(() => document.querySelector('.progress-failure'), '卡片失败原因');
  const failure = document.querySelector('.progress-failure');
  ok(failure && failure.textContent.includes('模拟服务断开 <连接>') && !failure.closest('details'), '失败原因没有直接显示或被当作 HTML');
  await refresh(); await loadThread();
  ok(document.querySelector('.progress-failure').textContent.includes('模拟服务断开 <连接>'), '刷新丢失失败原因');
  const failedId = failure.closest('.progress-task').querySelector('[data-resume]').dataset.resume;
  const retry = () => $('progressIssues').querySelector('[data-resume="' + failedId + '"]');
  ok(retry(), '刷新后原失败卡缺少接着做按钮');
  retry().click();
  const oldFailure = () => [...$('progressOldTasks').querySelectorAll('.progress-task')].find(el =>
    el.textContent.includes('模拟服务断开 <连接>') && el.textContent.includes('已经接着做了'));
  await wait(() => oldFailure(), '已经接着做的原失败卡没有移出等你处理');
  await wait(() => $('progressIssues').querySelector('[data-resume]'), '重试再次失败后没有新卡');
  const newFailure = $('progressIssues').querySelector('[data-resume]').dataset.resume;
  ok(!retry() && newFailure !== failedId, '新旧失败同时留在等你处理');
  await refresh(); await loadThread();
  ok(oldFailure() && !retry(), '刷新后旧失败卡重新弹出');
  otherButton.click();
  await wait(() => S.space.id === __OTHER__ && !oldFailure(), '切到另一个空间后仍有原空间失败卡');
  [...$('spaces').querySelectorAll('button')].find(b => b.title === __HOME_NAME__).click();
  await wait(() => S.space.id === __HOME__ && oldFailure(), '切回后已经处理的失败记录找不到了');
  ok(!retry() && $('progressIssues').querySelector('[data-resume="' + newFailure + '"]'), '切回后新旧失败卡状态搞反');
  $('progressIssues').querySelector('[data-dismiss="' + newFailure + '"]').click();
  await wait(() => !$('progressIssues').querySelector('.progress-task'), '点不用了之后失败卡没有消失');
  await act('test_safety_block'); await ProgressUI.fetchProgress();
  const blockedTask = [...$('progressIssues').querySelectorAll('.progress-task')].find(el => el.textContent.includes('测试确认拦截'));
  ok(blockedTask?.textContent.includes('软件不会重试') && blockedTask.querySelector('[data-dismiss]')
    && !blockedTask.querySelector('[data-resume]'), '安全拒绝后仍允许原轮接着做，或理由没有显示');
  const real = await act('progress'), sample = real.executions[0];
  const failedJob = {...sample, status: '失败', task_status: '已停止',
    metadata: {error: '', assignment_reason: '未合回 <冲突文件>'}};
  ProgressUI.setState({...S, progress: {...real, executions: [failedJob]}});
  const jobFailure = () => $('progressIssues').querySelector('.progress-failure')?.textContent;
  ok(jobFailure()?.includes('未合回 <冲突文件>') && !jobFailure().includes('未能回答'), '未显示分工失败的真实原因');
  failedJob.metadata.error = '模拟服务断开';
  ProgressUI.setState({...S, progress: {...real, executions: [failedJob]}});
  ok(jobFailure()?.includes('模拟服务断开'), '分工提示盖住了原始报错');
  // Only synchronous synthetic rendering uses this clock. Real HTTP, SSE and the five-second stop keep real time.
  // Today's fixtures stay in one calendar day; test the same assertions on both sides of the midnight boundary.
  const NativeDate = Date, fixtureDay = new NativeDate();
  for (const [hour, minute, second] of [[0, 0, 1], [0, 2, 0], [12, 0, 0], [23, 59, 59]]) {
    const clockAt = new NativeDate(fixtureDay).setHours(hour, minute, second, 0);
    Date = class extends NativeDate {
      constructor(...args) { super(...(args.length ? args : [clockAt])); }
      static now() { return clockAt; }
    };
    try {
      // The sidebar keeps names in place while the compact bar follows recent activity.
      const busy = (member, updated) => ({member, label: label(member), busy: true, next: [], waits: [], status: '进行中',
        execution: {...sample, id: 'sort-' + member, member, ended: null, started: updated, updated, title: member + ' 的任务'}});
      const cardOrder = () => [...$('progressMembers').querySelectorAll('[data-card]')].map(c => c.dataset.card).join();
      const team = [busy('codex', 100), busy('claude', 200)];
      ProgressUI.setState({...S, progress: {...real, members: team}});
      ok(cardOrder() === 'claude,codex', '同首字母的成员没有按后续字母排序');
      team.push({...busy('gpt', 300), label: 'GPT'}, {...busy('deepseek', 400), label: 'DeepSeek'});
      for (const [i, current] of team.entries()) {
        current.execution.updated = 500 + i;
        ProgressUI.setState({...S, progress: {...real, members: team}});
        ok(cardOrder() === 'claude,codex,deepseek,gpt', current.label + ' 有新动作时右栏换了位置：' + cardOrder());
        ok($('workingBar').firstElementChild.dataset.goto === current.member, '状态栏漏掉最近活动的成员');
      }
      ProgressUI.setState({...S, progress: {...real, members: [...team, {...busy('custom', 50), label: 'alpha'}]}});
      ok(cardOrder() === 'custom,claude,codex,deepseek,gpt', '没有按显示名忽略大小写排序');
      const first = busy('codex', 150), second = busy('codex', 250), third = busy('codex', 350);
      first.execution.metadata = {...first.execution.metadata, relay: ['alpha', 0]};
      second.execution = {...second.execution, id: 'another-codex-task', kind: 'review',
        metadata: {...second.execution.metadata, relay_review: ['beta', 0]}};
      third.execution = {...third.execution, id: 'third-codex-task'};
      first.lane = '甲'; second.lane = '乙'; third.lane = '丙';
      first.next = [{lane: '丁', task: '排队中的独占任务', user_id: 101, after: [], reason: '等这个成员的任务空出'},
        {task: '另一张接力单的派活', after: []}];
      const previousTitles = S.lane_titles;
      const previousLanes = S.lanes;
      S.lane_titles = {...previousTitles, '乙': '乙的新名字'};
      S.lanes = ['甲', '乙', '丙', '丁'];
      renderLanes();
      const relay = {runs: {
        alpha: {scoped_lane: '甲', steps: [{id: 'A', member: 'codex', status: '进行中', reviewer: 'claude', review: '待验收'},
          {id: 'A2', member: 'gpt', status: '等待', needs: ['A']}]},
        beta: {scoped_lane: '乙', steps: [{id: 'B', member: 'claude', status: '完成', reviewer: 'codex', review: '待验收'},
          {id: 'B2', member: 'deepseek', status: '等待', needs: ['B']},
          {id: 'B3', member: 'gpt', status: '等待', needs: ['B2']}]}
      }};
      ProgressUI.setState({...S, progress: {...real, members: [first], parallel: [second, third], relay}});
      ok($('progressRelay').querySelectorAll('.progress-chain').length === 2
        && $('progressRelay').textContent.includes('甲') && $('progressRelay').textContent.includes('乙的新名字'),
        '并行分工的接力顺序没分别标出附栏');
      const workers = name => document.querySelector(`#spaces .lane-workers[data-lane="${name}"]`)?.querySelectorAll('[data-av="codex"]').length;
      ok(workers('甲') === 1 && workers('乙') === 1 && workers('丙') === 1 && workers('丁') === 0 && workers('') === 0,
        '左栏没有按实际工作位置显示头像，或把排队算成正在做');
      renderLanes();
      ok(workers('甲') === 1 && workers('乙') === 1 && workers('丙') === 1, '附栏重画后工作头像消失了');
      S.lane_titles = previousTitles;
      const codexCards = [...$('progressMembers').querySelectorAll('[data-card="codex"]')];
      ok(codexCards.length === 3, '同一成员的三条任务没有分别显示');
      ok(codexCards.map(c => c.querySelector('.progress-lane').textContent).join() === '丙,乙的新名字,甲',
        '任务卡没标出各自的附栏或没用改过的名字');
      const nextLegs = card => [...card.querySelectorAll('small > span')].map(s => s.textContent).filter(t => t.startsWith('下一棒'));
      ok(!nextLegs(codexCards[0]).length
        && nextLegs(codexCards[1]).join() === `下一棒：${label('deepseek')} 接手`
        && nextLegs(codexCards[2]).join() === `下一棒：${label('claude')} 验收`,
        '下一棒串到了另一张任务卡，或显示了还没轮到的后续步骤');
      const queued = $('progressMembers').querySelector('[data-queued-lane="丁"]');
      ok(queued?.textContent.includes('排队中') && queued.textContent.includes('等这个成员的任务空出')
        && !queued.querySelector('[data-stop]'), '排队任务没有单独显示附栏和排队原因');
      ok(!$('progressTasks').textContent.includes('排队中的独占任务'), '排队任务被重复显示');
      ok(codexCards.map(c => c.querySelector('[data-stop]').dataset.stop).join() === 'third-codex-task,another-codex-task,sort-codex',
        '同一成员的停止按钮没有分别绑定执行编号');
      $('workingBar').querySelector('[data-jump-execution="sort-codex"]').click();
      ok(codexCards[2].classList.contains('flash') && codexCards.slice(0, 2).every(c => !c.classList.contains('flash')),
        '状态栏跳到了同一个成员的另一条任务');
      first.execution.updated = 600;
      ProgressUI.setState({...S, progress: {...real, members: [first], parallel: [second, third], relay}});
      ok([...$('progressMembers').querySelectorAll('[data-card]')].map(c => c.dataset.execution).join()
        === 'third-codex-task,another-codex-task,sort-codex', '同一成员的并行任务随新动作换了位置');
      // Thinking shows only that she is thinking; her last line said while working; a second round keeps the first visible.
      const thinker = busy('claude', 300);
      thinker.execution = {...thinker.execution, kind: 'build', pulse: {kind: 'think', seconds: 12}, said: '我先看看 app.js', round: 2,
        segments: sample.segments.map((s, i) => ({...s, state: i === 0 ? '进行中' : i < 3 ? '上一轮' : '未发生'}))};
      ProgressUI.setState({...S, progress: {...real, members: [thinker]}});
      ok(workers('甲') === 0 && workers('乙') === 0 && workers('丙') === 0, '任务完成后左栏的头像没消失');
      S.lanes = previousLanes;
      renderLanes();
      const thinking = $('progressMembers').querySelector('[data-card="claude"]');
      ok(thinking.textContent.includes('正在思考') && !thinking.textContent.includes('没有新活动'), '思考时状态不对：' + thinking.textContent);
      ok(thinking.querySelector('.progress-said').textContent === '她说：我先看看 app.js', '她说没有显示');
      ok(thinking.textContent.includes('第 2 轮') && thinking.querySelectorAll('.progress-segments .earlier').length === 2, '上一轮没有显示');
      ok($('workingBar').textContent.includes('思考'), '状态栏没有显示思考');
      const tool_wait = {kind: '后台任务', label: '村庄生成探针', seconds: 75};
      const tool_error = {label: '第一次探针', detail: '字典没有 type 字段', seconds: 10};
      const workState = {...thinker, execution: {...thinker.execution, tool_wait, tool_error}};
      const inbox = [
        {id: 'pending', member: 'claude', status: '排队中', tool_wait, text: '先汇报'},
        {id: 'offered', member: 'claude', status: '排队中', offered: true, text: '再说一声'},
        {id: 'stopped', member: 'claude', status: '待确认', execution_status: '已停止', text: '之前的插话'}
      ];
      ProgressUI.setState({...S, progress: {...real, members: [workState], inbox}});
      const background = $('progressMembers').querySelector('.progress-doing');
      ok(background.textContent.includes('村庄生成探针') && background.querySelector('[data-seconds="75"]')
        && $('workingBar').textContent.includes('等后台'), '后台任务未显示正在等什么及等了多久');
      ok($('progressMembers').textContent.includes('字典没有 type 字段')
        && !$('progressMembers').textContent.includes('正在思考'), '工具错误或等待被思考覆盖');
      ok($('progressInbox').textContent.includes('尚未送达') && $('progressInbox').textContent.includes('尚未确认接收')
        && $('progressInbox').textContent.includes('已停止'), '插话状态声称已送达或缺少停止原因');
      const background_tasks = [tool_wait, {label: '下载 <文件>', seconds: 36}];
      const mixed = {...workState.execution, background_tasks, tool_wait: {kind: '工具', label: '核对文件', seconds: 4}};
      ProgressUI.setState({...S, progress: {...real, members: [{...workState, execution: mixed}]}});
      const current = $('progressMembers').querySelector('.progress-current');
      ok(current.textContent.includes('核对文件') && current.textContent.includes('下载 <文件>') &&
        current.textContent.includes('村庄生成探针') && current.querySelector('[data-seconds="36"]') &&
        current.querySelector('[data-seconds="75"]'), '前台工作遮住并行后台任务或时钟');
      ProgressUI.setState({...S, progress: {...real, members: [{...workState, execution: {...mixed, tool_wait}}]}});
      const jobs = $('progressMembers').querySelector('.progress-current');
      ok(jobs.querySelectorAll('[data-seconds="75"]').length === 1 && jobs.querySelector('[data-seconds="36"]'),
        '前台返回后后台任务消失或重复');
      ok([...jobs.querySelectorAll('.progress-background')].every(row => row.scrollWidth <= row.clientWidth + 1),
        '后台任务名称挤掉时钟');
      ProgressUI.setState({...S, progress: {...real, members: [{...workState, execution: {...workState.execution, tool_wait: null}}]}});
      ok($('workingBar').textContent.includes('工具报错') && $('progressMembers').textContent.includes('字典没有 type 字段'),
        '后台结束后未显示失败原因');
      // Waiting in the file queue is not thinking; ten minutes with no next step also shows as quiet.
      ProgressUI.setState({...S, progress: {...real, members: [{...thinker, waits: [{holder: 'codex', files: ['app.js']}], execution: {...thinker.execution, pulse: {kind: 'model', seconds: 30}}}]}});
      const waiting = $('progressMembers').querySelector('[data-card="claude"]');
      ok(!waiting.textContent.includes('正在思考') && waiting.textContent.includes('排队中：等 Codex 改完 app.js') && $('workingBar').textContent.includes('排队'), '排队时显示成了思考');
      ProgressUI.setState({...S, progress: {...real, members: [{...thinker, execution: {...thinker.execution, pulse: {kind: 'model', seconds: 700}, inactive_seconds: 700}}]}});
      const stuck = $('progressMembers').querySelector('[data-card="claude"]');
      ok(stuck.textContent.includes('正在思考') && stuck.textContent.includes('没有新活动'), '十分钟没有新动作却看不出来');
      // Plain replies and read-only work both keep four stages, filled only from recorded state.
      const chatter = busy('claude', 400);
      chatter.execution = {...chatter.execution, kind: 'chat', activities: [], pulse: null, segments: sample.segments.map((s, i) => ({...s, state: i === 0 ? '进行中' : '未发生'}))};
      ProgressUI.setState({...S, progress: {...real, members: [chatter]}});
      const chatStages = $('progressMembers').querySelector('[data-card="claude"] .progress-segments');
      ok(chatStages?.children.length === 4 && chatStages.querySelectorAll('.active').length === 1
        && chatStages.querySelector('.active small').textContent === '分析', '普通聊天没有按实际阶段显示四格');
      chatter.execution = {...chatter.execution, activities: [{phase: '了解情况', activity: '正在读：a.py', at: 1}]};
      ProgressUI.setState({...S, progress: {...real, members: [chatter]}});
      ok($('progressMembers').querySelector('[data-card="claude"] .progress-segments'), '只读文件的审核没有段条');
      // 做完了 shows the latest five; the rest wait in 历史. A task set aside with 不用了 is in 历史, not 已停止.
      const nowAt = new Date().setHours(12, 0, 0, 0) / 1000;
      const doneRow = i => ({...sample, id: 'done-' + i, title: '做完的任务 ' + i, task_status: '做完了', status: '完成',
        started: nowAt - 100 + i, ended: nowAt - 50 + i, metadata: {...sample.metadata, reply: '**最终交付正文**'}});
      const aside = {...sample, id: 'aside', title: '不用了的任务', task_status: '已停止', status: '已停止', started: nowAt - 10,
        ended: nowAt - 5, metadata: {...sample.metadata, dismissed: true}};
      aside.tests = ['completed', 'failed', 'stopped'].map(background_state =>
        ({command: 'python -m unittest', done: true, background_state}));
      ProgressUI.setState({...S, progress: {...real, members: [], executions: [aside, ...[6, 5, 4, 3, 2, 1, 0].map(doneRow)]}});
      ok(['后台任务已完成', '后台任务失败', '后台任务已停止'].every(s => $('progressOldTasks').textContent.includes(s)),
        '重开记录未区分后台结束、失败和停止');
      ok($('progressTasks').querySelectorAll('.progress-task').length === 5 && $('progressTasks').textContent.includes('还有 2 条 · 在历史里'), '做完了没有只留最近 5 条');
      ok($('progressOldTasks').textContent.includes('做完的任务 0') && $('progressOldTasks').textContent.includes('不用了的任务')
        && !$('progressTasks').textContent.includes('不用了的任务'), '多出的和不用了的任务没有收进历史');
      const report = () => $('progressOldTasks').querySelector('details[data-detail="result-done-0"]');
      ok(report() && !report().querySelector('.md'), '折叠的历史正文提前排版了');
      report().open = true; report().dispatchEvent(new Event('toggle'));
      ok(report().querySelector('strong')?.textContent === '最终交付正文', '点开历史回复后没显示排版正文');
      ProgressUI.setState({...S, progress: {...real, members: [], executions: [aside, ...[6, 5, 4, 3, 2, 1, 0].map(doneRow)]}});
      ok(report().open && report().querySelector('strong')?.textContent === '最终交付正文', '刷新把已展开的历史回复弄丢了');
      // A handover chain still running stays shown over a newer one that already ended.
      const at = nowAt;
      const step = (id, member, started, ended, parent, by) => ({...sample, id, member, started, ended, parent,
        status: ended ? '完成' : '进行中', metadata: {...sample.metadata, called_by: by}});
      ProgressUI.setState({...S, progress: {...real, members: [], relay: {runs: {}}, executions: [
        step('c1', 'claude', at - 300, null, 'r1', 'codex'), step('r1', 'codex', at - 400, at - 310, null, null),
        step('c2', 'codex', at - 100, at - 50, 'r2', 'claude'), step('r2', 'claude', at - 200, at - 110, null, null)]}});
      ok(/Codex\s*→\s*Claude/.test($('progressRelay').textContent) && $('progressRelay').textContent.includes('Claude 在做'),
        '进行中的接力链被较新的已结束链遮住：' + $('progressRelay').textContent);
      // Once a chain has ended it leaves the panel for 历史 (user 2026-11-12).
      ProgressUI.setState({...S, progress: {...real, members: [], relay: {runs: {}}, executions: [
        step('c3', 'claude', at - 300, at - 200, 'r3', 'codex'), step('r3', 'codex', at - 400, at - 310, null, null)]}});
      ok($('progressRelay').textContent === '现在没有接力' && /Codex\s*→\s*Claude/.test($('progressRelayDone').textContent), '结束的接力链没有收进历史：' + $('progressRelay').textContent);
    } finally { Date = NativeDate; }
  }
  // Queued for a quiet source there is no bar and no live button yet; the card still shows, saying why it waits
  // (user 2026-11-17: after 发布新版 it vanished for a minute).
  const kept = upgrade;
  upgrade = {version: '测试版本', unreleased: 1, queued: true}; renderUpgrade();
  ok(!$('progressRelease').hidden && $('progressRelease').textContent.includes('一分半钟'), '排队时发布卡片不见了：' + $('progressRelease').textContent);
  upgrade = {version: '测试版本', unreleased: 0}; renderUpgrade();
  ok($('progressRelease').hidden, '已是最新时发布卡片还在');
  upgrade = kept; if (upgrade) renderUpgrade();
  await ProgressUI.fetchProgress();
  settingsTab = 'addons';
  addonsTab = 'plugins';
  await openSettings();
  await wait(() => $('openWorkChatImport'), '内置导入插件入口');
  $('openWorkChatImport').click();
  await wait(() => $('workImportFiles'), '可选择导出文件');
  const imports = [['codex.json', 'codex', '旧任务', '机关原话'], ['qq.json', 'qq', '旧群聊', '青鸟原话']];
  await act('test_file_selection', {files: imports.map(([name, source, title, text]) => ({
    name, text: JSON.stringify({source, title, messages:[{speaker:'甲', text}]})
  }))});
  $('workImportFiles').click();
  await wait(() => $('workImportCommit'), '工作聊天确认按钮');
  const importPanel = $('workImportPanel');
  ok(importPanel.querySelectorAll('[data-work-import-row]').length === 2, '工作聊天没有批量预览');
  ok(importPanel.querySelectorAll('[data-work-import-owner]').length === 1 && importPanel.textContent.includes('Codex'),
     '同名归属与人工选择没有分开');
  $('workImportCommit').click();
  ok(!importPanel.textContent.includes('已导入 2 段'), '未选归属便保存了工作聊天');
  importPanel.querySelector('[data-work-import-owner]').value = 'claude';
  $('workImportCommit').click();
  await wait(() => $('workImportPanel')?.textContent.includes('已导入 2 段'), '确认后批量导入工作聊天');
  $('workImportPanel').querySelector('[data-close]').click();
  await openSettings();
  await wait(() => $('openImportAssistant'), '导入帮手入口');
  $('openImportAssistant').click();
  await wait(() => $('importFiles'), '导入帮手选文件入口');
  await act('test_file_selection', {files: [{name: 'claude.json', text: JSON.stringify({source:'claude', title:'选中的旧记录', messages:[
    {speaker:'用户', role:'user', text:'蓝桥原话', timestamp:'2026-11-25T11:25:00Z'}
  ]})}]});
  $('importFiles').click();
  await wait(() => $('importCommit'), '选文件后可确认');
  ok($('importAssistant').textContent.includes('蓝桥原话') && $('importAssistant').textContent.includes('Claude'),
     '导入帮手没有展示原话和归属');
  ok(!$('importNext'), '还没有导入便可以进下一步');
  $('importCommit').click();
  await wait(() => $('importNext') && $('importHeading').textContent === '导入完成', '确认完成后可进下一步');
  ok($('importAssistant').textContent.includes('已导入 1 段'), '完成页应显示已导入选中的聊天');
  $('importNext').click();
  await wait(() => !$('importAssistant'), '导入完成关闭对话框');
  await act('test_offer_chat_import');
  await refresh();
  ok(!document.querySelector('[data-chat-import-card]'), '其他附栏的导入卡串进主栏');
  await openLane('导入演练');
  await wait(() => document.querySelector('[data-chat-import-card]'), '附栏显示聊天导入卡');
  const chatImport = document.querySelector('[data-chat-import-card]');
  const picks = [...chatImport.querySelectorAll('[data-import-pick]')];
  ok(picks.length === 2 && chatImport.textContent.includes('Codex'), '没有两段可选会话或同名归属');
  const importSample = chatImport.querySelector('[data-import-sample]');
  importSample.open = true;
  await wait(() => importSample.textContent.includes('本地样本：旧记录甲'), '展开原话样本');
  picks[1].click();
  chatImport.querySelector('[data-import-confirm]').click();
  await wait(() => chatImport.textContent.includes('已导入 1 段'), '只导入勾选的一段');
  ok(!errors.length, errors.join(';'));
  await report('PROGRESS_WINDOW_OK');
})().catch(e => report('PROGRESS_WINDOW_FAILED: ' + e.stack));
'''

LIFE_CHECK = r'''
(async () => {
  const wait = async (check, reason = '生活区页面未加载') => {
    for (let i = 0; i < 250; i++) { if (check()) return; await new Promise(r => setTimeout(r, 40)); }
    throw Error(reason);
  };
  await wait(() => S && S.life && $('thread').textContent.includes('生活区历史回复'));
  if (document.querySelector('.reply-time,.reply-timing') || $('thread').textContent.includes('用时：未记录')) throw Error('生活区历史显示了用时');
  const history = document.querySelectorAll('.prompt-details');
  if ([...history].some(el => el.checkVisibility()) || $('thread').innerText.includes('可以查看'))
    throw Error('普通单聊显示了字数明细或每月提醒');
  await act('dev', {on:true});
  await refresh();
  if (!history[0]?.checkVisibility()) throw Error('打开开发者模式后没有显示字数明细');
  if (history.length !== 1 || history[0].open || !history[0].querySelector('summary').textContent.includes('722')) throw Error('历史字数入口不正确');
  history[0].querySelector('summary').click();
  if (!history[0].open || !history[0].innerText.includes('跨聊记忆') || !history[0].innerText.includes('单次最高')
      || !history[0].innerText.includes((1122).toLocaleString())) throw Error('点字数未显示明细或多次请求合计');
  if (!$('workingBar').hidden) throw Error('生活区显示了干活状态栏');
  onEvent('thinking', {member:'dafeiyu'});
  if (!$('working').textContent.includes('正在打字') || $('working').textContent.includes('正在回答'))
    throw Error('陪伴聊天没有显示正在打字');
  const beforeBusyNotice = $('thread').textContent;
  for (const queued of [[], ['dafeiyu']]) onEvent('busy', {members:['dafeiyu'], tasks:{dafeiyu:'就是就是'}, queued});
  if ($('thread').textContent !== beforeBusyNotice) throw Error('陪伴私聊还在显示忙碌分派提示');
  if (!$('working').textContent.includes('正在打字')) throw Error('排队时清掉了正在打字');
  const privateState = S;
  S = {...S, life:false, space:{...S.space, life:''}};
  onEvent('busy', {members:['dafeiyu'], tasks:{dafeiyu:'工作任务保留提示'}, queued:['dafeiyu']});
  if (!document.body.textContent.includes('工作任务保留提示') || !document.body.textContent.includes('这条先排着'))
    throw Error('工作空间的排队提示被一起去掉了');
  S = privateState;
  setTyping('dafeiyu', null);
  const liveMember = S.members.find(m => m.id === 'dafeiyu');
  const priorBusy = liveMember.busy;
  liveMember.busy = true;
  await loadThread();
  if (!$('working').textContent.includes('正在打字') || $('working').textContent.includes('正在忙'))
    throw Error('重载陪伴聊天后变回了工作状态文案');
  liveMember.busy = priorBusy;
  setTyping('dafeiyu', null);
  onEvent('reply', {member:'dafeiyu', text:'生活区即时回复', id:999,
    prompt_details:{requests:1, total:37, basis:'assembled', budget:22000, parts:{role:17, recent:20}}});
  const live = document.querySelector('[data-message-id="999"] .prompt-details');
  if (!live || live.open || !live.querySelector('summary').textContent.includes('37')) throw Error('即时回复字数入口不正确');
  live.querySelector('summary').click();
  if (!live.open || !live.innerText.includes('近期对话') || !live.innerText.includes((22000).toLocaleString())) throw Error('即时回复字数或预算未展开');
  if (document.querySelector('.reply-time,.reply-timing')) throw Error('生活区即时回复显示了用时');
  onEvent('reply', {member:'dafeiyu', text:'第一条', id:998, bubbles:['第一条']});
  onEvent('life_delivery_status', {member:'dafeiyu', text:'正在输入…'});
  if ($('lifeDeliveryStatus').hidden || !$('lifeDeliveryStatus').textContent.includes('正在输入')) throw Error('没有显示气泡间状态');
  onEvent('reply', {member:'dafeiyu', text:'第一条\n第二条', id:998, bubbles:['第一条','第二条']});
  onEvent('life_delivery_status', {});
  if (document.querySelectorAll('[data-message-id="998"]').length !== 1 ||
      document.querySelectorAll('[data-message-id="998"] .life-part').length !== 2 ||
      !$('lifeDeliveryStatus').hidden) throw Error('分条重复、漏发或状态未清除');
  await act('dev', {on:false});
  await refresh();
  if (!sessionStorage.getItem('life-refreshed')) { sessionStorage.setItem('life-refreshed', '1'); location.reload(); return; }
  if ($('companionActions').hidden || $('newGroup').checkVisibility() || document.querySelectorAll('.life-head').length !== 1)
    throw Error('群聊入口或生活标题不正确');
  $('companionActions').querySelector('summary').click();
  if (!$('newGroup').checkVisibility() || !$('monthlyReviewMenu').checkVisibility()) throw Error('陪伴区操作未展开入口');
  $('monthlyReviewMenu').click();
  await wait(() => $('monthlyDate')?.value === '2024-11');
  const past = $('monthlyReview');
  if (!past.textContent.includes('整页历史（只读）') || !past.textContent.includes('再确认出门')
      || past.querySelectorAll('[data-growth-revoke]').length !== 1) throw Error('历史或变化依据显示不对');
  const revoke = past.querySelector('[data-growth-revoke]');
  revoke.closest('details').open = true;
  revoke.click();
  await wait(() => past.textContent.includes('已撤回') && !past.querySelector('[data-growth-revoke]'));
  $('monthlyOther').value = 'nuomi';
  $('monthlyOther').dispatchEvent(new Event('change'));
  await wait(() => $('monthlyComparison')?.querySelector('table'));
  $('dialog').querySelector('[data-close]').click();
  if ($('thread').innerText.includes('每月变化')) throw Error('查看回顾后聊天出现了每月变化');

  await act('test_offer_chat_import');
  await refresh();
  await loadThread();
  if ($('thread').querySelector('[data-chat-import-card]')) throw Error('单聊显示了导入确认卡');
  await openSettings();
  document.querySelector('[data-set-nav="addons"]').click();
  document.querySelector('[data-addon-nav="plugins"]').click();
  const pendingImport = () => $('lifeImportCards').querySelector('[data-chat-import-card]:not([data-import-finished])');
  if (!pendingImport()?.checkVisibility()) throw Error('设置没有显示等待确认的单聊导入卡');
  pendingImport().querySelector('[data-import-cancel]').click();
  await wait(() => $('lifeImportCards').textContent.includes('已取消导入'));
  await act('test_offer_chat_import');
  await wait(() => pendingImport()?.checkVisibility());
  if ($('thread').querySelector('[data-chat-import-card]')) throw Error('实时收到的导入确认卡进入单聊');
  pendingImport().querySelector('[data-import-cancel]').click();
  await wait(() => !pendingImport());
  $('dialog').querySelector('[data-close]').click();
  await wait(() => $('modal').hidden);
  $('companionActions').querySelector('summary').click();
  $('newGroup').click();
  await wait(() => $('groupName'));
  $('groupName').value = '浏览器群聊';
  document.querySelectorAll('[data-group-member]').forEach(el => el.checked = true);
  $('createGroup').click();
  await wait(() => S.space.name === '浏览器群聊' && !spacePending && spaceSynced === spaceTurn);
  if (S.members.length !== 2 || S.space.life !== 'group') throw Error('群聊成员不正确');
  const group = S.space.id;
  const single = S.spaces.find(s => s.name === '糯米'), other = S.spaces.find(s => s.name === '大肥鱼');
  lifeBubble({member:'nuomi', label:'糯米', text:'未读测试', life:single.id, unread:1, unread_all:1});
  if (!document.querySelector('.space[title="糯米"] .dot') || document.querySelector('.space[title="大肥鱼"] .dot')
      || other.unread !== 0 || S.life_unread !== 1) throw Error('单聊未读没有隔离');
  await openSettings();
  document.querySelector('[data-set-nav="addons"]').click();
  document.querySelector('[data-addon-nav="plugins"]').click();
  const feature = name => document.querySelector(`[data-companion-feature="${name}"]`);
  const advanced = () => $('companionAdvanced');
  const controlsVisible = () => feature('instant_reply').checkVisibility() && $('companionSearchEndpoint').checkVisibility()
    && document.querySelector('[data-companion-sticker-tags]').checkVisibility();
  if (advanced().open || feature('instant_reply').checkVisibility() || $('companionSearchEndpoint').checkVisibility()
      || document.querySelector('[data-companion-sticker-tags]').checkVisibility()
      || !feature('proactive').checkVisibility() || !$('companionQuiet').checkVisibility())
    throw Error('常用和更多陪伴设置的初始展开状态不正确');
  advanced().querySelector('summary').click();
  if (!advanced().open || !controlsVisible() || !feature('instant_reply').closest('label').textContent.includes('单聊回复一次发完'))
    throw Error('展开后看不到回复节奏、联网设置或表情标签');
  if (!feature('enabled').checked || !feature('stickers').checked || feature('topics').disabled
      || !feature('topics').checked || feature('diary').disabled || !feature('diary').checked || feature('self_life').disabled
      || !feature('self_life').checked || feature('new_friends')
      || feature('typing_typos').checked || feature('instant_reply').checked || feature('online_material').checked
      || document.body.innerText.includes('待接入'))
    throw Error('陪伴开关初始值不正确');
  feature('instant_reply').click();
  await wait(() => feature('instant_reply').checked && !feature('instant_reply').disabled && advanced().open && controlsVisible());
  feature('instant_reply').click();
  await wait(() => !feature('instant_reply').checked && !feature('instant_reply').disabled && advanced().open);
  feature('self_life').click();
  await wait(() => !feature('self_life').checked && !feature('self_life').disabled && feature('diary').checked);
  feature('self_life').click();
  await wait(() => feature('self_life').checked && !feature('self_life').disabled && feature('diary').checked);
  feature('self_life').click();
  await wait(() => !feature('self_life').checked && !feature('self_life').disabled);
  if ($('companionQuiet').checked || $('companionQuiet').disabled) throw Error('安静时段默认值不正确');
  feature('stickers').click();
  await wait(() => !feature('stickers').disabled && !feature('stickers').checked);
  feature('enabled').click();
  await wait(() => !feature('enabled').disabled && !feature('enabled').checked && feature('proactive').disabled);
  feature('enabled').click();
  await wait(() => feature('enabled').checked && !feature('proactive').disabled && !feature('stickers').checked);
  feature('topics').click();
  await wait(() => !feature('topics').checked && !feature('topics').disabled);
  feature('topics').click();
  await wait(() => feature('topics').checked && !feature('topics').disabled);
  $('companionFrequency').value = 'less';
  $('companionFrequency').dispatchEvent(new Event('change'));
  await wait(() => $('companionFrequency').value === 'less' && !$('companionFrequency').disabled && !$('companionQuiet').checked);
  $('companionQuiet').click();
  await wait(() => $('companionQuiet').checked && !$('companionQuiet').disabled);
  const relation = () => document.querySelector('[data-companion-relation="dafeiyu"]');
  relation().value = '家人';
  relation().dispatchEvent(new Event('change'));
  await wait(() => relation().value === '家人' && !relation().disabled);
  document.querySelector('[data-companion-diary="dafeiyu"]').click();
  await wait(() => $('diaryBack'));
  const entry = [...$('dialog').querySelectorAll('details')].find(item => item.textContent.includes('今天看到一颗流星。'));
  if (!entry) throw Error('没有找到测试日记');
  entry.querySelector('summary').click();
  if (!entry.open || !entry.innerText.includes('今天看到一颗流星。')) throw Error('日记正文没显示');
  $('diaryBack').click();
  await wait(() => relation()?.value === '家人');
  $('dialog').querySelector('[data-close]').click();
  await switchSpace(other.id);
  await openSettings();
  document.querySelector('[data-set-nav="addons"]').click();
  document.querySelector('[data-addon-nav="plugins"]').click();
  document.querySelector('[data-companion-import="dafeiyu"]').click();
  await wait(() => $('chatImportFile'));
  const lines = JSON.stringify({role:'user', content:'叫我阿宁。'}) + '\n'
    + JSON.stringify({role:'assistant', content:'旧聊天里约好看流星。', timestamp:new Date(2026, 1, 2, 12).toISOString()}) + '\n'
    + JSON.stringify({role:'assistant', content:'我们成了朋友，第一次看日出。', timestamp:new Date(2026, 1, 3, 12).toISOString()});
  await act('test_file_selection', {files: [
    {name:'模拟旧聊天.jsonl', text:lines},
    {name:'另一个旧聊天.jsonl', text:lines.replace('旧聊天里约好看流星。', '另一段聊天的独立原话。')},
  ]});
  $('chatImportFile').click();
  await wait(() => $('chatImportSpeaker')?.value === '助手');
  if ($('chatImportChoice').options.length !== 2) throw Error('没有同时预览两份陪伴聊天');
  if (!$('chatImportPanel').textContent.includes('日期时间不全')) throw Error('缺日期的聊天没有提示按长度整理');
  if ($('chatImportStart')) throw Error('未估算已显示整理按钮');
  if ((await act('test_import_calls')).calls) throw Error('未估算已调用导入模型');
  $('chatImportEstimate').click();
  await wait(() => $('chatImportPlan')?.textContent.includes('预计 1 次请求'));
  if ((await act('test_import_calls')).calls) throw Error('估算阶段调用了模型');
  $('chatImportStart').click();
  await wait(() => $('chatImportHistory')?.textContent.includes('整理完成'));
  if ((await act('test_import_calls')).calls !== 1) throw Error('确认后模型调用次数不对');
  if ($('thread').textContent.includes('旧聊天里约好看流星')) throw Error('导入的原话出现在正在聊天的窗口');
  $('chatImportHistory').querySelector('[data-import-originals]').click();
  await wait(() => $('importReturn'));
  const originals = $('dialog').querySelectorAll('details');
  originals[1].querySelector('summary').click();
  if (!originals[1].innerText.includes('旧聊天里约好看流星。')) throw Error('看不到已导入的原话');
  const day = $('importOriginalDay');
  day.value = '2026-02-02';
  day.dispatchEvent(new Event('change'));
  await wait(() => $('importOriginalDay') && $('importOriginalDay') !== day);
  const matching = $('dialog').querySelectorAll('details');
  if (matching.length !== 1 || !matching[0].textContent.includes('旧聊天里约好看流星。')) throw Error('按日期找原话的结果不正确');
  $('importReturn').click();
  await wait(() => $('chatImportPanel'));
  if ($('recallDebug')) throw Error('普通模式显示了记忆调试');
  await act('test_mark_import_wrong');
  $('chatImportHistory').querySelector('[data-import-profile]').click();
  await wait(() => $('profileMemories'));
  if (!$('profileEvents').textContent.includes('第一次看日出') || !$('profileEvents').textContent.includes('不确定')
    || !$('profileTimeline').textContent.includes('现在') || $('profileEvents').textContent.includes('私密档案测试')
    || $('profileTimeline').textContent.includes('私密关系测试')
    || document.querySelector('#profileEvents [data-profile-line="2"], #profileTimeline [data-profile-line="2"]'))
    throw Error('大事、关系阶段或私密过滤不正确');
  $('profileTimeline').querySelector('summary').click();
  $('profileTimeline').querySelector('textarea').value = '老朋友';
  $('profileTimeline').querySelector('[data-history-edit]:not([data-history-delete])').click();
  await wait(() => $('profileTimeline')?.textContent.includes('老朋友') && $('profileTimeline').textContent.includes('已锁定'));
  const resume = $('profileResume'), resumeFields = {from: '刚确定恋爱关系那会儿', history: '一起看过流星', setting: '以后周日见'};
  for (const [key, value] of Object.entries(resumeFields)) resume.querySelector(`[data-resume-field="${key}"]`).value = value;
  $('saveProfileResume').click();
  await wait(() => $('profileResume') && $('profileResume') !== resume);
  for (const [key, value] of Object.entries(resumeFields)) {
    if ($('profileResume').querySelector(`[data-resume-field="${key}"]`).value !== value) throw Error('档案没有回显保存后的续聊设定');
  }
  $('profileEvents').querySelector('summary').click();
  $('profileEvents').querySelector('textarea').value = '第一次一起看日出';
  $('profileEvents').querySelector('[data-history-edit]:not([data-history-delete])').click();
  await wait(() => $('profileEvents')?.textContent.includes('第一次一起看日出') && $('profileEvents').textContent.includes('已锁定'));
  $('profileEvents').querySelector('summary').click();
  const oldConfirm = window.confirm;
  window.confirm = () => true;
  $('profileEvents').querySelector('[data-history-delete]').click();
  window.confirm = oldConfirm;
  await wait(() => $('profileEvents') && !$('profileEvents').querySelector('[data-history-item]'));
  const userField = key => $('companionUserProfile').querySelector(`[data-user-profile-save="${key}"]`).closest('[data-user-profile]');
  $('companionUserProfile').querySelector('summary').click();
  if (!$('companionUserProfile').open || $('companionUserProfile').querySelectorAll('input').length !== 8 || userField('call').querySelector('input').value !== '阿宁')
    throw Error('没显示从聊天整理出的八栏用户资料');
  userField('call').querySelector('input').value = '小宁';
  userField('call').querySelector('button').click();
  await wait(() => userField('call').textContent.includes('已锁定'));
  if (!$('companionUserProfile').open || userField('call').querySelector('input').value !== '小宁' || userField('city').textContent.includes('已锁定'))
    throw Error('保存称呼后没有只锁定称呼栏');
  $('profileMemories').querySelector('summary').click();
  await wait(() => $('profileMemoryRows').textContent.includes('旧流星约定'));
  if (!$('profileMemoryRows').textContent.includes('未评')) throw Error('原主档案未显示未评级的导入记忆');
  if (!$('profileMemoryRows').textContent.includes('私密') || !$('profileMemoryRows').textContent.includes('曾聊过看流星的约定。'))
    throw Error('原主档案未显示私密标记或小结');
  const memory = $('profileMemoryRows');
  if (!memory.textContent.includes('记错') || !memory.textContent.includes('测试核对说明')) throw Error('导入记忆缺少状态或说明');
  memory.querySelector('[data-memory-action="restore"]').click();
  await wait(() => memory.querySelector('[data-memory-action="unpin"]'));
  if (!memory.textContent.includes('已固定') || memory.textContent.includes('测试核对说明')) throw Error('恢复后的状态不正确');
  memory.querySelector('[data-memory-action="unpin"]').click();
  await wait(() => memory.querySelector('[data-memory-action="pin"]'));
  $('profileBack').click();
  await wait(() => $('chatImportPanel'));
  $('chatImportPanel').querySelector('[data-close]').click();
  await act('dev', {on:true});
  await refresh();
  const recallStars = async () => {
    $('openSettings').click();
    await wait(() => document.querySelector('[data-companion-import="dafeiyu"]'));
    document.querySelector('[data-companion-import="dafeiyu"]').click();
    await wait(() => $('recallDebug'));
    const debug = $('recallDebug');
    debug.closest('details').querySelector('summary').click();
    debug.elements.query.value = '流星';
    debug.elements.halfLife.value = '90';
    debug.requestSubmit();
    await wait(() => $('recallDebugResult').textContent.includes('半衰期 90 天'), '记忆调试未显示召回结果');
    return $('recallDebugResult').textContent;
  };
  const privateRecall = await recallStars();
  if (!privateRecall.includes('已召回') || !privateRecall.includes('旧流星约定')) throw Error('单聊调试未召回本处导入的私密记忆');
  if (!$('recallDebugResult').textContent.includes('半衰期 90 天') || (await act('test_import_calls')).calls !== 1)
    throw Error('记忆调试未使用指定参数，或额外用了模型');
  $('chatImportPanel').querySelector('[data-close]').click();
  await switchSpace(group);
  await act('dev', {on:true});
  await refresh();
  const groupRecall = await recallStars();
  if (!groupRecall.includes('没有可列出的候选') || groupRecall.includes('旧流星约定'))
    throw Error('群聊调试没有正确显示空结果，或带出了单聊导入的记忆');
  $('chatImportPanel').querySelector('[data-close]').click();
  await act('dev', {on:false});
  await refresh();
  await act('test_offer_chat_import');
  await wait(() => document.querySelector('[data-chat-import-card]'));
  const chatImport = document.querySelector('[data-chat-import-card]');
  const organize = chatImport.querySelector('[data-import-organize]');
  if (!organize.hidden) throw Error('未估算便显示整理按钮');
  chatImport.querySelector('[data-import-member]').value = 'dafeiyu';
  chatImport.querySelector('[data-import-calculate]').click();
  try { await wait(() => !organize.hidden && chatImport.textContent.includes('预计 2 次请求')); }
  catch (e) { throw Error('确认卡未显示预计用量：' + $('toast').textContent); }
  if ((await act('test_import_calls')).calls !== 1) throw Error('确认卡在估算时调用了模型');
  const pick = chatImport.querySelector('[data-import-pick]');
  pick.click();
  if (!organize.hidden) throw Error('调整勾选后仍可用旧估算整理');
  chatImport.querySelector('[data-import-calculate]').click();
  await wait(() => !organize.hidden && chatImport.textContent.includes('预计 1 次请求'));
  organize.click();
  await wait(() => chatImport.textContent.includes('已导入 1 段'));
  await switchSpace(single.id);
  if (S.space.id !== single.id || $('thread').innerText.includes('已切换到空间')) throw Error('切入陪伴单聊时显示了系统提示');
  await act('test_result', {result:'PROGRESS_WINDOW_OK'});
})().catch(e => act('test_result', {result:'LIFE_WINDOW_FAILED: ' + e.stack}));
'''


if __name__ == '__main__':
    unittest.main()
