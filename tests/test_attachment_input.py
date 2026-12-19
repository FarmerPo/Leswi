"""Input attachments: complete originals, short prompts, round-scoped plaintext and page requests."""
import io
import json
import os
import pathlib
import re
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from memorynet import attachments, chapters
from memorynet.groupchat import GroupChat
from memorynet.notes import visible_part
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember


def word(text):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, value in [('document', text), ('header1', '页眉'), ('comments', '批注')]:
            archive.writestr(f'word/{name}.xml',
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:p><w:r><w:t>{value}</w:t></w:r></w:p></w:document>')
    return data.getvalue()


def pdf():
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents 4 0 R >>',
               b'<< /Length 27 >>\nstream\n0 0 1 rg 10 10 80 80 re f\nendstream']
    raw, offsets = b'%PDF-1.4\n', []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(raw))
        raw += f'{i} 0 obj\n'.encode() + obj + b'\nendobj\n'
    start = len(raw)
    raw += b'xref\n0 5\n0000000000 65535 f \n'
    raw += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets)
    return raw + f'trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode()


class InputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='leswi-input-check-')
        self.addCleanup(self.temp.cleanup)
        self.members = {key: FakeMember(key, reply='看到了') for key in ('codex', 'claude', 'gpt', 'deepseek')}
        self.chat = GroupChat(pathlib.Path(self.temp.name) / 'chat', members=self.members,
                              models=FakeModels(), autosave_seconds=3600).start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def keep(self, name='资料.docx', raw=None):
        original = self.chat.net.record('user', '看看附件\n（附件：' + name + '）')
        self.chat._keep_files(original, [(name, raw if raw is not None else word('正文' * 9000))])
        return f'附件{original}-1'

    def test_upload_pdf_word_long_text_and_inline_boundary(self):
        for name, raw in [('a.pdf', pdf()), ('a.docx', word('正文')), ('a.txt', b'a' * 60001)]:
            item = attachments.from_bytes(name, raw)
            self.assertEqual(item.raw, raw)
            self.assertEqual(item.text, '')
            self.assertLess(len(attachments.prompt_block([item])), 150)
        self.assertEqual(len(attachments.from_bytes('a.txt', b'a' * 2000).text), 2000)
        self.assertEqual(attachments.from_bytes('a.txt', b'a' * 2001).text, '')
        self.assertEqual(attachments.from_bytes('b.txt', b'b' * 1001, used_chars=1000).text, '')
        with self.assertRaisesRegex(ValueError, '10 MB'):
            attachments.from_bytes('large.pdf', b'x' * (attachments.MAX_FILE_BYTES + 1))

    def test_original_exists_only_during_the_round_and_later_requests_reopen_it(self):
        raw = word('完整原件')
        key = self.keep(raw=raw)
        for _ in range(2):
            with attachments.RoundFiles(self.chat, 'codex') as files:
                path = files.open(key)
                self.assertEqual(path.read_bytes(), raw)
                self.assertFalse(path.is_relative_to(self.chat.net.folder))
                text, pictures = files.take('<取附件>' + json.dumps({'文件': key}) + '</取附件>')
                for content in ('完整原件', '页眉', '批注'):
                    self.assertIn(content, text)
                self.assertEqual(pictures, [])
            self.assertFalse(path.exists())
        self.assertEqual(self.chat.read_file(1, 1)[1], raw)
        # Kept plain like the rest of the user's data (user decision 2026-10-29, confirmed again 2026-11-14 "改回明文").
        stored = next((self.chat.net.folder / 'attachments').glob('*.mna')).read_bytes()
        from memorynet.protect import sealed
        self.assertFalse(sealed(stored))
        self.assertEqual(self.chat.read_file(1, 1)[1], raw)
        self.assertIn(key, self.chat.numbered(1, '看看\n（附件：资料.docx）')[1])

    def test_private_and_hidden_records_are_not_retrievable_by_another_member(self):
        from memorynet.chapters import PRIVATE
        private = self.chat.net.record('ai', '私下想法', member='claude', session=PRIVATE)
        self.chat._keep_files(private, [('私密.txt', b'private')])
        with attachments.RoundFiles(self.chat, 'gpt') as files:
            with self.assertRaisesRegex(ValueError, '不可读取'):
                files.open(f'附件{private}-1')
        key = self.keep()
        original = int(key.split('-')[0].removeprefix('附件'))
        self.chat.net.db.execute('INSERT INTO hidden_rounds(round) VALUES(?)', (original,))
        with attachments.RoundFiles(self.chat, 'gpt') as files:
            with self.assertRaisesRegex(ValueError, '不可读取'):
                files.open(key)

    def test_cleanup_on_failure_and_invalid_requests(self):
        key = self.keep()
        with self.assertRaisesRegex(RuntimeError, '中断'):
            with attachments.RoundFiles(self.chat, 'codex') as files:
                path = files.open(key)
                raise RuntimeError('中断')
        self.assertFalse(path.exists())
        with attachments.RoundFiles(self.chat, 'codex') as files:
            for value in [[], {'文件': '../private'}, {'文件': '附件999-1'}, {'文件': key, '字数': None}]:
                text, _ = files.take('<取附件>' + json.dumps(value) + '</取附件>')
                self.assertIn('附件未读成', text)
            files.calls = attachments.FILE_ROUNDS
            with self.assertRaisesRegex(RuntimeError, '次数用完'):
                files.take('<取附件>{}</取附件>')
        self.assertEqual(visible_part('开始<取附件>{"文件":"附件1-1"}</取附件>'), '开始')

    def test_each_members_loop_gets_path_then_requested_content_and_cleanup(self):
        raw = word('这是按需读取的正文')
        seen = []
        for key, member in self.members.items():
            def send(prompt, cancelled=None, images=(), *, member=member):
                member.prompts.append(str(prompt))
                if len(member.prompts) == 1:
                    self.assertNotIn('这是按需读取的正文', prompt)
                    line = next(line for line in str(prompt).splitlines() if ' · 资料.docx · ' in line)
                    path = pathlib.Path(line.split(' · ')[-1])
                    self.assertEqual(path.read_bytes(), raw)
                    seen.append(path)
                    return '<取附件>{"文件":"' + line.split(' · ')[0] + '"}</取附件>'
                self.assertIn('这是按需读取的正文', prompt)
                return '读到了'
            member.send = send
            result = self.chat.send('@' + key + ' 看看文档', targets=[key], attachments=[attachments.from_bytes('资料.docx', raw)])
            self.assertNotIn('error', result[key], str(result))
            self.assertEqual(len(member.prompts), 2)
        self.assertTrue(all(not path.exists() for path in seen))

    def test_old_delivery_can_be_found_and_read_from_a_topic_in_chat(self):
        net = self.chat.net
        net.set_setting('recent_rounds', 0)
        first = net.record('user', '请研究 AIRI。')
        original = net.record('ai', 'AIRI 调研已交付。', member='gpt')
        self.chat._keep_files(original, [('AIRI调研.md', '口型由实际播放的音频驱动。'.encode())])
        chapters.index_originals(net)
        net.db.execute('INSERT INTO chapters(id,first_round,last_round,created,updated) VALUES(1,?,?,?,?)',
                       (first, first, '2026-11-19', '2026-11-19'))
        net.db.execute('INSERT INTO chapter_rounds VALUES(1,?)', (first,))
        member = self.members['codex']

        def send(prompt, cancelled=None):
            member.prompts.append(str(prompt))
            step = len(member.prompts)
            if step == 1:
                self.assertNotIn(attachments.FILE_HOW, prompt)
                self.assertNotIn('AIRI调研.md', prompt)
                return '<取记忆>{"搜索":["GPT 做的 AIRI 文件"]}</取记忆>'
            if step == 2:
                match = re.search(r'第 (\d+) 章 · 原话 #(\d+)（gpt）：AIRI 调研已交付。', str(prompt))
                self.assertIsNotNone(match, str(prompt))
                return f'<取记忆>{{"章节":[{match[1]}],"原话":[{match[2]}]}}</取记忆>'
            if step == 3:
                keys = re.findall(r'附件(\d+-\d+) AIRI调研\.md', str(prompt))
                self.assertEqual(keys, [f'{original}-1'] * 2)
                self.assertEqual(str(prompt).count(attachments.FILE_HOW), 1)
                return f'<取附件>{{"文件":"附件{keys[0]}"}}</取附件>'
            self.assertIn('口型由实际播放的音频驱动。', prompt)
            return '读到了旧附件正文。'

        member.send = send
        result = self.chat.send('GPT 做的 AIRI 文件', targets=['codex'])
        self.assertIn('读到了旧附件正文。', result['codex'].get('text', ''), str(result))
        self.assertEqual(len(member.prompts), 4)
        self.assertEqual(net.care_original_text(original), 'AIRI 调研已交付。')

    def test_explicit_prior_attachment_is_ready_at_the_first_send(self):
        raw = ('接口约定' * 12000).encode()
        key = self.keep('面板接口.md', raw)
        member = self.members['claude']
        seen = []

        def send(prompt, cancelled=None):
            line = next(line for line in prompt.splitlines() if line.startswith(f'{key} · '))
            path = pathlib.Path(line.split(' · ')[-1])
            self.assertEqual(path.read_bytes(), raw)
            self.assertNotIn('接口约定' * 20, prompt)
            seen.append(path)
            return '原件已读。'

        member.send = send
        result = self.chat.send(f'@Claude 按{key}核对约定。', targets=['claude'])
        self.assertEqual(result['claude']['text'], '原件已读。')
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].exists())

    def test_text_pagination_and_word_internal_image(self):
        key = self.keep('long.txt', b'0123456789' * 1000)
        with attachments.RoundFiles(self.chat, 'codex') as files:
            text, _ = files.take('<取附件>' + json.dumps({'文件': key, '起点': 9000, '字数': 1000}) + '</取附件>')
            self.assertIn('本次9000:10000', text)
            self.assertTrue(text.endswith('0123456789' * 100))
        buf = io.BytesIO(word('内容'))
        from tests.test_attachments import PNG
        with zipfile.ZipFile(buf, 'a') as archive:
            archive.writestr('word/media/image1.png', PNG)
        key = self.keep(raw=buf.getvalue())
        with attachments.RoundFiles(self.chat, 'gpt') as files:
            _, pictures = files.take('<取附件>' + json.dumps({'文件': key, '条目': 'word/media/image1.png'}) + '</取附件>')
            self.assertEqual(pictures, [('word/media/image1.png', PNG, 'png')])

    def test_pdf_requests_deliver_page_images_to_each_member(self):
        from tests.test_attachments import PNG
        for key, member in self.members.items():
            def send(prompt, cancelled=None, images=(), *, member=member):
                member.prompts.append(str(prompt))
                if len(member.prompts) == 1:
                    self.assertEqual(list(images), [])
                    line = next(line for line in str(prompt).splitlines() if ' · 资料.pdf · ' in line)
                    return '<取附件>{"文件":"' + line.split(' · ')[0] + '","页":[1]}</取附件>'
                self.assertIn('共3页', prompt)
                self.assertIn('其余页请按页码再取', prompt)
                self.assertEqual(list(images), [('资料.pdf 第1页.png', PNG, 'png')])
                return '看到了页面'
            member.send = send
            with patch.object(attachments, 'pdf_pages', return_value=(3, [('资料.pdf 第1页.png', PNG, 'png')])) as render:
                result = self.chat.send('@' + key + ' 看看PDF', targets=[key], attachments=[attachments.from_bytes('资料.pdf', pdf())])
                self.assertNotIn('error', result[key], str(result))
                render.assert_called_once()
                self.assertFalse(render.call_args.args[0].exists())
            self.assertEqual(len(member.prompts), 2)

    @unittest.skipUnless(os.name == 'nt', 'Windows PDF renderer')
    def test_real_windows_pdf_renderer_returns_page_and_total(self):
        key = self.keep('扫描件.pdf', pdf())
        with attachments.RoundFiles(self.chat, 'gpt') as files:
            text, pictures = files.take('<取附件>' + json.dumps({'文件': key, '页': [1]}) + '</取附件>')
            self.assertIn('共1页', text)
            self.assertEqual(len(pictures), 1)
            self.assertEqual(attachments.image_kind(pictures[0][1]), 'png')
            self.assertEqual(max(attachments.picture_size(pictures[0][1])), 1600)
            text, pictures = files.take('<取附件>' + json.dumps({'文件': key, '页': [2]}) + '</取附件>')
            self.assertIn('无法打开或页码超出范围', text)
            self.assertEqual(pictures, [])


if __name__ == '__main__':
    unittest.main()
