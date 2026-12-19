"""Delivery transport tests use synthetic documents and isolated system-temp spaces only."""
import base64
import io
import json
import os
import pathlib
import tempfile
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

from memorynet import chapters, deliveries, layers, memory_tools, notes, web_files
from memorynet.groupchat import GroupChat
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember


class DeliveryFiles(unittest.TestCase):
    def test_utf8_binary_and_cleanup(self):
        stats = {}
        with deliveries.round_delivery(stats) as delivery:
            folder = delivery.folder
            delivery.write('说明.md', '# 中文交付')
            raw = b'%PDF-1.7\nsynthetic delivery\n%%EOF'
            delivery.write('报告.pdf', base64.b64encode(raw).decode(), 'base64')
            self.assertNotIn(str(pathlib.Path(__file__).resolve().parents[1]), str(folder))
            self.assertIn(str(folder), delivery.instruction())
        self.assertFalse(folder.exists())
        self.assertNotIn('_delivery', stats)
        self.assertEqual(dict(stats['delivery_files']), {'说明.md': '# 中文交付'.encode(), '报告.pdf': raw})
        with self.assertRaises(ValueError):
            delivery.write('结束.txt', '不能写')

    def test_exception_and_stop_cleanup(self):
        for error in (RuntimeError('失败'), KeyboardInterrupt()):
            stats = {}
            with self.assertRaises(type(error)):
                with deliveries.round_delivery(stats) as delivery:
                    folder = delivery.folder
                    delivery.write('中间.txt', '不应交出')
                    raise error
            self.assertFalse(folder.exists())
            self.assertNotIn('_delivery', stats)
            self.assertNotIn('delivery_files', stats)

    def test_paths_limits_and_links_are_rejected(self):
        with deliveries.round_delivery({}) as delivery:
            for name in ('../私密.txt', '/私密.txt', 'C:\\私密.txt', '..', '坏名:流', '末尾.'):
                with self.assertRaises(ValueError):
                    delivery.write(name, 'x')
            with patch.object(deliveries, 'MAX_BYTES', 2):
                with self.assertRaises(ValueError):
                    delivery.write('大.txt', 'abc')
            with tempfile.TemporaryDirectory() as outside:
                target = pathlib.Path(outside) / 'private.txt'
                target.write_bytes(b'private')
                link = delivery.folder / 'leak.txt'
                os.link(target, link)
                try:
                    with self.assertRaises(ValueError):
                        delivery.write(link.name, 'overwrite')
                    self.assertEqual(delivery.collect(), [])
                    self.assertEqual(delivery.skipped[0][0], 'leak.txt')
                    self.assertIn('链接', delivery.skipped[0][1])
                    self.assertEqual(target.read_bytes(), b'private')
                finally:
                    link.unlink()

    def test_collect_skips_invalid_entries_and_keeps_later_valid_files(self):
        cases = (
            ('count', {'MAX_FILES': 2}, (b'a', b'b', b'c'), ['a.txt', 'b.txt'], 'c.txt', '数量'),
            ('single', {'MAX_BYTES': 2}, (b'a', b'bbb', b'c'), ['a.txt', 'c.txt'], 'b.txt', '单个'),
            ('total', {'MAX_TOTAL': 3}, (b'aa', b'bb', b'c'), ['a.txt', 'c.txt'], 'b.txt', '合计'),
        )
        for case, limits, contents, accepted, rejected, reason in cases:
            with self.subTest(case=case), patch.multiple(deliveries, **limits):
                stats = {}
                with deliveries.round_delivery(stats) as delivery:
                    folder = delivery.folder
                    for name, raw in zip(('a.txt', 'b.txt', 'c.txt'), contents):
                        (folder / name).write_bytes(raw)
                    (folder / '子文件夹').mkdir()
                self.assertEqual([name for name, _ in stats['delivery_files']], accepted)
                self.assertIn(rejected, stats['delivery_notice'])
                self.assertIn(reason, stats['delivery_notice'])
                self.assertIn('子文件夹', stats['delivery_notice'])
                self.assertFalse(folder.exists())
                self.assertNotIn('_delivery', stats)

    def test_two_rounds_are_isolated(self):
        a, b = {}, {}
        with deliveries.round_delivery(a) as first, deliveries.round_delivery(b) as second:
            self.assertNotEqual(first.folder, second.folder)
            first.write('同名.txt', '甲')
            second.write('同名.txt', '乙')
        self.assertEqual(a['delivery_files'], [('同名.txt', '甲'.encode())])
        self.assertEqual(b['delivery_files'], [('同名.txt', '乙'.encode())])


