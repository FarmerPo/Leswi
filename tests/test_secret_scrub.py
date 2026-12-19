"""Keys pasted into the chat never reach the memory net word for word (found 2026-11-06)."""
import json
import pathlib
import sqlite3
import tempfile
import unittest
from contextlib import closing

from memorynet import worklog
from memorynet.homenet import Home
from memorynet.net import MemoryNet
from memorynet.secret_scrub import scrub

DEEPSEEK = 'sk-' + '3f9a1c' * 5 + 'ab'  # the shape of a DeepSeek key, not a real one
KEYS = {
    DEEPSEEK: 'API 密钥',
    'sk-proj-' + 'Ab3dEf9h' * 6: 'API 密钥',
    'sk-ant-api03-' + 'x9Yz' * 12: 'Anthropic 密钥',
    'ghp_' + 'a1B2c3D4e5' * 4: 'GitHub 令牌',
    'AKIA' + 'ABCDEFGH12345678': 'AWS 密钥',
    'AIza' + 'Sy' + 'B' * 33: 'Google 密钥',
    'hf_' + 'aB3' * 12: 'Hugging Face 令牌',
    '-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----': '私钥',
}


class ScrubTests(unittest.TestCase):
    def test_each_key_shape_becomes_a_placeholder(self):
        for key, what in KEYS.items():
            with self.subTest(what=what):
                self.assertEqual(scrub(f'用这个：{key} 就行'), f'用这个：[已隐藏：{what}] 就行')

    def test_ordinary_words_are_left_alone(self):
        for text in ('pip install scikit-learn', 'sk-xxxxxxxxxxxxxxxxxxxxxxxx 换成你的密钥', 'task-1234567890abcdefghij',
                     'commit 3f9a1c3f9a1c3f9a1c3f9a1c3f9a1c3f9a1c3f9a', 'yard_world.js:529', 'ask-the-user-first-please',
                     '设置里填 DeepSeek 的 API key', 'AKIA 是 AWS 密钥的开头'):
            with self.subTest(text=text):
                self.assertEqual(scrub(text), text)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix='leswi-scrub-'))
        self.net = MemoryNet(self.root / 'net')
        self.addCleanup(self.net.close)

    def test_an_original_keeps_only_the_placeholder(self):
        i = self.net.record('user', f'DeepSeek 的密钥是 {DEEPSEEK}，帮我配上')
        stored = self.net.care_original_text(i)
        self.assertNotIn(DEEPSEEK, stored)
        self.assertIn('[已隐藏：API 密钥]', stored)

    def test_a_work_record_keeps_only_the_placeholder(self):
        journal = worklog.Journal(self.net, 'codex', self.root, 1)
        journal.append('工具结果', {'output': f'DEEPSEEK_API_KEY={DEEPSEEK}'}, private=f'读到 {DEEPSEEK}')
        public, private = self.net.db.execute('SELECT public, private FROM work_steps').fetchone()
        self.assertNotIn(DEEPSEEK, public + private)
        self.assertEqual(json.loads(public)['output'], 'DEEPSEEK_API_KEY=[已隐藏：API 密钥]')


class HomeStorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-home-scrub-')
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.home = Home(self.root)
        self.addCleanup(self.home.close)
        self.line = f'请看 {DEEPSEEK}，然后回客厅。'
        self.hidden = '请看 [已隐藏：API 密钥]，然后回客厅。'

    def test_home_masks_events_and_each_pending_write(self):
        self.home.logged('say', 'user', self.line)
        self.home.happened('say', 'claude', self.line, perceivers={'gpt': '听清'})
        self.home.defer('gpt', self.line, gen=1)
        self.home._tell('gpt', 1, '回报', self.line, gen=2)

        with closing(sqlite3.connect(self.root / 'ledger.db')) as db:
            events = [row[0] for row in db.execute('SELECT what FROM events ORDER BY id')]
        with closing(sqlite3.connect(self.root / 'gpt' / 'net.db')) as db:
            pending = db.execute('SELECT text,gen FROM home_pending ORDER BY id').fetchall()
        self.assertTrue(events == [self.hidden, self.hidden], 'Both event writes must mask the key')
        self.assertTrue(pending == [(self.hidden, 0), (self.hidden, 1), (self.hidden, 2)],
                        'Perceived, deferred and directed notices must mask the key')

    def test_home_masks_receipts_and_acknowledges_the_batch(self):
        self.home.wake_event('gpt', 'addressed', {'note': self.line}, self.line, 'receipt', '1', dispatch=False)
        with closing(sqlite3.connect(self.root / 'ledger.db')) as db:
            source, result = db.execute('SELECT source,result FROM wake_events').fetchone()
        self.assertTrue(json.loads(source)['note'] == self.hidden, 'The receipt source must mask the key')
        self.assertTrue(result == self.hidden, 'The receipt result must mask the key')

        net = self.home.net('gpt')
        # A pending message written by an older version must not be copied verbatim into a new batch.
        net.db.execute('INSERT INTO home_pending(at,how,text) VALUES(?,?,?)', (1, '听见', self.line))
        text, batch = self.home.take_pending('gpt', with_batch=True)
        self.assertNotIn(DEEPSEEK, text)
        self.assertIn(self.hidden, text)
        original = self.home.record_input('gpt', text, batch)
        with closing(sqlite3.connect(self.root / 'ledger.db')) as db:
            row = db.execute('SELECT text,input_original FROM wake_deliveries WHERE batch_id=?', (batch,)).fetchone()
            self.assertEqual(row, (text, original))
            self.assertEqual(db.execute('SELECT status FROM wake_events').fetchone(), ('delivered',))
        self.assertEqual(net.care_original_text(original), text)


if __name__ == '__main__':
    unittest.main()
