"""Names the user gives the members (user request 2026-10-28)."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels


class Member:
    def __init__(self, label):
        self.label, self.prompts, self.model = label, [], None

    def send(self, prompt, cancelled=None, **o):
        self.prompts.append(prompt)
        return '好'

    def status(self):
        return True, ''


class NameTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)

    def open(self):
        chat = GroupChat(members={'codex': Member('Codex'), 'claude': Member('Claude'), 'gpt': Member('GPT')}, models=FakeModels(),
                         spaces=Spaces(self.root), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_a_new_name_and_nicknames_call_her_and_the_old_name_still_works(self):
        chat = self.open()
        chat.set_name('claude', '小克', ['cc', '克克'])
        self.assertEqual(chat.label('claude'), '小克')
        for text in ('小克，存档怎么做', 'cc 你看看', '@克克 来一下', 'Claude 你看看'):
            with self.subTest(text=text):
                self.assertEqual(chat.addressed(text), ['claude'])
        self.assertEqual(chat.addressed('accept 这个改动'), [])  # "cc" inside a word is not her
        chat.send('小克，存档怎么做')
        prompt = chat.members['claude'].prompts[-1]
        self.assertIn('我是 小克', prompt)  # version 0.2: what she knows is in her own voice
        self.assertIn('我原来叫 Claude', prompt)  # her older memories say Claude
        self.assertEqual(chat.members['codex'].prompts, [])

    def test_names_stay_and_can_be_given_back(self):
        chat = self.open()
        chat.set_name('codex', '阿码', [])
        again = self.open()
        self.assertEqual(again.label('codex'), '阿码')
        again.set_name('codex', '', [])
        self.assertEqual(again.label('codex'), 'Codex')
        self.assertNotIn('原来叫', again.renamed_note('codex'))

    def test_configured_label_and_alias_both_identify_a_fifth_member(self):
        from memorynet.members import mention_for
        member = Member('星星')
        member.mention = r'nova'
        pattern = mention_for('fifth', member, ['小星'])
        for name in ('星星', 'nova', '小星'):
            with self.subTest(name=name):
                self.assertIsNotNone(pattern.search(name + '，看看'))
        built_in = mention_for('codex', Member('阿码'))
        self.assertIsNotNone(built_in.search('阿码，看看'))
        self.assertIsNotNone(built_in.search('Codex，看看'))

    def test_fifth_member_is_dispatched_by_configured_label(self):
        fifth = Member('星星')
        fifth.mention = r'nova'
        members = {m: Member(m) for m in ('codex', 'claude', 'gpt', 'deepseek')}
        members['fifth'] = fifth
        chat = GroupChat(members=members, models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        self.assertEqual(list(chat.send('星星，看看这个')), ['fifth'])
        self.assertEqual(list(chat.send('nova，看看这个')), ['fifth'])

    def test_she_takes_a_name_given_in_the_chat(self):
        # user decision 2026-10-28: "干脆我叫你小克吧" in the chat, no settings page
        chat = self.open()
        events = []
        chat.on_event = lambda k, d: events.append((k, d))
        claude = chat.members['claude']
        claude.send = lambda prompt, cancelled=None, **o: (claude.prompts.append(prompt),
                                                           '好呀，那以后我就是小克啦。<称呼>{"名字":"小克"}</称呼>')[1]
        result = chat.send('Claude 干脆我叫你小克吧')
        self.assertIn('[称呼]', claude.prompts[-1])  # she is told how
        self.assertEqual(result['claude']['text'], '好呀，那以后我就是小克啦。')  # the block is never shown
        self.assertEqual(chat.label('claude'), '小克')
        self.assertIn('以后 Claude 就叫「小克」了', [d['text'] for k, d in events if k == 'notice'][-1])
        claude.send = lambda prompt, cancelled=None, **o: '外号也行吧。<称呼>{"外号":"cc"}</称呼>'
        chat.send('小克，有时候我叫你 cc')
        self.assertEqual(chat.addressed('cc 在吗'), ['claude'])
        claude.send = lambda prompt, cancelled=None, **o: '哼，那就不叫了。<称呼>{"不用":"cc"}</称呼>'
        chat.send('小克，cc 不好听，算了')
        self.assertEqual(chat.names.get('claude')['nicks'], [])
        # a name another member already has is not taken, and the user is told
        codex = chat.members['codex']
        codex.send = lambda prompt, cancelled=None, **o: '好。<称呼>{"名字":"小克"}</称呼>'
        chat.send('Codex 你也叫小克吧')
        self.assertEqual(chat.label('codex'), 'Codex')
        self.assertIn('没改成', [d['text'] for k, d in events if k == 'notice'][-1])

    def test_clashes_and_too_short_names_are_refused(self):
        chat = self.open()
        with self.assertRaisesRegex(ValueError, '别的成员'):
            chat.set_name('claude', 'GPT', [])
        chat.set_name('gpt', '小G', [])
        with self.assertRaisesRegex(ValueError, '别的成员'):
            chat.set_name('claude', '克克', ['小G'])
        with self.assertRaisesRegex(ValueError, '太短'):
            chat.set_name('claude', '克', [])
        self.assertEqual(chat.label('claude'), 'Claude')  # nothing changed


if __name__ == '__main__':
    unittest.main()