class DeliveryTransport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-delivery-test-')
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.chat = GroupChat(self.root / 'space', members={'codex': FakeMember('codex', reply='文档已附上。')},
                              models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def test_native_tool_does_not_consume_memory_quota(self):
        stats = {}
        with deliveries.round_delivery(stats) as delivery:
            tools = memory_tools.MemoryTools(self.chat, 'codex', stats)
            tools.per_call = True
            result = tools.run('write_delivery_file', json.dumps({'name': '交付.txt', 'content': '文档正文'}))
            self.assertIn('已写入', result)
            self.assertEqual((delivery.folder / '交付.txt').read_text(encoding='utf-8'), '文档正文')
            self.assertEqual(stats.get('fetches', 0), 0)
            self.assertIn('write_delivery_file', [t['name'] for t in tools.tools])
        self.assertIn('错误', tools.run('write_delivery_file', {'name': '旧.txt', 'content': 'x'}))

    def test_open_item_is_work_only_and_leaves_a_notice_after_the_reply(self):
        doc, cmd = self.root / '报告.txt', self.root / '运行.cmd'
        doc.touch()
        cmd.touch()
        stats = {}
        tools = memory_tools.MemoryTools(self.chat, 'codex', stats)
        run = lambda target: tools.run('open_item', {'target': str(target)})
        with patch('memorynet.memory_tools.os.startfile', create=True) as launch, \
                patch('memorynet.memory_tools.webbrowser.open', return_value=True) as browse:
            self.assertIn('找不到', run(self.root / '缺失.txt'))
            self.assertIn('需要本轮已有', run(cmd))
            self.assertIn('只支持', run('file:///C:/fixture.txt'))
            launch.assert_not_called()
            browse.assert_not_called()
            self.assertIn('已打开', run(doc))
            self.assertIn('已打开', run(self.root))
            self.assertEqual(run('https://example.test/path?q=fixture'), '已打开：https://example.test/path')
            self.assertEqual([call.args[0] for call in launch.call_args_list], [str(doc.resolve()), str(self.root.resolve())])
            browse.assert_called_once_with('https://example.test/path?q=fixture')
            gate = Mock(return_value='需要用户确认')
            stats['project_gate'] = gate
            self.assertIn('需要用户确认', run(cmd))
            self.assertEqual(launch.call_count, 2)
            gate.return_value = ''
            self.assertIn('已打开', run(cmd))
            launch.assert_called_with(str(cmd.resolve()))
        user = self.chat.net.record('user', '打开报告', lane='甲')
        self.chat._finish('codex', {**stats, 'reply': '办好了。'}, user)
        notices = self.chat.notices(lane='甲')
        self.assertEqual([n['text'] for n in notices], ['已打开：' + p for p in stats['opened_items']])
        self.assertEqual(len({n['after'] for n in notices}), 1)
        self.assertGreater(notices[0]['after'], user)
        self.assertEqual(self.chat.notices(lane='乙'), [])
        for area in ({'home': True}, {'life': True}):
            self.assertNotIn('open_item', {tool['name'] for tool in memory_tools.offered_tools(**area)})
        self.assertIn('只能', memory_tools.MemoryTools(self.chat, 'codex', home=True).run('open_item', {'target': str(doc)}))

    def test_max_power_can_open_a_script_without_gate_or_model_authorization(self):
        cmd = self.root / '运行.cmd'
        cmd.touch()
        member = self.chat.members['codex']
        # With maximum power the gate only checks the user's read-only words (Codex review 2026-11-28: a script
        # launched past them could still write).
        gate = Mock(return_value='')
        with patch.object(member, 'can_change_files', True, create=True), \
                patch('memorynet.memory_tools.os.startfile', create=True) as launch:
            for max_power, use_gate in ((True, False), (False, True)):
                with self.subTest(use_gate=use_gate), patch.object(member, 'max_power', max_power, create=True), \
                        patch.object(self.chat, 'power_of', return_value=not max_power):
                    stats = {'project_gate': gate} if use_gate else {}
                    tools = memory_tools.MemoryTools(self.chat, 'codex', stats)
                    self.assertEqual(tools.run('open_item', {'target': str(cmd)}), '已打开：' + str(cmd.resolve()))
                    self.assertEqual(stats['opened_items'], [str(cmd.resolve())])
            gate.assert_called_once_with()
            self.assertEqual(launch.call_count, 2)
            gate.return_value = '用户这条写了「只读」，本轮只读，不能改文件。'
            with patch.object(member, 'max_power', True, create=True):
                tools = memory_tools.MemoryTools(self.chat, 'codex', {'project_gate': gate})
                self.assertIn('「只读」', tools.run('open_item', {'target': str(cmd)}))
            self.assertEqual(launch.call_count, 2)
            local = self.root / '工作副本'
            local.mkdir()
            with patch.object(self.chat, 'project', return_value=str(self.root)), \
                    patch.object(member, 'max_power', True, create=True):
                tools = memory_tools.MemoryTools(self.chat, 'codex', {'open_workdir': str(local)})
                self.assertIn('只能启动工作副本内', tools.run('open_item', {'target': str(cmd)}))
                tools = memory_tools.MemoryTools(self.chat, 'codex', {'readonly_round': True})
                self.assertNotIn('open_item', {t['name'] for t in tools.tools})
                self.assertIn('只读轮', tools.run('open_item', {'target': str(cmd)}))
                self.assertEqual(launch.call_count, 2)

    def test_opening_a_script_without_max_power_still_requires_the_gate(self):
        cmd = self.root / '运行.cmd'
        cmd.touch()
        member = self.chat.members['codex']
        gate = Mock(return_value='需要用户确认')
        stats = {}
        with patch.object(member, 'can_change_files', True, create=True), \
                patch.object(member, 'max_power', False, create=True), \
                patch.object(self.chat, 'power_of', return_value=False), \
                patch('memorynet.memory_tools.os.startfile', create=True) as launch:
            tools = memory_tools.MemoryTools(self.chat, 'codex', stats)
            self.assertIn('需要本轮已有', tools.run('open_item', {'target': str(cmd)}))
            stats['project_gate'] = gate
            self.assertIn('需要用户确认', tools.run('open_item', {'target': str(cmd)}))
            gate.assert_called_once_with()
            launch.assert_not_called()
        self.assertNotIn('opened_items', stats)

    def test_converse_injects_directory_and_cleans_before_finish(self):
        stats = {}
        original = self.chat._converse_with_delivery
        folders = []

        def fake(member, prompt, stats, project, show, files=None):
            delivery = stats['_delivery']
            folders.append(delivery.folder)
            self.assertIn(str(delivery.folder), str(prompt))
            delivery.write('说明.md', '# 成品')
            return '成品已附上。'
        with patch.object(self.chat, '_converse_with_delivery', side_effect=fake):
            reply = self.chat.converse('codex', '写文档', stats)
        self.assertEqual(reply, '成品已附上。')
        self.assertFalse(folders[0].exists())
        self.assertEqual(stats['delivery_files'], [('说明.md', '# 成品'.encode())])
        self.assertEqual(original.__name__, '_converse_with_delivery')

    def test_finish_uses_existing_store_with_images(self):
        from tests.test_attachments import PNG
        user = self.chat.net.record('user', '给我成品')
        payload = b'PRIVATE DOCUMENT SENTINEL 4cfa03'
        outcome = {'reply': '文件已附上。', 'delivery_files': [('报告.docx', payload)]}
        with patch('memorynet.rounds.take_shown', return_value=('文件已附上。', [('预览.png', PNG)], [])):
            result = self.chat._finish('codex', outcome, user)
        reply_id = self.chat.net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id DESC").fetchone()[0]
        self.assertEqual([f['name'] for f in self.chat.files_for(reply_id)], ['预览.png', '报告.docx'])
        self.assertEqual(self.chat.read_file(reply_id, 2), ('报告.docx', payload))
        words, numbers = self.chat.numbered(reply_id, result['text'])
        self.assertEqual(words, result['text'])
        self.assertIn(f'图{reply_id}-1 预览.png', numbers)
        self.assertIn(f'附件{reply_id}-2 报告.docx', numbers)
        self.assertIn(f'附件{reply_id}-2 报告.docx', '\n'.join(self.chat.history()[0]))
        stored = list((self.chat.net.folder / 'attachments').iterdir())
        self.assertTrue(all(p.suffix == '.mna' for p in stored))
        # Kept plain like the conversation (user decision 2026-10-29, again 2026-11-14 "改回明文").
        self.assertIn(payload, [p.read_bytes() for p in stored])

    def test_chat_send_carries_delivery_through_full_round(self):
        class Delivering(FakeMember):
            native_memory = True

            def send(self, prompt, cancelled=None, **kwargs):
                result = kwargs['tool_session'].run('write_delivery_file', {'name': '实际轮次.txt', 'content': '完整轮次成品'})
                if '已写入' not in result:
                    raise AssertionError(result)
                return '文件已附上。'
        self.chat.members['codex'] = Delivering('codex')
        result = self.chat.send('Codex 写一份文档')
        rows = self.chat.net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id DESC").fetchall()
        self.assertTrue(rows, repr(result))
        self.assertEqual(self.chat.read_file(rows[0][0], 1), ('实际轮次.txt', '完整轮次成品'.encode()))

    def test_resend_five_existing_files_in_one_reply_with_original_bytes(self):
        refs, expected = [], []
        for batch in [[('总说明.md', b'first\r\n')], [('规则版.md', b'rules'), ('施工单.docx', b'PK\x00\xff')],
                      [('插件方案.md', b'plugin')], [('对照.md', b'compare\r\n')]]:
            oid = self.chat.net.record('ai', '文件已交付。', member='codex')
            self.chat._keep_files(oid, batch)
            refs.extend(f'附件{oid}-{i}' for i in range(1, len(batch) + 1))
            expected.extend(batch)
        tag = '<重发附件>' + json.dumps({'文件': refs + refs[:1]}, ensure_ascii=False) + '</重发附件>'
        with patch.object(self.chat.members['codex'], 'send', return_value='五份都附上了。\n' + tag) as send:
            result = self.chat.send('把之前的五份文件一次重新发给我', targets=['codex'])['codex']
        send.assert_called_once()
        self.assertEqual(result['text'], '五份都附上了。')
        self.assertEqual([self.chat.read_file(result['id'], i['index']) for i in self.chat.files_for(result['id'])], expected)
        self.assertEqual(notes.visible_part('五份都附上了。\n' + tag[:19]), '五份都附上了。')
        self.assertIn('<重发附件>', str(send.call_args.args[0]))

    def test_resend_ignores_code_and_keeps_only_public_available_files_within_delivery_limit(self):
        src = self.chat.net.record('ai', '交付', member='codex')
        self.chat._keep_files(src, [('可重发.md', b'aa'), ('超出合计.md', b'bb')])
        private = self.chat.net.record('ai', '草稿', member='codex', session=chapters.PRIVATE)
        self.chat._keep_files(private, [('草稿.md', b'x')])
        hidden_round = self.chat.net.record('user', '隐藏这轮')
        hidden = self.chat.net.record('ai', '已隐藏', member='codex')
        self.chat._keep_files(hidden, [('已隐藏.md', b'x')])
        self.chat.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (hidden_round,))
        user = self.chat.net.record('user', '重新发附件')
        part = lambda oids: '<重发附件>' + json.dumps({'文件': oids}, ensure_ascii=False) + '</重发附件>'
        example = part([f'附件{src}-2'])
        refs = [f'附件{private}-1', f'附件{hidden}-1', f'附件{src}-999', f'附件{src}-1', f'附件{src}-2']
        with patch.object(deliveries, 'MAX_TOTAL', 3):
            result = self.chat._finish('codex', {'reply': f'示例：`{example}`\n' + part(refs)}, user)
        self.assertIn(f'`{example}`', result['text'])
        self.assertIn('重发提示', result['text'])
        self.assertIn('合计', result['text'])
        self.assertEqual([i['name'] for i in self.chat.files_for(result['id'])], ['可重发.md'])
        self.assertEqual(self.chat.read_file(src, 2), ('超出合计.md', b'bb'))

    def test_invalid_delivery_does_not_lose_reply_or_valid_attachments(self):
        outside = self.root / 'outside.txt'
        outside.write_bytes(b'private, not a delivery')
        folders = []

        def fake(member, prompt, stats, project, show, files=None):
            folder = stats['_delivery'].folder
            folders.append(folder)
            for index in range(21):
                (folder / f'{index:02}.txt').write_text(f'成品{index}', encoding='utf-8')
            (folder / '子文件夹').mkdir()
            os.link(outside, folder / '链接.txt')
            return '正文必须保留。'

        with patch.object(self.chat, '_converse_with_delivery', side_effect=fake):
            result = self.chat.send('Codex 写一份文档')
        rows = self.chat.net.db.execute("SELECT id FROM originals WHERE speaker='ai' ORDER BY id DESC").fetchall()
        self.assertTrue(rows, repr(result))
        reply_id = rows[0][0]
        text = self.chat.net.care_original_text(reply_id)
        self.assertTrue(text.startswith('正文必须保留。'))
        for name in ('20.txt', '子文件夹', '链接.txt'):
            self.assertIn(name, text)
        self.assertIn('交付提示', text)
        self.assertEqual([f['name'] for f in self.chat.files_for(reply_id)], [f'{i:02}.txt' for i in range(20)])
        self.assertEqual(self.chat.read_file(reply_id, 1), ('00.txt', '成品0'.encode()))
        self.assertEqual(outside.read_bytes(), b'private, not a delivery')
        self.assertFalse(folders[0].exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows default applications and Explorer')
    def test_native_open_reuses_an_expiring_space_copy_separately_from_save_as(self):
        oid = self.chat.net.record('ai', '文件', member='codex')
        self.chat._keep_files(oid, [('报告.docx', b'synthetic docx'), ('脚本.cmd', b'unsafe to launch')])
        chosen = self.root / 'chosen.docx'
        app = SimpleNamespace(chat=self.chat, native=lambda *_: str(chosen))
        body = {'original': oid, 'index': 1}
        cache = self.chat.net.folder / web_files.CACHE_NAME
        originals = {p.name: p.read_bytes() for p in (self.chat.net.folder / 'attachments').glob('*.mna')}
        with patch('memorynet.web_files.os.startfile') as start:
            self.assertTrue(web_files.action(app, 'save_file', body)['ok'])
            start.assert_not_called()
            self.assertFalse(cache.exists())
            self.assertTrue(web_files.action(app, 'open_file', body)['ok'])
            [copy] = cache.iterdir()
            self.assertEqual(copy.read_bytes(), b'synthetic docx')
            with patch.object(self.chat, 'read_file', side_effect=AssertionError('must reuse the cache')):
                web_files.action(app, 'open_file', body)
                with patch('memorynet.web_files.subprocess.Popen') as explorer:
                    web_files.action(app, 'show_file', body)
                explorer.assert_called_once_with(['explorer.exe', '/select,' + str(copy)])
            self.assertEqual([call.args[0] for call in start.call_args_list], [str(copy)] * 2)
            with self.assertRaisesRegex(ValueError, '运行代码'):
                web_files.action(app, 'open_file', dict(body, index=2))
            self.assertEqual(start.call_count, 2)
            expired = time.time() - 8 * 86400
            os.utime(copy, (expired, expired))
            with patch.object(pathlib.Path, 'unlink', side_effect=PermissionError('still open')):
                web_files.tidy(self.chat)
            self.assertTrue(copy.exists())
            web_files.tidy(self.chat)
            self.assertFalse(copy.exists())
            self.assertTrue(web_files.action(app, 'open_file', body)['ok'])
            self.assertEqual(copy.read_bytes(), b'synthetic docx')
            self.assertEqual(chosen.read_bytes(), b'synthetic docx')
            app.native = lambda *_: ''
            self.assertFalse(web_files.action(app, 'save_file', body)['ok'])
            self.assertEqual(start.call_count, 3)
        self.assertEqual({p.name: p.read_bytes() for p in (self.chat.net.folder / 'attachments').glob('*.mna')}, originals)

    @unittest.skipUnless(os.name == 'nt', 'Windows default applications')
    def test_reopening_a_cached_file_renews_its_seven_day_retention(self):
        oid = self.chat.net.record('ai', '文件', member='codex')
        self.chat._keep_files(oid, [('报告.txt', b'original')])
        app = SimpleNamespace(chat=self.chat)
        body = {'original': oid, 'index': 1}
        with patch('memorynet.web_files.os.startfile') as start:
            web_files.action(app, 'open_file', body)
            copy = pathlib.Path(start.call_args.args[0])
            copy.write_bytes(b'edited in the default app')
            first_open = time.time() - 6.9 * 86400
            os.utime(copy, (first_open, first_open))

            web_files.action(app, 'open_file', body)
            start.assert_called_with(str(copy))
            web_files.tidy(self.chat, now=first_open + 7.1 * 86400)
            self.assertTrue(copy.is_file(), 'reopening must renew the retention deadline')
            self.assertEqual(copy.read_bytes(), b'edited in the default app')
            self.assertEqual(self.chat.read_file(oid, 1)[1], b'original')

            web_files.tidy(self.chat, now=copy.stat().st_mtime + 7.1 * 86400)
            self.assertFalse(copy.exists())

    def test_web_metadata_preview_and_download_are_in_memory(self):
        oid = self.chat.net.record('ai', '文件', member='codex')
        raw = '<script>危险</script>'.encode()
        self.chat._keep_files(oid, [('说明.html', raw), ('报告.pdf', b'%PDF-1.7')])
        cards = web_files.describe(self.chat, oid, 'token')
        self.assertEqual(cards[0]['size'], len(raw))
        self.assertEqual(cards[0]['preview'], 'html')
        self.assertEqual(cards[1]['preview'], 'pdf')
        before = sorted(p.name for p in self.chat.net.folder.rglob('*'))
        data, kind, headers = web_files.response(self.chat, oid, 1, {'preview': ['text']})
        self.assertEqual(data, raw)
        self.assertEqual(kind, 'text/plain; charset=utf-8')
        self.assertIn('sandbox', headers['Content-Security-Policy'])
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn('inline;', headers['Content-Disposition'])
        self.assertIn('attachment;', web_files.response(self.chat, oid, 2, {'download': ['1']})[2]['Content-Disposition'])
        self.assertEqual(before, sorted(p.name for p in self.chat.net.folder.rglob('*')))

    def test_audio_delivery_plays_in_the_window(self):
        oid = self.chat.net.record('ai', '回复音频', member='claude')
        self.chat._keep_files(oid, [('回复.wav', b'RIFF\0\0\0\0WAVE'), ('回复.opus', b'OggS'), ('说明.txt', b'x')])
        self.assertEqual([c['preview'] for c in web_files.describe(self.chat, oid, 'token')], ['audio', 'audio', 'text'])
        self.assertEqual(web_files.response(self.chat, oid, 1, {})[1], 'audio/wav')
        self.assertEqual(web_files.response(self.chat, oid, 2, {})[1], 'audio/ogg')

    def test_copy_file_exports_a_cached_copy_and_renews_its_retention(self):
        oid = self.chat.net.record('user', '附件')
        self.chat._keep_files(oid, [('报告.txt', b'copy fixture'), ('报告.txt', b'other fixture')])
        body = {'original': oid, 'index': 1}
        app = SimpleNamespace(chat=self.chat)
        with patch('memorynet.web_files.subprocess.run') as shell:
            self.assertEqual(web_files.action(app, 'copy_file', body), {'ok': True})
            path = pathlib.Path(shell.call_args.kwargs['env']['LESWI_CLIPBOARD_FILE'])
            self.assertEqual(path.name, '报告.txt')
            self.assertEqual(path.parent, self.chat.net.folder / web_files.CACHE_NAME / f'{oid}_1')
            self.assertEqual(path.read_bytes(), b'copy fixture')
            self.assertTrue(web_files.action(app, 'copy_file', dict(body, index=2))['ok'])
            other = pathlib.Path(shell.call_args.kwargs['env']['LESWI_CLIPBOARD_FILE'])
            self.assertEqual(other.name, path.name)
            self.assertNotEqual(other.parent, path.parent)
            self.assertEqual(other.read_bytes(), b'other fixture')
            self.assertIn('Set-Clipboard -LiteralPath', shell.call_args.args[0][-1])
            first = time.time() - 6.9 * 86400
            os.utime(path, (first, first))
            self.assertTrue(web_files.action(app, 'copy_file', body)['ok'])
            web_files.tidy(self.chat, now=first + 7.1 * 86400)
            self.assertTrue(path.exists())
            web_files.tidy(self.chat, now=time.time() + 7.1 * 86400)
            self.assertFalse(path.parent.exists())
            self.assertFalse(other.parent.exists())
            self.assertEqual(self.chat.read_file(oid, 1), ('报告.txt', b'copy fixture'))

    def test_opening_text_file_declares_its_charset(self):
        oid = self.chat.net.record('ai', '文件', member='claude')
        self.chat._keep_files(oid, [('清单.md', '# 测试清单'.encode()), ('旧.txt', '旧文件'.encode('gbk')),
                                    ('报告.pdf', b'%PDF-1.7')])
        self.assertTrue(web_files.response(self.chat, oid, 1, {})[1].endswith('; charset=utf-8'))
        self.assertTrue(web_files.response(self.chat, oid, 2, {})[1].endswith('; charset=gb18030'))
        self.assertNotIn('charset', web_files.response(self.chat, oid, 3, {})[1])

    def test_pdf_preview_returns_page_and_original_stays_available(self):
        from tests.test_attachment_input import pdf

        oid = self.chat.net.record('ai', '文件', member='claude')
        raw = pdf()
        self.chat._keep_files(oid, [('报告.pdf', raw)])
        with patch('memorynet.web_files.attachments.pdf_pages', return_value=(3, [('第2页.png', b'page bytes', 'png')])) as render:
            page, mime, headers = web_files.response(self.chat, oid, 1, {'preview': ['pdf'], 'page': ['2']})
        self.assertEqual(render.call_args.args[1], [2])
        self.assertFalse(render.call_args.args[0].exists())
        self.assertEqual((page, mime, headers['X-Leswi-PDF-Pages']), (b'page bytes', 'image/png', '3'))
        self.assertEqual(web_files.response(self.chat, oid, 1, {})[0], raw)

    def test_office_files_use_local_parsers_and_keep_original_bytes(self):
        from memorynet.office_preview import A, P, R, S, W

        def packaged(entries):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
                for path, xml in entries.items():
                    archive.writestr(path, xml)
            return stream.getvalue()

        word = packaged({'word/document.xml': f'<w:document xmlns:w="{W[1:-1]}"><w:body>'
                         '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>正文</w:t></w:r></w:p>'
                         '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>表格</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
                         '</w:body></w:document>'})
        workbook = packaged({'xl/workbook.xml': f'<workbook xmlns="{S[1:-1]}" xmlns:r="{R[1:-1]}"><sheets>'
                             '<sheet name="库存" r:id="one"/><sheet name="订单" r:id="two"/></sheets></workbook>',
                             'xl/_rels/workbook.xml.rels': '<Relationships><Relationship Id="one" Target="worksheets/sheet2.xml"/>'
                             '<Relationship Id="two" Target="/xl/worksheets/sheet1.xml"/></Relationships>',
                             'xl/sharedStrings.xml': f'<sst xmlns="{S[1:-1]}"><si><t>现货</t></si></sst>',
                             'xl/worksheets/sheet2.xml': f'<worksheet xmlns="{S[1:-1]}"><sheetData><row r="4">'
                             '<c r="A4" t="s"><v>0</v></c><c r="C4"><f>1+1</f><v>2</v></c></row></sheetData></worksheet>',
                             'xl/worksheets/sheet1.xml': f'<worksheet xmlns="{S[1:-1]}"><sheetData><row r="1">'
                             '<c r="A1" t="inlineStr"><is><t>金额</t></is></c></row></sheetData></worksheet>'})
        slides = packaged({'ppt/presentation.xml': f'<p:presentation xmlns:p="{P[1:-1]}" xmlns:r="{R[1:-1]}">'
                            '<p:sldIdLst><p:sldId r:id="b"/><p:sldId r:id="a"/></p:sldIdLst></p:presentation>',
                            'ppt/_rels/presentation.xml.rels': '<Relationships><Relationship Id="a" Target="slides/slide1.xml"/>'
                            '<Relationship Id="b" Target="slides/slide2.xml"/></Relationships>',
                            **{f'ppt/slides/slide{i}.xml': f'<p:sld xmlns:p="{P[1:-1]}" xmlns:a="{A[1:-1]}">'
                               f'<a:p><a:r><a:t>内容{i}</a:t></a:r></a:p></p:sld>' for i in (1, 2)}})
        oid = self.chat.net.record('ai', '本轮结果', member='codex')
        self.chat._keep_files(oid, [('正文.docx', word), ('库存.xlsx', workbook), ('幻灯片.pptx', slides)])
        result = []
        for index, raw in enumerate((word, workbook, slides), 1):
            self.assertEqual(web_files.response(self.chat, oid, index, {})[0], raw)
            data, mime, _ = web_files.response(self.chat, oid, index, {'preview': ['office']})
            self.assertTrue(mime.startswith('application/json'))
            result.append(data)
        self.assertEqual(result[0]['blocks'], [['h1', '正文'], ['table', [['表格']]]])
        self.assertEqual([(sheet['name'], sheet['rows']) for sheet in result[1]['sheets']],
                         [('库存', [['4', ['现货', '', '2']]]), ('订单', [['1', ['金额']]])])
        self.assertEqual(result[2]['slides'], [['内容2'], ['内容1']])
