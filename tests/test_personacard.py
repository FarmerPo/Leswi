"""A character card made for another program becomes a companion persona, and what she holds is never cut silently.

The user's decision (2026-11-22): Leswi keeps no cards of its own; people bring their own, so a card dropped in has
to be understood. Tests use made-up PNG/JSON cards in a temporary folder, never the user's own.
"""
import base64
import json
from pathlib import Path
import queue
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile
import zlib
from unittest import mock

from memorynet import persona_sources, personacard, plugin_import as imp, web_plugins
from memorynet.companion import CORE_MAX, Persona, Pulse
from memorynet.plugins import Plugins

CARD = {'name': '小满', 'description': '{{char}} 是住在海边的图书管理员。', 'personality': '安静，爱笑',
        'scenario': '{{user}} 每周五来借一本书。', 'first_mes': '你来啦。', 'creator': 'someone'}


def chunk(kind, body):
    return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff)


def png_with_text(keyword, text, extra=b''):
    payload = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
    return payload + chunk(b'tEXt', keyword + b'\0' + text) + extra + chunk(b'IEND', b'')


def itxt(keyword, text, compressed=False):
    body = keyword + b'\0' + (b'\x01' if compressed else b'\x00') + b'\x00' + b'en\0' + b'\0'
    return chunk(b'iTXt', body + (zlib.compress(text) if compressed else text))


def png_with_chunk(*chunks):
    payload = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
    return payload + b''.join(chunks) + chunk(b'IEND', b'')


def card_png(card=None):
    raw = base64.b64encode(json.dumps(card or CARD, ensure_ascii=False).encode('utf-8'))
    return png_with_text(b'chara', raw)


class ReadingTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='personacard-')
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)

    def write(self, name, body):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode('utf-8') if isinstance(body, str) else body)
        return path

    def test_a_png_card_is_read_with_her_face(self):
        card = personacard.read(self.write('小满.png', card_png()))
        self.assertEqual(card['name'], '小满')
        self.assertEqual(card['author'], 'someone')
        self.assertIn('## 描述 Description\n小满 是住在海边的图书管理员。', card['text'])
        self.assertIn('## 性格 Personality\n安静，爱笑', card['text'])
        self.assertIn('用户 每周五来借一本书。', card['text'])
        self.assertTrue(card['picture'].startswith(b'\x89PNG'))  # the card's own picture becomes her face

    def test_a_greeting_is_not_part_of_her(self):
        card = personacard.read(self.write('c.png', card_png()))
        self.assertNotIn('你来啦。', card['text'])  # her first words belong to the chat, not to her core

    def test_a_fish_card_keeps_her_day_her_view_and_her_moods(self):
        # Shapes from dsh-fish-soul 40034323 lib/persona.js: perspective is a list or lines, moods an object or lines.
        listed = dict(CARD, mes_example='{{char}}：今天也来借书吗？', extensions={'fish_soul': {
            'routine': '工作日九点到图书馆，周末睡到中午。',
            'perspective': ['书比人可靠', '', '{{user}} 是例外'],
            'moods': {'开心': '话变多，爱用叠词', '低落': '', '犯懒': '只回一两个字'},
        }})
        card = personacard.read(self.write('fish.png', card_png(listed)))
        text = card['text']
        self.assertIn('## 作息 Routine\n工作日九点到图书馆，周末睡到中午。', text)
        self.assertIn('## 看事情的方式 Perspective\n- 书比人可靠\n- 用户 是例外', text)
        self.assertIn('## 不同心情下怎么说话 Moods\n- 开心：话变多，爱用叠词\n- 犯懒：只回一两个字', text)
        self.assertNotIn('低落', text)
        self.assertLess(text.index('## 作息 Routine'), text.index('## 说话的样子 Examples'))  # not the first cut
        lines = dict(CARD, extensions={'fish_soul': {'perspective': '书比人可靠\n雨天适合待着',
                                                     'moods': '开心：话变多\n生气：不说话'}})
        text = personacard.read(self.write('fish-lines.json', json.dumps(lines, ensure_ascii=False)))['text']
        self.assertIn('## 看事情的方式 Perspective\n书比人可靠\n雨天适合待着', text)
        self.assertIn('## 不同心情下怎么说话 Moods\n开心：话变多\n生气：不说话', text)
        self.assertNotIn('## 作息 Routine', text)  # nothing written, no empty heading
        for broken in (None, 'not an object', ['list']):
            card = personacard.read(self.write('odd.json', json.dumps(dict(CARD, extensions={'fish_soul': broken}))))
            self.assertNotIn('Routine', card['text'])

    def test_a_newer_spec_and_a_plain_json_card_are_read(self):
        newer = self.write('v3.json', json.dumps({'spec': 'chara_card_v3', 'spec_version': '3.0', 'data': CARD},
                                                ensure_ascii=False))
        older = self.write('v1.json', json.dumps(CARD, ensure_ascii=False))
        self.assertEqual(personacard.read(newer)['name'], '小满')
        self.assertEqual(personacard.read(older)['name'], '小满')
        self.assertIsNone(personacard.read(older)['picture'])  # nothing to use as her face

    def test_a_compressed_text_chunk_is_read_too(self):
        raw = base64.b64encode(json.dumps(CARD, ensure_ascii=False).encode('utf-8'))
        body = b'chara\0\0' + zlib.compress(raw)  # keyword, method 0, then the compressed card
        data = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', b'\x01' * 13) + chunk(b'zTXt', body) + chunk(b'IEND', b'')
        self.assertEqual(personacard.read(self.write('z.png', data))['name'], '小满')

    def test_a_compressed_itxt_card_is_read_too(self):
        raw = base64.b64encode(json.dumps(CARD, ensure_ascii=False).encode('utf-8'))
        plain = personacard.read(self.write('plain-itxt.png', png_with_chunk(itxt(b'chara', raw))))
        packed = personacard.read(self.write('packed-itxt.png', png_with_chunk(itxt(b'chara', raw, compressed=True))))
        self.assertEqual((plain['name'], packed['name']), ('小满', '小满'))
        self.assertEqual(plain['text'], packed['text'])  # the same card, whichever way the chunk was written

    def test_a_small_picture_cannot_unpack_into_a_huge_text(self):
        bomb = zlib.compress(b' ' * (2 * 1024 * 1024))  # ~2 KB on disk, 2 MB unpacked
        data = png_with_chunk(chunk(b'zTXt', b'chara\0\0' + bomb))
        with mock.patch.object(personacard, 'MAX_UNPACKED', 64 * 1024):
            self.assertEqual(list(personacard._texts(data)), [])  # stopped at the cap, nothing handed on
            self.assertIsNone(personacard.read(self.write('bomb.png', data)))

    def test_the_cap_is_not_lifted_once_it_is_spent(self):
        small = base64.b64encode(json.dumps({'name': '甲', 'description': '一'}, ensure_ascii=False).encode('utf-8'))
        raw = base64.b64encode(json.dumps(CARD, ensure_ascii=False).encode('utf-8'))
        data = png_with_chunk(chunk(b'zTXt', b'chara\0\0' + zlib.compress(small)),
                              chunk(b'zTXt', b'chara\0\0' + zlib.compress(raw)))
        with mock.patch.object(personacard, 'MAX_UNPACKED', len(small)):
            self.assertEqual([text for _, text in personacard._texts(data)], [small])  # not one chunk more

    def test_chunks_that_are_not_the_card_are_left_packed(self):
        raw = base64.b64encode(json.dumps(CARD, ensure_ascii=False).encode('utf-8'))
        data = png_with_chunk(chunk(b'zTXt', b'Comment\0\0' + zlib.compress(raw)),
                              chunk(b'iTXt', b'Software\0\0\0en\0\0' + raw))
        self.assertEqual(list(personacard._texts(data)), [])  # never unpacked: not the card's own chunk
        self.assertIsNone(personacard.read(self.write('notes.png', data)))

    def test_what_is_not_a_card_is_said_so(self):
        self.assertIsNone(personacard.read(self.write('notes.txt', 'hello')))
        self.assertIsNone(personacard.read(self.write('plain.png', b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', b'\x01' * 13)
                                                         + chunk(b'IEND', b''))))
        self.assertIsNone(personacard.read(self.write('broken.json', '{"name": "x", ')))
        self.assertIsNone(personacard.read(self.write('nameless.json', json.dumps({'description': '安静'}))))

    def test_a_very_long_card_is_kept_whole_in_the_file(self):
        long = dict(CARD, description='很长' * 12000 + '最后一句在这里')
        card = personacard.read(self.write('long.json', json.dumps(long, ensure_ascii=False)))
        self.assertIn('最后一句在这里', card['text'])  # the card is deleted once installed: nothing may be cut
        self.assertNotIn('省去了', card['text'])
        self.assertGreater(len(card['text']), 24000)  # not a 20,000-character cut any more


class ImportTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='personacard-import-')
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.root = self.base / 'work'
        self.root.mkdir()

    def install_card(self, card=None):
        source = self.base / '小满.png'
        source.write_bytes(card_png(card))
        result = imp.install(self.root, imp.take(self.root, source))
        self.assertIsNone(result['reason'])
        return result

    def test_a_dropped_card_become_a_persona_plugin(self):
        result = self.install_card()
        self.assertEqual([i['kind'] for i in result['items']], ['plugin'])
        self.assertEqual(result['items'][0]['name'], '小满')
        self.assertIn('角色卡', result['say'])  # what she holds, and what reaches her each round
        book = Plugins(self.root / 'plugins')
        entry = next(p for p in book.all() if not p['builtin'])
        self.assertEqual((entry['type'], entry['state'], entry['id']), ('persona', 'off', 'persona'))
        folder = Path(entry['folder'])
        self.assertEqual((folder / 'avatar.png').read_bytes(), card_png())
        self.assertIn('小满', (folder / 'persona.md').read_text(encoding='utf-8'))

    def test_a_dropped_card_retains_its_active_world_book_outside_the_persona_core(self):
        self.install_card({'spec': 'chara_card_v3', 'data': dict(CARD, character_book={'entries': [
            {'name': '闭馆时间', 'keys': ['闭馆'], 'content': '敲钟后关门。', 'enabled': True},
            {'name': '旧版设定', 'keys': ['闭馆'], 'content': '旧版从不关门。', 'enabled': False},
        ]})})
        book = Plugins(self.root / 'plugins')
        folder = Path(book.get('persona')['folder'])
        rows = persona_sources.sidecar(folder)
        self.assertEqual(rows, [{'title': '闭馆时间', 'keys': ['闭馆'], 'text': '敲钟后关门。', 'constant': False}])
        self.assertNotIn('敲钟后关门', (folder / 'persona.md').read_text(encoding='utf-8'))

    def test_world_book_import_reports_loss_and_keeps_disabled_rows(self):
        card = personacard.from_bytes(json.dumps({'data': dict(CARD, character_book={'entries': [
            {'name': '关闭的设定', 'content': '雾港。', 'enabled': False, 'insertion_order': 7,
             'extensions': {'scan_depth': 2, 'probability': 35}, 'secondary_keys': ['风']},
            {'name': '长文', 'content': '甲' * 801}, {'name': '空文', 'content': ''},
        ]})}).encode('utf-8'))
        disabled, long_text = card['world_book']
        self.assertEqual((disabled['enabled'], disabled['order'], disabled['scanDepth'], disabled['probability']),
                         (False, 7, 2, 35))
        self.assertEqual(len(long_text['text']), 800)
        self.assertIn('801', card['world_warnings'][0])
        self.assertIn('第 3 条不导入', card['world_warnings'][1])

    def test_unreadable_world_on_disk_is_reported_and_preserved(self):
        folder = self.root / 'bad-world'
        folder.mkdir()
        path = folder / 'world-book.json'
        broken = b'[{"title":"broken","text":""}]'
        path.write_bytes(broken)
        with self.assertRaisesRegex(persona_sources.WorldReadError, '第 1 条'):
            persona_sources.sidecar(folder, include_disabled=True)
        with self.assertRaises(persona_sources.WorldReadError):
            persona_sources.write_sidecar(folder, [{'title': '新书', 'text': '新的规则'}])
        self.assertEqual(path.read_bytes(), broken)

    def test_world_book_constancy_scanning_regex_and_budget(self):
        rows = persona_sources.world_rows([
            {'title': '先跳过', 'text': '甲' * 800, 'constant': True, 'order': 999},
            {'title': '太长', 'text': '乙' * 700, 'constant': True, 'order': 998},
            {'title': '当前主题', 'text': '丙' * 100, 'keys': 'HELLO', 'order': 996},
            {'title': '正则和次要词', 'text': '丁' * 100, 'keys': '/a{2,3}/i',
             'secondary': ['灯', '风'], 'logic': 3, 'order': 997},
            {'title': '被屏蔽', 'text': '戊', 'constant': True, 'probability': 0},
            {'title': '整词不命中', 'text': '己', 'keys': 'HELLO', 'wholeWords': True},
        ])
        result = persona_sources.prompt({'world': rows}, '', [], messages=['前文', 'worldhello AA 灯 风'])
        self.assertIn('先跳过', result)
        self.assertNotIn('太长', result)
        self.assertIn('当前主题', result)
        self.assertIn('正则和次要词', result)
        self.assertNotIn('被屏蔽', result)
        self.assertNotIn('整词不命中', result)
        self.assertNotIn('正则和次要词', persona_sources.prompt({'world': rows}, '', [], messages=['AA 风']))
        with self.assertRaisesRegex(ValueError, '正则触发词无法编译'):
            persona_sources.world_rows([{'title': '坏规则', 'text': '字段', 'keys': '/(/'}])

    def test_world_regex_timeout_keeps_other_entries_and_recovers(self):
        rows = persona_sources.world_rows([
            {'title': '递归正则', 'text': '规则', 'keys': '/^(a+)+$/'},
            {'title': '常驻规则', 'text': '常驻', 'constant': True},
        ])
        with self.assertLogs('memorynet.persona_sources', level='WARNING'):
            shown = persona_sources.prompt({'world': rows}, '', [], messages=['a' * 50 + '!'])
        self.assertIn('常驻规则', shown)
        self.assertNotIn('递归正则', shown)
        self.assertIn('递归正则', persona_sources.prompt({'world': rows}, 'aaaa', []))

    def test_world_regex_worker_startup_is_outside_match_timeout(self):
        rows = persona_sources.world_rows([
            {'title': '慢启动后应命中', 'text': '正常规则', 'keys': '/ca+t/'},
        ])
        worker = 'import time\ntime.sleep(2.1)\n' + persona_sources._REGEX_WORKER
        with patch.object(persona_sources, '_REGEX_WORKER', worker):
            shown = persona_sources.prompt({'world': rows}, 'cat', [])
        self.assertIn('慢启动后应命中', shown)

    def test_world_regex_timeout_does_not_discard_neighbouring_matches(self):
        rows = persona_sources.world_rows([
            {'title': '第一条正常正则', 'text': '第一条', 'keys': '/ca+t/'},
            {'title': '超时条目', 'text': '不应出现', 'keys': '/^(a+)+$/'},
            {'title': '匹配继续运行', 'text': '第三条', 'keys': '/do+g/'},
        ])
        with self.assertLogs('memorynet.persona_sources', level='WARNING'):
            shown = persona_sources.prompt({'world': rows}, 'a' * 50 + '! cat dog', [])
        self.assertIn('第一条正常正则', shown)
        self.assertIn('匹配继续运行', shown)
        self.assertNotIn('超时条目', shown)

    def test_world_regex_budget_stops_restarts_and_keeps_completed_matches(self):
        rows = persona_sources.world_rows([
            {'title': '先命中', 'text': '正常结果', 'keys': '/ca+t/'},
            *[{'title': f'慢规则 {i}', 'text': '慢结果', 'keys': f'/(?#rule{i})^(a+)+$/'}
              for i in range(8)],
            {'title': '预算用尽后不匹配', 'text': '过期结果', 'keys': '/do+g/'},
            {'title': '常驻继续', 'text': '常驻规则', 'constant': True},
            {'title': '字面继续', 'text': '字面规则', 'keys': ['dog']},
        ])
        with (patch.object(persona_sources, 'REGEX_ROUND_MATCH_BUDGET', .35, create=True),
              patch.object(persona_sources, 'REGEX_TIMEOUT', .12),
              self.assertLogs('memorynet.persona_sources', level='WARNING') as messages):
            shown = persona_sources.prompt({'world': rows}, 'a' * 100 + '! cat dog', [])
        self.assertIn('先命中', shown)
        self.assertIn('常驻继续', shown)
        self.assertIn('字面继续', shown)
        self.assertNotIn('预算用尽后不匹配', shown)
        self.assertEqual(len(messages.output), 1)
        self.assertIn('round time budget', messages.output[0])

    def _delay_regex_worker_restarts(self, seconds):
        create_worker = persona_sources._RegexWorker
        release = threading.Event()

        def start():
            worker = create_worker()
            if factory.call_count > 1:
                release.wait(seconds)
            return worker

        factory = self.enterContext(patch.object(persona_sources, '_RegexWorker', side_effect=start))
        self.addCleanup(release.set)
        return factory

    def test_world_regex_slow_restart_does_not_spend_match_budget(self):
        rows = persona_sources.world_rows([
            {'title': '重开前命中', 'text': '规则', 'keys': '/ca+t/'},
            {'title': '超时条目', 'text': '规则', 'keys': '/^(a+)+$/'},
            {'title': '重开后第一条', 'text': '规则', 'keys': '/do+g/'},
            {'title': '重开后第二条', 'text': '规则', 'keys': '/bi+rd/'},
        ])
        factory = self._delay_regex_worker_restarts(2)
        with self.assertLogs('memorynet.persona_sources', level='WARNING'):
            start = time.monotonic()
            shown = persona_sources.prompt({'world': rows}, 'a' * 50 + '! cat dog bird', [])
            elapsed = time.monotonic() - start
        self.assertIn('重开前命中', shown)
        self.assertIn('重开后第一条', shown)
        self.assertIn('重开后第二条', shown)
        self.assertNotIn('超时条目', shown)
        self.assertEqual(factory.call_count, 2)
        self.assertLess(elapsed, 5.0)

    def test_world_regex_slow_restarts_stop_at_hard_round_deadline(self):
        rows = persona_sources.world_rows([
            {'title': f'慢规则 {row}', 'text': '规则',
             'keys': [f'/(?#rule{row}_{key})^(a+)+$/' for key in range(8)]}
            for row in range(32)
        ])
        now = 0.0
        real_wait = persona_sources.wait
        workers = [mock.Mock() for _ in range(3)]

        def expect(*values, deadline):
            nonlocal now
            if values == ('yes', 'no'):
                now = deadline
                raise queue.Empty
            return values[0]

        def wait_for_start(futures, timeout):
            nonlocal now
            result = real_wait(futures)
            if now == 0:  # the first worker starts immediately
                return result
            now += min(3.0, timeout)  # each restart would take three seconds
            return result if timeout >= 3.0 else SimpleNamespace(done=set())

        for worker in workers:
            worker.expect.side_effect = expect
        with (patch.object(persona_sources, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch.object(persona_sources, 'wait', side_effect=wait_for_start),
              patch.object(persona_sources, '_RegexWorker', side_effect=workers) as factory,
              self.assertLogs('memorynet.persona_sources', level='WARNING') as messages):
            shown = persona_sources.prompt({'world': rows}, 'a' * 50 + '!', [])
        self.assertEqual(shown, '')
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(now, 5.0)
        workers[-1].send.assert_not_called()
        workers[-1].close.assert_called_once_with()
        self.assertEqual(len(messages.output), 1)
        self.assertRegex(messages.output[0], r'round time budget exhausted: [1-9]\d* skipped')

    def test_world_regex_restart_wait_timeout_reports_one_round_deadline(self):
        worker = mock.Mock()
        worker.expect.side_effect = [None, None, queue.Empty]
        patterns = {(0, 'cat'): ('cat', 0), (0, 'dog'): ('dog', 0)}
        with (patch.object(persona_sources, 'time', SimpleNamespace(monotonic=lambda: 0)),
              patch.object(persona_sources, '_start_regex_worker', side_effect=[worker, queue.Empty]),
              self.assertLogs('memorynet.persona_sources', level='WARNING') as messages):
            self.assertEqual(persona_sources._regex_results(['cat dog'], patterns), {})
        worker.close.assert_called_once_with()
        self.assertEqual(len(messages.output), 1, messages.output)
        self.assertIn('round time budget exhausted: 1 skipped, 1 previous failures', messages.output[0])

    def test_a_card_with_no_model_can_be_given_one_in_the_settings(self):
        self.install_card()
        book = Plugins(self.root / 'plugins')
        book.set_state('persona', True)
        persona = next(iter(book.personas().values()))
        self.assertEqual(persona.model_member, '')
        persona.save_model('claude')
        book.set_state('persona', True)  # the user's own choice keeps it approved, not sent back to pending
        entry = book.get('persona')
        self.assertEqual((entry['state'], entry['model']), ('on', 'claude'))
        self.assertEqual(list(book.personas()), ['persona'])

    def test_a_long_card_is_cut_only_where_it_is_sent(self):
        self.install_card(dict(CARD, description='安静' * 4000 + '最后一句'))
        book = Plugins(self.root / 'plugins')
        book.set_state('persona', True)
        persona = next(iter(book.personas().values()))
        self.assertTrue(persona.avatar)  # the card's own picture is her face
        self.assertEqual(len(persona.core()), CORE_MAX)
        self.assertGreater(persona.size(), CORE_MAX)
        self.assertIn('最后一句', (persona.folder / 'persona.md').read_text(encoding='utf-8'))  # whole in the file
        persona.save_core('好' * (CORE_MAX + 2000))  # the user's own text is kept whole, only sending is cut
        self.assertEqual(persona.size(), CORE_MAX + 2000)
        self.assertEqual(len(Persona(persona.id, persona.folder).core()), CORE_MAX)

    def test_a_drafted_card_is_saved_whole_on_both_import_lines(self):
        # user 2026-12-02: drafting cut cards at 3000 (real line) and 1500 (virtual line) before they were saved.
        from memorynet import persona_biography, web_import
        text = '安静' * 4000 + '最后一句'
        raw = json.dumps({'reply': '写好了。', 'name': '小满', 'text': text}, ensure_ascii=False)
        card = web_import._model_result({'found': {}}, raw, True)[2]
        self.assertEqual(card['text'], text)
        with mock.patch.object(persona_biography, 'parse', return_value=[]):
            self.assertEqual(persona_biography.draft_card({'name': '小满', 'text': text}, '', None)['text'], text)

    def test_a_packages_own_manifest_is_not_a_second_card(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        with zipfile.ZipFile(inbox / '卡加说明.zip', 'w') as archive:
            archive.writestr('包里/卡.png', card_png())
            archive.writestr('包里/plugin.json', json.dumps({'id': 'x', 'name': '主题', 'description': '一份说明',
                                                             'type': 'nonsense'}, ensure_ascii=False))
        result = imp.scan(self.root)[0]
        self.assertIsNone(result['reason'])  # the manifest says what a package is, not who she is
        self.assertEqual(result['items'][0]['name'], '小满')

    def test_a_package_with_two_cards_is_refused_and_left_in_the_inbox(self):
        inbox = self.root / imp.INBOX
        inbox.mkdir()
        package = inbox / '两张卡.zip'
        with zipfile.ZipFile(package, 'w') as archive:
            archive.writestr('包里/Alpha.png', card_png(dict(CARD, name='Alpha')))
            archive.writestr('包里/Beta.png', card_png(dict(CARD, name='Beta')))
        result = imp.scan(self.root)[0]
        self.assertEqual(result['reason'], 'cards_several')
        self.assertIn('一次只装一张', result['say'])  # said plainly, not installed as if the package were done
        self.assertTrue(package.exists())  # the original stays: only one card of two was readable
        self.assertEqual(imp.install(self.root, result)['reason'], 'cards_several')
        self.assertFalse((self.root / 'plugins').exists() and any((self.root / 'plugins').iterdir()))

    def _package(self, name, entries):
        inbox = self.root / imp.INBOX
        inbox.mkdir(exist_ok=True)
        package = inbox / name
        with zipfile.ZipFile(package, 'w') as archive:
            for path, body in entries.items():
                archive.writestr(path, body)
        return package

    def test_a_card_among_a_few_pictures_is_still_installed(self):
        pictures = {f'包里/b{n:02d}.png': png_with_text(b'Software', b'x') for n in range(imp.CARD_SCAN - 1)}
        self._package('图多一张卡.zip', {'包里/a.png': card_png(), **pictures})  # exactly the scan limit: all read
        result = imp.scan(self.root)[0]
        self.assertIsNone(result['reason'])
        self.assertEqual(result['items'][0]['name'], '小满')

    def test_a_second_card_past_the_scan_limit_keeps_the_whole_package(self):
        pictures = {f'包里/b{n:02d}.png': png_with_text(b'Software', b'x') for n in range(imp.CARD_SCAN - 1)}
        package = self._package('一卡十图又一卡.zip', {
            '包里/a.png': card_png(), **pictures, '包里/z.png': card_png(dict(CARD, name='Beta'))})  # never read
        result = imp.scan(self.root)[0]
        self.assertEqual(result['reason'], 'cards_unscanned')  # one card found is not "the package holds one"
        self.assertIn('没有全部看完', result['say'])
        self.assertTrue(package.exists())  # the original stays, the unread second card with it
        self.assertEqual(imp.install(self.root, result)['reason'], 'cards_unscanned')
        self.assertFalse((self.root / 'plugins').exists() and any((self.root / 'plugins').iterdir()))

    def test_a_card_past_the_scan_limit_is_not_called_nothing_known(self):
        pictures = {f'包里/a{n:02d}.png': png_with_text(b'Software', b'x') for n in range(imp.CARD_SCAN)}
        package = self._package('十二图夹一卡.zip', {**pictures, '包里/z.png': card_png()})
        result = imp.scan(self.root)[0]
        self.assertEqual(result['reason'], 'cards_unscanned')  # said as "not read through", not "nothing here"
        self.assertTrue(package.exists())

    def test_a_package_with_its_own_plugin_keeps_its_picture(self):
        package = self.base / 'bundle.zip'
        import io
        import zipfile
        with zipfile.ZipFile(package, 'w') as archive:
            archive.writestr('bundle/theme/plugin.json', json.dumps({'id': 'theme', 'name': '主题', 'type': 'member',
                                                                    'entry': 'plugin.py', 'touches': [], 'network': False}))
            archive.writestr('bundle/theme/plugin.py', 'def create(context):\n    return None\n')
            archive.writestr('bundle/theme/shot.png', card_png())
        result = imp.take(self.root, package)
        self.assertIsNone(result['reason'])
        self.assertEqual([(i['kind'], i['name']) for i in result['items']], [('plugin', '主题')])


class SettingsTests(unittest.TestCase):
    """What the settings page asks for: how much reaches her, and which member lends her the model."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix='personacard-settings-')
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)
        self.root = self.base / 'work'
        self.root.mkdir()
        source = self.base / '小满.png'
        source.write_bytes(card_png(dict(CARD, description='安静' * 4000)))
        imp.install(self.root, imp.take(self.root, source))
        self.chat = SimpleNamespace(root=self.root, plugins=Plugins(self.root / 'plugins'), refresh_companions=lambda: None,
                                    pulse=Pulse(self.root / 'companion.json'),
                                    life_relationship=lambda member: '越来越熟了' if member == 'persona' else '')
        self.app = SimpleNamespace(chat=self.chat, settings=lambda: {'ok': True}, space_lock=threading.RLock(),
                                   refresh_companions=lambda: None)

    def test_the_editor_says_how_much_of_her_is_sent(self):
        got = web_plugins.act(self.app, 'persona_get', {'id': 'persona'})
        self.assertEqual(got['limit'], CORE_MAX)
        self.assertEqual(got['relationship_stage'], '越来越熟了')
        self.assertGreater(len(got['text']), got['limit'])  # the page can tell the user the rest stays behind
        self.assertNotIn('biography', got)

    def test_the_user_picks_which_member_lends_her_the_model(self):
        self.chat.plugins.set_state('persona', True)
        web_plugins.act(self.app, 'persona_model', {'id': 'persona', 'model': 'claude'})
        entry = Plugins(self.root / 'plugins').get('persona')
        self.assertEqual((entry['model'], entry['state']), ('claude', 'on'))  # the user's pick keeps it approved
        with self.assertRaises(KeyError):
            web_plugins.act(self.app, 'persona_model', {'id': 'images2', 'model': 'claude'})

    def test_a_different_installed_character_does_not_inherit_a_reused_id_world_book(self):
        act = lambda action, **body: web_plugins.act(self.app, action, {'id': 'persona', **body})
        original = act('persona_get')['fiction']
        act('persona_biography_material', revision=original['revision'], material={'world': [
            {'title': '小满的约定', 'text': '图书馆的钥匙放在花瓶旁。'},
        ]})
        self.assertEqual(act('persona_get')['fiction']['world'][0]['title'], '小满的约定')
        self.chat.plugins.delete('persona')
        source = self.base / 'another.png'
        source.write_bytes(card_png(dict(CARD, name='另一位', description='在山上修钟。')))
        self.assertIsNone(imp.install(self.root, imp.take(self.root, source))['reason'])
        got = act('persona_get')
        self.assertEqual(got['name'], '另一位')
        self.assertEqual(got['fiction']['world'], [])

    def test_the_user_can_set_and_change_the_photo_style_in_the_card(self):
        card = web_plugins.act(self.app, 'persona_get', {'id': 'persona'})
        self.assertIsNone(card['appearance'])
        change = {'id': 'persona', 'text': card['text'], 'appearance': {'style': 'game_cg', 'source_work': '远山'}}
        web_plugins.act(self.app, 'persona_save', change)
        self.assertEqual(web_plugins.act(self.app, 'persona_get', {'id': 'persona'})['appearance'], change['appearance'])
        with self.assertRaisesRegex(ValueError, '画风'):
            web_plugins.act(self.app, 'persona_save', dict(change, appearance={'style': 'unknown'}))
        self.assertEqual(Pulse(self.chat.pulse.file).photo_appearance('persona'), change['appearance'])


class SpeakingTests(unittest.TestCase):
    """She borrows a member's model and gets her own text each round, whichever program the card came from."""

    def test_she_speaks_from_the_card_that_was_imported(self):
        from memorynet.companion import Companion, frame

        class Base:
            label = 'Claude'

            def send(self, prompt, cancelled=None, **options):
                self.prompt = prompt
                return '在。'

        holder = tempfile.TemporaryDirectory(prefix='personacard-speak-')
        self.addCleanup(holder.cleanup)
        root = Path(holder.name) / 'work'
        root.mkdir()
        source = Path(holder.name) / '小满.png'
        source.write_bytes(card_png())
        imp.install(root, imp.take(root, source))
        book = Plugins(root / 'plugins')
        book.set_state('persona', True)
        persona = next(iter(book.personas().values()))
        base = Base()
        Companion(persona, base).send(frame(persona, ''))
        self.assertIn('你是小满', base.prompt)
        self.assertIn('安静，爱笑', base.prompt)
        self.assertIn('[这里是生活区]', base.prompt)


if __name__ == '__main__':
    unittest.main()
