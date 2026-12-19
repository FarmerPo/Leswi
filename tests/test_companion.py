"""The life net and companions (user decisions 2026-10-27): two nets; work members never see the life net; a
companion only writes the life net and never looks into work nets (refused in code); core persona only
the user edits; her mood kept apart from memories and fading."""
import contextlib
import datetime
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, companion, life_experiences, original_likeness, own, persona_biography, prompt as prompts
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels

CORE = '你温柔、爱开玩笑，先听用户说完。'


def work_state(root):
    """What a read of the work net could have changed there: lit, logged, connected, written."""
    import sqlite3
    db = sqlite3.connect(f"file:{(root / 'container' / 'net.db').as_posix()}?mode=ro", uri=True)
    try:
        state = tuple(db.execute(q).fetchall() for q in ('SELECT * FROM chapter_light ORDER BY chapter', 'SELECT count(*) FROM access_log',
                                                         'SELECT count(*) FROM self_notes', 'SELECT count(*) FROM originals'))
    finally:
        db.close()
    shared = root / 'own-work.db'  # her page and notes shared by the work spaces (own.py, 2026-10-31)
    if not shared.exists():
        return state + (None,)
    db = sqlite3.connect(f"file:{shared.as_posix()}?mode=ro", uri=True)
    try:
        return state + (db.execute('SELECT count(*), (SELECT count(*) FROM identity_pages) FROM self_notes').fetchall(),)
    finally:
        db.close()


class Model:
    """Stands in for the API member whose model the companion borrows."""
    def __init__(self, replies=()):
        self.label, self.model, self.replies, self.prompts = 'DeepSeek', 'deepseek-flash', list(replies), []

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append((prompt, options))
        return self.replies.pop(0) if self.replies else '嗯嗯，我在听。'

    def status(self):
        return True, '已填密钥 · API'


class Worker:
    def __init__(self, name):
        self.label, self.prompts = name, []

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(prompt)
        return '好的，存档用 SQLite。<记忆>[{"种类":"决定","标题":"存档用 SQLite","内容":"不怕写坏"}]</记忆>'

    def status(self):
        return True, '可用'


def write_persona(root, state_on=True):
    folder = pathlib.Path(root) / 'plugins' / 'dafeiyu'
    folder.mkdir(parents=True)
    (folder / 'plugin.json').write_text(json.dumps({'id': 'dafeiyu', 'name': '大肥鱼', 'type': 'persona', 'model': 'deepseek'},
                                                   ensure_ascii=False), encoding='utf-8')
    (folder / 'persona.md').write_text(CORE, encoding='utf-8')
    return folder


class CompanionBase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        # No second message is being typed during these scripted turns.
        self.enterContext(patch('memorynet.companion_rhythm.QUIET_SECONDS', 0))
        self.model, self.codex = Model(), Worker('codex')
        self.persona = write_persona(self.root)
        self.chat = GroupChat(members={'codex': self.codex, 'deepseek': self.model}, models=FakeModels(),
                              spaces=Spaces(self.root), autosave_seconds=3600).start()
        # Keep the scripted replies independent of optional background prompts and pacing.
        for name in ('topics', 'self_life', 'diary', 'typing_typos'):
            self.chat.pulse.features(name, False)
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def turn_on(self):
        self.chat.plugins.set_state('dafeiyu', True)
        self.chat.refresh_companions()
        return self.chat.spaces.single_of('dafeiyu')

    def add_nuomi(self):
        folder = self.root / 'plugins' / 'nuomi'
        folder.mkdir()
        (folder / 'plugin.json').write_text(json.dumps({'id': 'nuomi', 'name': '糯米', 'type': 'persona', 'model': 'deepseek'},
                                                       ensure_ascii=False), encoding='utf-8')
        (folder / 'persona.md').write_text('你喜欢提问。', encoding='utf-8')
        self.chat.plugins.load()
        self.turn_on()
        self.chat.plugins.set_state('nuomi', True)
        self.chat.refresh_companions()


class CompanionTests(CompanionBase):
    def test_no_life_area_until_the_persona_is_approved(self):
        self.assertEqual(self.chat.spaces.lives(), [])
        self.assertEqual(self.chat.companions, {})
        life = self.turn_on()
        self.assertEqual(life['name'], '大肥鱼')
        self.assertEqual(life['members'], ['dafeiyu'])
        self.assertEqual(set(self.chat.members), {'codex', 'deepseek'})  # still in the work space: no companion here
        self.assertNotIn('dafeiyu', self.chat.invited('大肥鱼在吗'))

    def test_in_the_life_area_only_she_talks_as_herself_with_her_mood(self):
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        self.assertEqual(list(self.chat.members), ['dafeiyu'])
        self.model.replies = ['抱抱你，今天辛苦啦。<心情>{"心情":"心疼","强度":0.8,"原因":"用户做游戏做到很累"}</心情>']
        result = self.chat.send('今天做游戏好累啊')
        self.assertEqual(result['dafeiyu']['text'], '抱抱你，今天辛苦啦。')  # the mood block is hidden
        prompt, options = self.model.prompts[-1]
        self.assertIn(CORE, prompt)
        self.assertIn('先听', prompt)
        self.assertNotIn('共事的同事', prompt)  # not the work rules
        # version 0.2 (user 2026-10-31: "醒来就记得"): she remembers, nobody tells her where the record is
        self.assertNotIn('聊过的东西都在这里', prompt)
        self.assertNotIn('[技能]', prompt)
        self.assertNotIn('read', options)  # no project, no files
        self.assertEqual(companion.mood(self.chat.net, 'dafeiyu')['心情'], '心疼')
        self.chat.send('嗯')
        self.assertIn('心疼', self.model.prompts[-1][0])
        for _ in range(8):
            self.chat.net.new_turn()
        self.assertIsNone(companion.mood(self.chat.net, 'dafeiyu'))  # eased back to calm
        with self.assertRaises(ValueError):
            self.chat.set_project(str(self.root))

    def test_companion_receives_the_same_reply_language_guidance_across_language_switches(self):
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        for text in ('聊聊刚才的备份。', 'Could we keep the original?', 'Please reply in English，引用「备份完成」原样。'):
            with self.subTest(text=text):
                self.chat.send(text)
                sent, _ = self.model.prompts[-1]
                self.assertEqual(sent.base.count(prompts.REPLY_LANGUAGE), 1)
                self.assertEqual(sent.user, text)

    def test_what_is_said_in_the_life_net_never_reaches_work(self):
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        self.chat.send('其实我最近有点想放弃这个游戏了')
        self.chat.switch_space('default')
        self.chat.send('Codex 存档怎么做')
        self.assertNotIn('想放弃', self.codex.prompts[-1])
        self.assertNotIn('聊过的东西都在这里', self.codex.prompts[-1])  # version 0.2: work members wake the same way, remembering
        self.assertEqual(self.chat.net.db.execute("SELECT count(*) FROM originals WHERE speaker='user'").fetchone()[0], 1)

    def test_companion_cannot_read_work_memory_and_nothing_there_changes(self):
        self.chat.send('Codex 存档怎么做')
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        # The work side gets a chapter with its bookmark (new architecture 2026-10-31), as the caretaker leaves it
        net = self.chat.net
        rnd = net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
        chapter = net.db.execute("INSERT INTO chapters(title, first_round, last_round, rounds, written, created, updated) "
                                 "VALUES('存档用 SQLite', ?, ?, 1, 1, '', '')", (rnd, rnd)).lastrowid
        net.db.execute('INSERT INTO chapter_rounds VALUES(?,?)', (chapter, rnd))
        net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (chapter, '存档 sqlite'))
        self.chat.net.save()
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        before = work_state(self.root)  # as left when leaving the work space
        self.model.replies = ['<取记忆>{"工作区":["存档"]}</取记忆>', '原来你在弄存档呀，辛苦啦。']
        self.chat.send('今天弄了一天，好烦')
        looked = self.model.prompts[-1][0]
        self.assertIn('这里不能看别的空间', looked)
        self.assertNotIn('存档用 SQLite', looked)
        self.assertEqual(work_state(self.root), before)  # not written, not lit
        # (the life net's links to what she saw were card roads; they went with the card net on 2026-10-31)

    def test_work_members_cannot_look_into_other_spaces(self):
        self.turn_on()
        self.codex.send = lambda prompt, cancelled=None, **o: (self.codex.prompts.append(prompt),
                                                                 '<取记忆>{"工作区":["心事"]}</取记忆>' if len(self.codex.prompts) == 1 else '好')[1]
        self.chat.send('Codex 看看')
        self.assertIn('这里不能看别的空间', self.codex.prompts[-1])

    def test_asked_into_the_work_group_she_chats_only_and_comes_as_herself(self):
        # Roadmap 37 (user decision 2026-11-03): the old way opens up too; she brings her own memory, no gag order.
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        self.chat.send('其实我最近有点想放弃这个游戏了')
        own.save_identity(self.chat.net, 'dafeiyu', '我喜欢雨后在窗边看水珠。', None)
        chapters.add_note(self.chat.net, 'dafeiyu', '一起看雨', '我记得我们约好下雨时一起看窗外。')
        companion.take_mood(self.chat.net, 'dafeiyu', '<心情>{"心情":"有点牵挂","强度":0.8,"原因":"记得一起看雨的约定"}</心情>')
        self.chat.switch_space('default')
        self.assertNotIn('dafeiyu', self.chat.members)  # not unless the user asks
        project = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(project, ignore_errors=True))
        self.chat.set_project(str(project))
        self.chat.set_joins_work('dafeiyu', True)
        self.assertIn('dafeiyu', self.chat.members)
        self.chat.send('Codex、大肥鱼，你们也来看看这个背包方案')
        prompt, options = self.model.prompts[-1]
        self.assertIn(CORE, prompt)  # still herself
        self.assertNotIn('一句都不要提', prompt)
        self.assertIn('你还是你', prompt)
        self.assertIn('想放弃', prompt)  # what was said in the life area comes with her
        self.assertIn('[你现在的心情]', prompt)
        for private in ('我喜欢雨后在窗边看水珠', '我记得我们约好下雨时一起看窗外', '有点牵挂', '想放弃'):
            self.assertIn(private, prompt)
            self.assertNotIn(private, self.codex.prompts[-1])  # her unsaid memories are not another member's prompt
        self.assertEqual(chapters.identity(self.chat.net, 'dafeiyu'), '')  # her page was not copied into the work net
        self.assertEqual(chapters.own_notes(self.chat.net, 'dafeiyu'), [])
        self.assertNotIn('read', options)  # chat only: no project, no files
        self.assertEqual(self.chat.change_plan('大肥鱼 开始制作', ['dafeiyu'])['able'], [])  # never the one changing the project
        self.chat.set_joins_work('dafeiyu', False)
        self.assertNotIn('dafeiyu', self.chat.members)

    def test_what_she_said_and_heard_in_the_work_group_is_kept_at_home(self):
        # User 2026-11-03: "经历过的事，在场的人都要记得", as on a visit (session 在工作群 in her life net).
        from memorynet.groupchat import AT_WORK
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        self.model.replies = ['背包分两格就好。<我是谁>我也会帮着出主意。</我是谁>'
                              '<心情>{"心情":"开心","强度":0.6,"原因":"被请来一起想"}</心情>'
                              '<记忆>[{"种类":"自己","标题":"第一次进工作群","内容":"我帮着想了背包方案"}]</记忆>']
        self.chat.send('Codex、大肥鱼，你们也来看看这个背包方案')
        work = self.chat.net.db.execute('SELECT count(*) FROM originals').fetchone()[0]
        self.chat.switch_space(life['id'])
        rows = self.chat.net.db.execute('SELECT id, speaker, member, session FROM originals ORDER BY id').fetchall()
        kept = [(r['speaker'], r['member'], self.chat.net.care_original_text(r['id'])) for r in rows if r['session'] == AT_WORK]
        self.assertIn(('user', '', 'Codex、大肥鱼，你们也来看看这个背包方案'), kept)
        self.assertTrue(any(m == 'codex' and '存档用 SQLite' in t for s, m, t in kept))  # what she heard
        self.assertIn(('ai', 'dafeiyu', '背包分两格就好。'), kept)  # what she said, word for word
        self.assertEqual(kept[0][0], 'user')  # the user's line first, as it was said
        self.assertEqual(chapters.identity(self.chat.net, 'dafeiyu'), '')  # one reply cannot update her identity
        self.assertEqual(companion.mood(self.chat.net, 'dafeiyu')['心情'], '开心')
        notes = chapters.own_notes(self.chat.net, 'dafeiyu')
        self.assertEqual([n['title'] for n in notes], ['第一次进工作群'])
        self.chat.switch_space('default')
        self.assertEqual(self.chat.net.db.execute('SELECT count(*) FROM originals').fetchone()[0], work)  # nothing written back
        self.assertEqual(chapters.identity(self.chat.net, 'dafeiyu'), '')
        self.assertEqual(chapters.own_notes(self.chat.net, 'dafeiyu'), [])
        self.chat.set_joins_work('dafeiyu', False)
        self.chat.send('Codex 存档怎么做')  # she has left the work group: not hers to keep
        self.chat.switch_space(life['id'])
        self.assertEqual(sum(1 for r in self.chat.net.db.execute('SELECT session FROM originals') if r[0] == AT_WORK), len(kept))

    def test_her_answer_that_waited_while_she_was_busy_is_kept_at_home_once(self):
        # Codex review 2026-11-22: the queued answer ran past _guest_keep, so her reply and notes never went home;
        # the user's line was kept when it was said and stays one copy.
        import time
        from memorynet.groupchat import AT_WORK
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        self.model.replies = ['那就先排背包。<记忆>[{"种类":"自己","标题":"排着的话","内容":"忙完回了背包的事"}]</记忆>']
        first = self.chat.net.record('user', '先忙别的', lane='')
        entry = self.chat.busy['dafeiyu'] = {'since': first, 'task': '先忙别的', 'started': 0}
        self.chat.send('大肥鱼 背包先做哪一格')
        self.assertEqual(len(self.chat.lane_waiting('dafeiyu')), 1)
        self.chat._free('dafeiyu', entry)
        deadline = time.monotonic() + 10
        while (self.chat.busy_members() or self.chat.lane_waiting('dafeiyu') or self.chat.space_holds) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.chat.switch_space(life['id'])
        rows = self.chat.net.db.execute('SELECT id, speaker, member, session FROM originals ORDER BY id').fetchall()
        kept = [(r['speaker'], r['member'], self.chat.net.care_original_text(r['id'])) for r in rows if r['session'] == AT_WORK]
        self.assertEqual(kept.count(('user', '', '大肥鱼 背包先做哪一格')), 1)
        self.assertIn(('ai', 'dafeiyu', '那就先排背包。'), kept)
        self.assertEqual([n['title'] for n in chapters.own_notes(self.chat.net, 'dafeiyu')], ['排着的话'])

    def test_no_space_switch_between_her_queued_answer_and_keeping_it(self):
        # Codex's second review 2026-11-22: she is freed before her words are kept at home; a switch in between read
        # the kept ids from the other space. The switch waits until they are kept.
        import time
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        self.model.replies = ['那就先排背包。']
        first = self.chat.net.record('user', '先忙别的', lane='')
        entry = self.chat.busy['dafeiyu'] = {'since': first, 'task': '先忙别的', 'started': 0}
        self.chat.send('大肥鱼 背包先做哪一格')
        keep, tried = self.chat._guest_keep, []

        def switch_first(*args, **kwargs):
            try:
                self.chat.switch_space(life['id'])
                tried.append('switched')
            except RuntimeError:
                tried.append('refused')
            return keep(*args, **kwargs)
        self.chat._guest_keep = switch_first
        self.chat._free('dafeiyu', entry)
        deadline = time.time() + 10
        while not tried and time.time() < deadline:
            time.sleep(0.05)
        while self.chat.busy_members() and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(tried, ['refused'])
        del self.chat._guest_keep
        while self.chat.space_holds and time.time() < deadline:
            time.sleep(0.05)
        self.chat.switch_space(life['id'])  # once kept, the switch goes through

    def test_no_space_switch_when_no_one_answers_and_the_busy_one_is_freed(self):
        # Codex's third review 2026-11-22: with no one to answer now, the user's line was kept outside the hold; the busy
        # one freed just then let the space switch first.
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        first = self.chat.net.record('user', '先忙别的', lane='')
        self.chat.busy['dafeiyu'] = {'since': first, 'task': '先忙别的', 'started': 0}
        keep, tried = self.chat._guest_keep, []

        def freed_then_switch(*args, **kwargs):
            self.chat.busy.pop('dafeiyu', None)
            try:
                self.chat.switch_space(life['id'])
                tried.append('switched')
            except RuntimeError:
                tried.append('refused')
            return keep(*args, **kwargs)
        self.chat._guest_keep = freed_then_switch
        self.chat.send('大肥鱼 背包先做哪一格')
        self.assertEqual(tried, ['refused'])
        del self.chat._guest_keep
        self.chat.lane_waiting('dafeiyu').clear()

    def test_present_without_being_called_keeps_the_round_and_image_bytes(self):
        from memorynet.attachments import Attachment
        from memorynet.groupchat import AT_WORK
        from test_attachments import PNG
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        before = len(self.model.prompts)
        result = self.chat.send('@Codex 看看这张图', attachments=[Attachment('图.png', PNG, 'png')])
        self.assertEqual(set(result), {'codex'})
        self.assertEqual(len(self.model.prompts), before)  # no extra model call just to remember
        self.chat.switch_space(life['id'])
        rows = self.chat.net.db.execute('SELECT id, speaker, member FROM originals WHERE session=? ORDER BY id',
                                        (AT_WORK,)).fetchall()
        self.assertEqual([(r['speaker'], r['member']) for r in rows], [('user', ''), ('ai', 'codex')])
        self.assertIn('@Codex 看看这张图', self.chat.net.care_original_text(rows[0]['id']))
        self.assertEqual(self.chat.read_file(rows[0]['id'], 1), ('图.png', PNG))
        # The life net owns an encrypted copy, independent of the work space's attachment file.
        self.chat.switch_space('default')
        for path in (self.chat.net.folder / 'attachments').glob('*.mna'):
            path.unlink()
        self.chat.switch_space(life['id'])
        self.assertEqual(self.chat.read_file(rows[0]['id'], 1), ('图.png', PNG))

    def test_present_but_busy_keeps_a_round_with_no_answer(self):
        from memorynet.groupchat import AT_WORK
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        self.chat.busy['dafeiyu'] = {'task': '还在想上一句'}
        try:
            self.assertEqual(self.chat.send('@大肥鱼 先把这句话留着'), {})
        finally:
            self.chat.busy.pop('dafeiyu', None)
        self.chat.switch_space(life['id'])
        rows = self.chat.net.db.execute('SELECT id FROM originals WHERE session=?', (AT_WORK,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.chat.net.care_original_text(rows[0]['id']), '@大肥鱼 先把这句话留着')

    def test_present_at_round_start_keeps_images_before_the_live_event(self):
        from memorynet.attachments import Attachment
        from test_attachments import PNG
        life = self.chat.room(self.turn_on()['id'])
        self.addCleanup(lambda: (life.caretaker.stop(save=False), life.net.db.close()))
        self.chat.set_joins_work('dafeiyu', True)
        seen = []
        def event(kind, data):
            if kind == 'user':
                seen.append((data['files'], life.read_file(data['id'], 1)))
        life.on_event = event
        def answer(prompt, cancelled=None, **options):
            self.chat.set_joins_work('dafeiyu', False)  # leaving halfway does not erase what she was present for
            return '图收到了。'
        self.codex.send = answer
        self.chat.send('@Codex 看图', attachments=[Attachment('图.png', PNG, 'png')])
        self.assertEqual(seen, [(['图.png'], ('图.png', PNG))])

    def test_present_remembers_plugin_drawing_rounds_too(self):
        from memorynet.groupchat import AT_WORK
        from test_plugins import write_plugin
        life = self.turn_on()
        self.chat.set_joins_work('dafeiyu', True)
        write_plugin(self.root, 'fake', {'name': '假画师', 'type': 'capability', 'capability': 'draw'})
        self.chat.plugins.load()
        self.chat.plugins.set_state('fake', True)
        result = self.chat.send('画一只猫', way=('draw', ['plugin:fake']))
        self.assertIn('id', result['plugin:fake'])
        self.chat.switch_space(life['id'])
        rows = self.chat.net.db.execute('SELECT speaker, member FROM originals WHERE session=? ORDER BY id',
                                        (AT_WORK,)).fetchall()
        self.assertEqual([tuple(r) for r in rows], [('user', ''), ('ai', 'plugin:fake')])

    def test_the_users_words_are_where_she_started_and_her_own_page_counts(self):
        # User decision 2026-10-31: she changes herself; what the user wrote is her starting point.
        self.turn_on()
        persona = self.chat.companions['dafeiyu'].persona
        persona.save_core('你安静、温柔。')
        frame = companion.frame(persona, '')
        self.assertIn('你安静、温柔。', frame)
        self.assertIn('用户最开始写下的你', frame)
        self.assertIn('以你写的为准', frame)
        self.assertNotIn('只有用户在设置里才能改', frame)
        with self.assertRaises(ValueError):
            persona.save_core('   ')

    def test_companions_chat_takes_turns_and_keeps_only_their_words(self):
        folder = self.root / 'plugins' / 'nuomi'
        folder.mkdir()
        (folder / 'plugin.json').write_text(json.dumps({'id': 'nuomi', 'name': '糯米', 'type': 'persona', 'model': 'deepseek'},
                                                       ensure_ascii=False), encoding='utf-8')
        (folder / 'persona.md').write_text('你喜欢提问。', encoding='utf-8')
        self.chat.plugins.load()
        self.turn_on()
        self.chat.plugins.set_state('nuomi', True)
        self.chat.refresh_companions()
        group = self.chat.spaces.create('试聊', 'life', life='group', members=['nuomi', 'dafeiyu'])
        self.chat.switch_space(group['id'])
        self.model.replies = ['第一句', '第二句', '第三句<记忆>[{"种类":"事实","标题":"猜测","内容":"猜测"}]</记忆>']
        with patch('memorynet.groupchat.random.randint', return_value=3) as draw:
            result = self.chat.companions_chat(['nuomi', 'dafeiyu'], space_id=group['id'], now=10000)
        draw.assert_called_once_with(3, 10)
        self.assertEqual([r['member'] for r in result], ['nuomi', 'dafeiyu', 'nuomi'])
        self.assertIn('糯米：第一句', self.model.prompts[1][0])
        self.assertIn('大肥鱼：第二句', self.model.prompts[2][0])
        self.assertIn('最后一条', self.model.prompts[2][0])
        self.assertTrue(all('read' not in options for _, options in self.model.prompts))
        self.assertEqual(self.chat.net.db.execute("SELECT count(*) FROM originals WHERE speaker='user'").fetchone()[0], 0)
        self.assertEqual(self.chat.net.db.execute('SELECT count(*) FROM self_notes').fetchone()[0], 0)  # 只聊天，不提交记忆
        self.assertFalse(self.chat.busy_members())
        self.model.prompts.clear()
        with patch('memorynet.groupchat.random.randint', return_value=10):
            result = self.chat.companions_chat(['dafeiyu', 'nuomi'], space_id=group['id'], now=13700)
        self.assertEqual(len(result), 10)
        self.assertIn('快结束', self.model.prompts[-2][0])
        self.assertIn('最后一条', self.model.prompts[-1][0])
        self.assertFalse(self.chat.busy_members())

        def fail(prompt, cancelled=None, **options):
            raise RuntimeError('调用失败')
        self.model.send = fail
        self.assertEqual(self.chat.companions_chat(['nuomi', 'dafeiyu'], space_id=group['id'], now=100000), [])
        self.assertFalse(self.chat.busy_members())

    def test_peer_chat_stops_when_user_interrupts(self):
        import threading
        folder = self.root / 'plugins' / 'nuomi'
        folder.mkdir()
        (folder / 'plugin.json').write_text(json.dumps({'id': 'nuomi', 'name': '糯米', 'type': 'persona', 'model': 'deepseek'},
                                                       ensure_ascii=False), encoding='utf-8')
        (folder / 'persona.md').write_text('你好。', encoding='utf-8')
        self.chat.plugins.load()
        self.turn_on()
        self.chat.plugins.set_state('nuomi', True)
        self.chat.refresh_companions()
        group = self.chat.spaces.create('试聊', 'life', life='group', members=['nuomi', 'dafeiyu'])
        self.chat.switch_space(group['id'])
        started, release = threading.Event(), threading.Event()
        def reply(prompt, cancelled=None, **options):
            started.set()
            release.wait(5)
            return '迟到的回复'
        self.model.send = reply
        results = []
        thread = threading.Thread(target=lambda: results.extend(self.chat.companions_chat(['nuomi', 'dafeiyu'], space_id=group['id'], now=10000)))
        thread.start()
        self.assertTrue(started.wait(5))
        self.chat.send('我插一句', targets=['nuomi'])
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [])
        self.assertEqual(self.chat.net.db.execute("SELECT count(*) FROM originals WHERE speaker='ai' AND session='peer'").fetchone()[0], 0)
        # what was said to her waits and is answered once the peer chat stopped (2026-11-22: no look back after work)
        import time
        deadline = time.time() + 10
        while (self.chat.busy_members() or self.chat.lane_waiting('nuomi')) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.chat.busy_members(), {})
        rows = self.chat.net.db.execute("SELECT member, session FROM originals WHERE speaker='ai'").fetchall()
        self.assertEqual([r['member'] for r in rows], ['nuomi'])
        self.assertNotEqual(rows[0]['session'], 'peer')

    def test_in_the_life_area_they_answer_in_turn_and_can_pick_up_each_other(self):
        """User decision 2026-10-28: with two companions in the life area, the second sees what the first just said."""
        self.add_nuomi()
        group = self.chat.spaces.create('试聊', 'life', life='group', members=['nuomi', 'dafeiyu'])
        self.chat.switch_space(group['id'])
        in_order = lambda members, k: sorted(members, key=lambda m: m != 'nuomi')  # 糯米 first
        self.model.replies = ['大肥鱼，你平时除了拍水还喜欢干什么？', '晒太阳！还有偷吃你的小鱼干。']
        with patch('memorynet.groupchat.random.sample', side_effect=in_order):
            result = self.chat.send('大家好', targets=['nuomi', 'dafeiyu'])
        self.assertEqual(result['dafeiyu']['text'], '晒太阳！还有偷吃你的小鱼干。')
        first, second = self.model.prompts[0][0], self.model.prompts[1][0]
        self.assertIn('我是 糯米', first)  # version 0.2: what she knows is in her own voice
        self.assertNotIn('已经有人回了', first)
        self.assertIn('我是 大肥鱼', second)
        self.assertIn('已经有人回了', second)
        self.assertIn('糯米：大肥鱼，你平时除了拍水还喜欢干什么？', second)

        # The first one failing or saying nothing out loud: the second just answers the user, nothing empty passed on
        for first_turn in ('fail', '<心情>{"心情":"开心","强度":0.5}</心情>'):
            self.model.prompts.clear()
            replies = [first_turn, '我在呢。']

            def send(prompt, cancelled=None, **options):
                self.model.prompts.append((prompt, options))
                reply = replies.pop(0)
                if reply == 'fail':
                    raise RuntimeError('调用失败')
                return reply
            self.model.send = send
            with patch('memorynet.groupchat.random.sample', side_effect=in_order):
                result = self.chat.send('在吗', targets=['nuomi', 'dafeiyu'])
            self.assertEqual(result['dafeiyu']['text'], '我在呢。')
            self.assertIn('我是 大肥鱼', self.model.prompts[-1][0])
            self.assertNotIn('已经有人回了', self.model.prompts[-1][0])


class VisitCardTests(unittest.TestCase):
    def test_only_explicit_card_fields_are_returned_and_require_review(self):
        reply = ('私下聊天原文和记忆不应被带走。<来访请求>'
                 '{"需求":" 做一个表情包 ","找谁":"Codex","完成标准":"交付图片"}'
                 '</来访请求>卡片外的另一段私事')
        self.assertEqual(companion.parse_visit_card(reply, 0),
                         {'需求': '做一个表情包', '找谁': 'Codex', '完成标准': '交付图片', '需要隐私确认': True})
        # A private detail inside a card cannot be detected reliably: every candidate needs approval.
        private = '<来访请求>{"需求":"用户的私事","找谁":"Codex","完成标准":"完成"}</来访请求>'
        self.assertTrue(companion.parse_visit_card(private, 0)['需要隐私确认'])

    def test_invalid_cards_and_daily_limit_fail_closed(self):
        card = '<来访请求>{"需求":"插件","找谁":"GPT","完成标准":"交付"}</来访请求>'
        self.assertIsNotNone(companion.parse_visit_card(card, 2))
        for used in (3, 4, -1, True, None):
            self.assertIsNone(companion.parse_visit_card(card, used))
        for reply in ('没有请求', '`' + card + '`', card + card,
                      '<来访请求>{"需求":"插件","找谁":"GPT"}</来访请求>',
                      '<来访请求>{"需求":"x","需求":"y","找谁":"GPT","完成标准":"完成"}</来访请求>',
                      '<来访请求>{"需求":"x","找谁":"GPT","完成标准":"完成","聊天原文":"私事"}</来访请求>',
                      '<来访请求>{"需求":"x","找谁":[],"完成标准":"完成"}</来访请求>',
                      '<来访请求>{"需求":"' + 'x' * 301 + '","找谁":"GPT","完成标准":"完成"}</来访请求>',
                      '<来访请求>{坏}</来访请求>'):
            self.assertIsNone(companion.parse_visit_card(reply, 0), reply)

    def test_her_line_says_the_user_sees_it_first_and_how_many_are_left(self):
        line = companion.visit_how(2)
        self.assertIn('<来访请求>', line)
        self.assertIn('点了确定才送过去', line)
        self.assertIn('今天还能递 2 张', line)
        self.assertNotIn('<来访请求>', companion.visit_how(0))  # used up: no way to write one today
        self.assertIn('用完', companion.visit_how(0))

    def test_her_line_says_she_goes_over_as_herself(self):
        # user decision 2026-11-02 21:53: she goes as the whole of herself; the old line promised nothing would cross
        line = companion.visit_how(2)
        self.assertIn('你本人也会去工作群串个门', line)
        self.assertIn('由你自己判断', line)
        self.assertNotIn('不会带过去', line)
        self.assertNotIn('别写用户的私事', line)


class PulseTests(unittest.TestCase):
    """When she reaches out by herself (user decision 2026-10-27): long work, a run of trouble, past midnight, missing
    the user; never twice before the user has come by, at most every 1.5 hours and six a day."""
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.pulse = companion.Pulse(pathlib.Path(t.name) / 'companion.json')

    def work(self, start, minutes, every=10):
        for m in range(0, minutes + 1, every):
            self.pulse.note('work', start + m * 60)

    def test_new_defaults_keep_saved_settings_and_only_record_the_switch_clicked(self):
        defaults = self.pulse.features()
        for name in ('topics', 'self_life', 'diary'):
            self.assertTrue(defaults[name], name)
        self.assertNotIn('new_friends', defaults)  # gone 2026-12-03 with the day review
        for name in ('instant_reply', 'typing_typos', 'online_material'):
            self.assertFalse(defaults[name], name)
        saved = dict(defaults, topics=False, self_life=False, instant_reply=True, typing_typos=True)
        self.pulse.file.write_text(json.dumps({'v': 2, 'features': saved}), encoding='utf-8')
        self.assertEqual(companion.Pulse(self.pulse.file).features(), saved)
        self.pulse.features('diary', False)
        self.assertEqual(json.loads(self.pulse.file.read_text(encoding='utf-8'))['features'], {'diary': False})
        self.assertEqual(companion.Pulse(self.pulse.file).features(), dict(defaults, diary=False))

    def test_a_long_stretch_of_work_then_she_waits_to_be_seen(self):
        self.work(0, 120)
        self.assertIsNone(self.pulse.due(120 * 60, 15, chat='sample'))
        self.work(130 * 60, 30)
        self.assertEqual(self.pulse.due(160 * 60, 15, chat='sample')[0], 'long')
        self.pulse.sent('long', 160 * 60, chat='sample')
        self.work(170 * 60, 200)
        self.assertIsNone(self.pulse.due(370 * 60, 15, chat='sample'))  # unread: she waits for the user to come by
        self.pulse.note('life', 371 * 60, chat='sample')
        self.assertIsNone(self.pulse.due(372 * 60, 15, chat='sample'))  # the same stretch is not nagged about twice

    def test_trouble_late_night_and_missing_the_user(self):
        for i in range(3):
            self.pulse.note('upset', 1000 + i)
        self.pulse.note('work', 1003)
        self.assertEqual(self.pulse.due(1004, 15, chat='sample')[0], 'upset')
        fresh = companion.Pulse(self.pulse.file.with_name('b.json'))
        fresh.note('work', 5000)
        self.assertEqual(fresh.due(5001, 1, chat='sample')[0], 'late')
        fresh.reach({'quiet': True})
        self.assertIsNone(fresh.due(5001, 1, chat='sample'))
        fresh.reach({'quiet': False})
        self.assertEqual(fresh.due(5001, 1, chat='sample')[0], 'late')
        self.assertEqual(fresh.due(5001, 15, chat='sample'), None)
        fresh.chat('sample')['since'] = 5001 - 40 * 3600
        self.assertEqual(fresh.due(5001, 15, chat='sample')[0], 'miss')

    def test_never_more_than_six_a_day_or_closer_than_ninety_minutes(self):
        day = 0
        for i in range(6):
            self.pulse.sent('long', day + i * 2 * 3600, chat='sample')
            self.pulse.note('life', day + i * 2 * 3600 + 1, chat='sample')
        for i in range(3):
            self.pulse.note('upset', 13 * 3600 + i)
        self.assertIsNone(self.pulse.due(13 * 3600 + 10, 15, chat='sample'))

    def test_unread_global_gap_and_group_limits_are_independent(self):
        now, group, single = 1000, 'group', 'single'
        pulse = self.pulse
        pulse.reach({'quiet': False})
        with self.assertRaises(ValueError):
            pulse.note('life', now)
        pulse.note('work', now)
        self.assertEqual(pulse.due(now, 1, chat=group, group=True)[0], 'late')
        pulse.sent('late', now, chat=group)
        pulse.note('work', now + companion.ANY_GAP - 1)
        self.assertIsNone(pulse.due(now + companion.ANY_GAP - 1, 1, chat=single))
        self.assertEqual(pulse.due(now + companion.ANY_GAP, 1, chat=single)[0], 'late')
        self.assertEqual((pulse.unread(group), pulse.unread(single), pulse.unread()), (1, 0, 1))
        pulse.note('life', now + companion.ANY_GAP, chat=group)
        next_ping = now + companion.PING_GAP
        for t in range(next_ping - 3, next_ping):
            pulse.note('upset', t)
        self.assertIsNone(pulse.due(next_ping - 1, 15, chat=group, group=True))
        self.assertEqual(pulse.due(next_ping, 15, chat=group, group=True)[0], 'upset')
        pulse.sent('upset', next_ping, seen=True, chat=group)
        later = now + 9 * 3600
        pulse.note('work', later)
        self.assertIsNone(pulse.due(later, 1, chat=group, group=True))
        self.assertEqual(pulse.due(later, 1, chat=single)[0], 'late')
        self.assertTrue(pulse.segment(now, chat=group))
        self.assertFalse(pulse.segment(now + companion.SEGMENT_GAP - 1, chat=group))
        self.assertTrue(pulse.segment(now + companion.SEGMENT_GAP, chat=group))
        self.assertFalse(pulse.segment(later, chat=group))
        self.assertTrue(pulse.segment(later, chat='another-group'))

    def test_idle_timing_frequency_quiet_and_cooldowns(self):
        pulse, start = self.pulse, 10000
        pulse.note('said', start, chat='single')
        self.assertIsNone(pulse.due(start + 6 * 3600 - 1, 12, chat='single'))
        self.assertEqual(pulse.due(start + 6 * 3600, 12, chat='single')[0], 'idle')
        self.assertEqual(pulse.due(start + 6 * 3600, 23, chat='single')[0], 'idle')
        pulse.reach({'quiet': True})
        for hour in (23, 0, 7):
            self.assertIsNone(pulse.due(start + 6 * 3600, hour, chat='single'))
        self.assertEqual(pulse.due(start + 6 * 3600, 8, chat='single')[0], 'idle')
        pulse.reach({'frequency': 'more'})
        self.assertEqual(pulse.due(start + 3 * 3600, 12, chat='single')[0], 'idle')
        pulse.note('life', start + 3600, chat='single')
        self.assertEqual(pulse.due(start + 3 * 3600, 12, chat='single')[0], 'idle')
        pulse.note('said', start + 3600, chat='single')
        self.assertIsNone(pulse.due(start + 3 * 3600, 12, chat='single'))
        self.assertIsNone(pulse.due(start + 10 * 3600, 12, chat='different'))
        pulse.reach({'frequency': 'less'})
        pulse.sent('idle', start, seen=True, chat='group')
        pulse.note('said', start, chat='group')
        self.assertIsNone(pulse.due(start + 12 * 3600, 12, chat='group', group=True))
        reopened = companion.Pulse(pulse.file)
        self.assertEqual(reopened.reach(), {'frequency': 'less', 'quiet': True})
        self.assertEqual(reopened.due(start + 14 * 3600, 12, chat='single')[0], 'idle')
        self.assertIsNone(reopened.due(start + 14 * 3600, 23, chat='single'))

    def test_topics_are_used_once_per_chat_and_refilled_from_what_she_saw(self):
        # 12-03: a refill reads her browse finds, no model call, so an empty one costs nothing and is not capped
        pulse, now = self.pulse, 10000
        answers = iter([['甲一', '甲二'], ['乙一'], [], ['刚刷到的']])
        def fill():
            return next(answers)
        pulse.features('topics', False)
        self.assertEqual(pulse.take_topic('one', 'fish', now, fill), '')
        pulse.features('topics', True)
        self.assertEqual(pulse.take_topic('one', 'fish', now, fill), '甲一')
        self.assertEqual(pulse.take_topic('two', 'fish', now, fill), '乙一')
        self.assertEqual(pulse.take_topic('one', 'fish', now, fill), '甲二')
        self.assertEqual(pulse.take_topic('one', 'fish', now, fill), '')
        self.assertEqual(pulse.take_topic('one', 'fish', now, fill), '刚刷到的')


class ReachingOutTests(CompanionBase):
    @property
    def chat_id(self):
        return self.chat.spaces.single_of('dafeiyu')['id']

    def test_from_a_work_space_her_message_lands_in_the_life_net(self):
        events = []
        self.chat.on_event = lambda k, d: events.append((k, d))
        self.turn_on()
        self.model.replies = ['喂，你都忙了三个小时了，起来走两步！<心情>{"心情":"担心","强度":0.6,"原因":"用户太久没休息"}</心情>']
        self.chat.net.save()
        before = work_state(self.root)
        self.chat.companion_say('dafeiyu', companion.REASONS['long'].format(hours=3), 'long', space_id=self.chat_id)
        ping = [d for k, d in events if k == 'companion_ping'][0]
        self.assertEqual((ping['label'], ping['unread']), ('大肥鱼', 1))
        self.assertNotIn('心情', ping['text'])
        self.assertIn('都由你自己决定', self.model.prompts[-1][0])
        self.assertEqual(work_state(self.root), before)  # the work space is not touched
        self.assertEqual(self.chat.pulse.unread(), 1)
        self.chat.switch_space(self.chat.spaces.single_of('dafeiyu')['id'])
        said = [self.chat.net.care_original_text(r[0]) for r in self.chat.net.db.execute("SELECT id FROM originals WHERE session='proactive'")]
        self.assertEqual(said, ['喂，你都忙了三个小时了，起来走两步！'])
        self.assertEqual(self.chat.pulse.unread(), 0)  # seen
        self.assertEqual(companion.mood(self.chat.net, 'dafeiyu')['心情'], '担心')

    def test_from_a_work_space_her_notes_are_kept_without_overwriting_identity(self):
        # Found 2026-10-31: with the user in a work space, her own notes in a message she sent by herself were dropped.
        self.turn_on()
        self.model.replies = ['休息一下吧<记忆>[{"种类":"自己","标题":"他忙起来会忘了吃饭","内容":"下次早点提醒"}]</记忆>'
                              '<我是谁>我是大肥鱼，会盯着他休息</我是谁>']
        self.chat.net.save()
        before = work_state(self.root)
        self.chat.companion_say('dafeiyu', companion.REASONS['long'].format(hours=3), 'long', space_id=self.chat_id)
        self.assertEqual(work_state(self.root), before)  # nothing of it reaches work
        self.chat.switch_space(self.chat.spaces.single_of('dafeiyu')['id'])
        self.assertEqual([r['title'] for r in chapters.own_notes(self.chat.net, 'dafeiyu', 5)], ['他忙起来会忘了吃饭'])
        self.assertEqual(chapters.identity(self.chat.net, 'dafeiyu'), '')

    def test_silence_is_private_saved_and_does_not_count_as_a_message(self):
        events = []
        self.chat.on_event = lambda k, d: events.append((k, d))
        self.turn_on()
        self.chat.pulse.reach({'quiet': False})
        self.chat.pulse.note('work', 10000)
        self.model.replies = ['<不说>{"为什么":"现在让他安静一会"}</不说><心情>{"心情":"担心","强度":0.7}</心情>']
        self.assertEqual(self.chat.companion_tick(now=10001, local_hour=1), 'late')
        self.assertEqual(self.chat.pulse.unread(), 0)
        self.assertEqual(self.chat.pulse.chat(self.chat_id).get('pings', []), [])
        self.assertEqual(self.chat.pulse.chat(self.chat_id)['thoughts']['dafeiyu'][0]['reason'], '现在让他安静一会')
        self.assertEqual(companion.Pulse(self.chat.pulse.file).chat(self.chat_id)['thoughts'], self.chat.pulse.chat(self.chat_id)['thoughts'])
        self.assertFalse(any(k in ('reply', 'companion_ping') for k, _ in events))
        self.assertIsNone(self.chat.pulse.due(10002, 1, chat=self.chat_id))
        prompt = self.model.prompts[-1][0]
        self.assertIn('工作区上次活动距今', prompt)
        self.assertIn(companion.REASONS['late'], prompt)  # the chance, as a fact
        self.assertIn('你之前还没有主动找过用户', prompt)
        self.chat.switch_space(self.chat.spaces.single_of('dafeiyu')['id'])
        self.assertEqual(self.chat.net.db.execute("SELECT count(*) FROM originals WHERE session='proactive'").fetchone()[0], 0)
        self.assertEqual(companion.mood(self.chat.net, 'dafeiyu')['心情'], '担心')

    def test_seen_message_still_counts_and_silence_keeps_only_recent_twenty(self):
        self.turn_on()
        self.chat.switch_space(self.chat.spaces.single_of('dafeiyu')['id'])
        self.chat.viewed = lambda: True
        self.model.replies = ['你好']
        self.chat.companion_say('dafeiyu', '本地时间 1 点', 'late', 10000, space_id=self.chat_id)
        self.assertEqual(self.chat.pulse.unread(), 0)
        self.assertEqual(self.chat.pulse.chat(self.chat_id).get('pings', [])[-1], [10000, 'late'])
        self.chat.pulse.note('work', 10001)
        self.assertIsNone(self.chat.pulse.due(10002, 1, chat=self.chat_id))
        for i in range(25):
            self.chat.pulse.silent('dafeiyu', str(i), 20000 + i, chat=self.chat_id)
        self.assertEqual(len(self.chat.pulse.chat(self.chat_id)['thoughts']['dafeiyu']), 20)
        self.assertEqual(self.chat.pulse.chat(self.chat_id)['thoughts']['dafeiyu'][0]['reason'], '5')

    def test_the_prompt_gives_facts_not_conclusions(self):
        """User decision 2026-10-28: whether she misses the user or worries is hers to make of the facts."""
        for text in companion.REASONS.values():
            for conclusion in ('想用户', '可能有点烦', '一直没歇', '不太顺'):
                self.assertNotIn(conclusion, text)
        pulse = self.chat.pulse
        prompt = pulse.ping_prompt('dafeiyu', '现在是中午', 1000, chat='sample')
        self.assertIn('只发一张表情', prompt)
        self.assertIn('<不说>', prompt)
        pulse.features('stickers', False)
        prompt = pulse.ping_prompt('dafeiyu', '现在是中午', 1000, chat='sample')
        self.assertNotIn('<表情>', prompt)
        self.assertIn('<不说>', prompt)

    def test_only_a_sticker_still_reaches_out_and_counts(self):
        events = []
        self.chat.on_event = lambda k, d: events.append((k, d))
        self.turn_on()
        self.chat.sticker_book('dafeiyu').add('戳戳', b'\x89PNG poke')
        self.model.replies = ['<表情>戳戳</表情>']
        self.chat.companion_say('dafeiyu', companion.REASONS['miss'].format(days=2), 'miss', 10000, space_id=self.chat_id)
        ping = [d for k, d in events if k == 'companion_ping'][0]
        self.assertTrue(ping['sticker'])
        self.assertEqual(self.chat.pulse.unread(), 1)
        self.assertEqual(self.chat.pulse.chat(self.chat_id).get('pings', [])[-1], [10000, 'miss'])
        self.assertEqual(self.chat.pulse.chat(self.chat_id)['last_ping']['kind'], '表情')
        self.chat.pulse.note('work', 20000)
        self.assertIsNone(self.chat.pulse.due(20001, 15, chat=self.chat_id))  # one at a time: she waits for the user to come by

    def test_she_learns_how_the_user_took_her_last_message(self):
        self.turn_on()
        self.model.replies = ['忙完了吗？']
        self.chat.companion_say('dafeiyu', companion.REASONS['long'].format(hours=3), 'long', 10000, space_id=self.chat_id)
        self.assertIn('用户还没打开看', self.chat.pulse.reaction(10100, chat=self.chat_id))
        self.chat.pulse.note('life', 10000 + 2 * 3600, chat=self.chat_id)  # opened two hours later, said nothing
        self.assertIn('隔了 2.0 小时才打开看到', self.chat.pulse.reaction(20000, chat=self.chat_id))
        self.assertIn('看到以后没有回', self.chat.pulse.reaction(20000, chat=self.chat_id))
        self.chat.switch_space(self.chat.spaces.single_of('dafeiyu')['id'])
        self.chat.send('刚忙完，累死')  # then answered
        reaction = self.chat.pulse.reaction(30000, chat=self.chat_id)
        self.assertIn('回了你（6 个字）', reaction)
        self.chat.pulse.silent('dafeiyu', '他在赶工，先不打扰', 30000, chat=self.chat_id)
        self.chat.pulse.chat(self.chat_id)['last_considered'] = None
        self.chat.switch_space('default')
        self.model.replies = ['<不说>{"为什么":"再等等"}</不说>']
        self.chat.companion_say('dafeiyu', '本地时间 15 点', 'long', 30600, space_id=self.chat_id)
        prompt = self.model.prompts[-1][0]
        self.assertIn('回了你（6 个字）', prompt)
        self.assertIn('他在赶工，先不打扰', prompt)  # her own reason from last time, for her only
        self.assertIn('刚忙完，累死', prompt)  # what they last talked about, to pick up from

    def test_the_caretaker_hearing_upset_words_gives_her_a_chance(self):
        self.turn_on()
        self.chat.caretaker.models.answers = [('情绪起伏', {'波动': '大'})]
        for text in ('算了，先这样吧', '行吧，随便', '我真的不想弄了'):
            self.chat.send('Codex ' + text)
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        self.assertEqual(len(self.chat.pulse.state['upset']), 3)
        self.chat.caretaker.models.answers = []
        self.chat.send('Codex 帮我看看背包')
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        self.assertEqual(len(self.chat.pulse.state['upset']), 3)  # calm words are not counted
        self.assertEqual(self.chat.pulse.due(self.chat.pulse.state['upset'][-1] + 60, 15, chat=self.chat_id)[0], 'upset')

    def test_with_two_companions_the_chance_to_reach_out_takes_turns(self):
        """Not always the first one; keeping quiet still uses up her turn."""
        self.add_nuomi()
        group = self.chat.spaces.create('轮流开口', 'life', life='group', members=['dafeiyu', 'nuomi'])
        for single in (self.chat.spaces.single_of(m) for m in ('dafeiyu', 'nuomi')):
            self.chat.pulse.chat(single['id'])['unread'] = 1
        self.model.replies = ['<不说>{"为什么":"先不打扰"}</不说>'] * 4
        self.chat.pulse.reach({'quiet': False})
        asked = []
        for i in range(4):
            now = 100000 + i * 2 * 3600
            self.chat.pulse.note('work', now)
            self.assertEqual(self.chat.companion_tick(now=now + 1, local_hour=1), 'late')
            asked.append('nuomi' if '我是 糯米' in self.model.prompts[-1][0] else 'dafeiyu')
        self.assertEqual(sorted(asked[:2]), ['dafeiyu', 'nuomi'])
        self.assertEqual(asked[2:], asked[:2])
        self.assertEqual(self.chat.pulse.chat(group['id']).get('pings', []), [])  # nobody spoke

    def test_incomplete_silence_block_is_not_shown(self):
        events = []
        self.chat.on_event = lambda k, d: events.append((k, d))
        self.turn_on()
        self.model.replies = ['<不说>{"为什么":"私下的理由"']
        self.chat.companion_say('dafeiyu', '本地时间 1 点', 'late', 10000, space_id=self.chat_id)
        self.assertFalse(any(k in ('reply', 'companion_ping') for k, _ in events))
        self.assertEqual(self.chat.pulse.unread(), 0)

    def test_a_silence_tag_shown_in_backticks_is_an_example_and_her_message_goes_out(self):
        """Review 2026-10-29: the unclosed-tag fallback looked at the whole text, code included."""
        events = []
        self.chat.on_event = lambda k, d: events.append((k, d))
        self.turn_on()
        for text in ('上次我写了 `<不说>` 没理你，这次不了。', '写成 ``<不说>{"为什么":"x"}</不说>`` 就是不联系。'):
            events.clear()
            self.model.replies = [text]
            self.chat.companion_say('dafeiyu', '本地时间 1 点', 'late', 10000, space_id=self.chat_id)
            self.assertTrue(any(k == 'companion_ping' for k, _ in events), text)

    def test_a_saved_sticker_still_sends_and_the_old_draw_action_is_inert(self):
        self.chat.switch_space(self.turn_on()['id'])
        self.chat.sticker_book('dafeiyu').add('得意', b'\x89PNG proud')
        self.model.replies = ['哼，本鲸鱼娘就知道。<表情>得意</表情><做表情>{"名称":"拍水","样子":"用尾巴拍水"}</做表情>']
        result = self.chat.send('你说得对')['dafeiyu']
        self.assertEqual(result['text'], '哼，本鲸鱼娘就知道。')
        self.assertEqual([f['name'] for f in self.chat.files_for(result['id'])], ['得意.png'])
        self.assertIn('得意', self.model.prompts[-1][0])
        self.assertNotIn('<做表情>', self.model.prompts[-1][0])
        self.assertEqual(self.chat.sticker_book('dafeiyu').names(), ['得意'])

    def test_life_photo_sends_after_the_reply_and_one_like_adds_a_second_reference(self):
        import threading
        from memorynet.web_files import describe

        work, member = self.chat.space_id, 'dafeiyu'
        life = self.turn_on()['id']
        with self.assertRaises(ValueError):
            self.chat.photo_album(member, upload=b'\xff\xd8\xffprivate')
        self.chat.switch_space(life)
        self.chat.photo_album(member, upload=b'\xff\xd8\xfforiginal')
        self.chat.photo_album(member, upload=b'\xff\xd8\xffside')
        self.assertEqual(self.chat.photo_album(member)['original'], '1.jpg')
        with self.assertRaises(ValueError):
            self.chat.photo_album('deepseek')
        self.chat.viewed = lambda: True

        events, draws = [], []
        started, release, sent, reacted = [threading.Event() for _ in range(4)]
        self.addCleanup(release.set)

        def event(kind, body):
            events.append((kind, body))
            if kind == 'reply' and body.get('standalone'):
                (reacted if body['text'] else sent).set()
        self.chat.on_event = event

        class Drawer:
            label, can_draw = 'codex', True

            def send(self, prompt, cancelled=None, images=(), drawn=None, **options):
                draws.append((prompt, [raw for _, raw, _ in images]))
                started.set()
                release.wait(10)
                drawn.append(('p.jpg', b'\xff\xd8\xffgenerated', 'jpg'))
                return '画好了'

        self.chat.work_members['codex'] = Drawer()
        self.model.replies = ['等我一下。<拍照片>{"场景":"窗边","应邀":true}</拍照片>']
        reply = self.chat.send('给我看看你的自拍')['dafeiyu']
        self.assertTrue(started.wait(10))
        self.assertIn(('reply', '等我一下。'), [(kind, item.get('text')) for kind, item in events])
        self.assertEqual(reply['text'], '等我一下。')
        self.assertEqual(draws[0][1], [b'\xff\xd8\xfforiginal'])
        self.assertFalse(sent.is_set())
        self.model.replies = ['可以呀。']
        self.assertEqual(self.chat.send('等的时候我们聊会儿。')['dafeiyu']['text'], '可以呀。')
        release.set()
        self.assertTrue(sent.wait(10))
        original = next(body['id'] for kind, body in events if kind == 'reply' and body.get('standalone'))
        self.assertTrue(describe(self.chat, original, 'test')[0]['life_photo'])
        self.assertFalse(describe(self.chat, original, 'test')[0]['liked'])
        self.assertEqual(self.chat._photo_reference(member), [('original.jpg', b'\xff\xd8\xfforiginal', 'jpg')])
        self.model.replies = ['你喜欢呀！']
        self.chat.like_life_photo(original)
        self.chat.like_life_photo(original)
        self.assertTrue(reacted.wait(10))
        self.assertTrue(describe(self.chat, original, 'test')[0]['liked'])
        self.assertEqual(sum('[照片互动]' in prompt for prompt, _ in self.model.prompts), 1)

        sent.clear()
        self.model.replies = ['我再拍一张。<拍照片>{"场景":"街上","应邀":true}</拍照片>']
        self.chat.send('再来一张')
        self.assertTrue(sent.wait(10))
        self.assertEqual(draws[1][1], [b'\xff\xd8\xfforiginal', b'\xff\xd8\xffgenerated'])

    def test_life_photo_prompt_sets_the_camera_view_only_when_she_is_in_frame(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        chat.photo_album(member, upload=b'\xff\xd8\xfforiginal')

        def draw(prompt, cancelled=None, images=(), drawn=None, **options):
            drawn.append(('p.jpg', b'\xff\xd8\xffgenerated', 'jpg'))

        with patch.object(chat, 'drawers', return_value=['codex']), patch.object(self.codex, 'send', side_effect=draw) as send:
            chat._make_photo(member, ('窗边喝咖啡', True, True), space)
            prompt = send.call_args.args[0]
            self.assertIn('她本人出现在画面里', prompt)
            self.assertIn('她自己手里那部手机的前置镜头', prompt)
            self.assertIn('可以露出她伸出去的手臂', prompt)
            self.assertIn('画面里不能出现她手里的手机', prompt)
            self.assertIn('不能从第二个拍摄者的角度取景', prompt)

            chat._make_photo(member, ('朋友小林帮她拍窗边喝咖啡的样子', True, True), space)
            prompt = send.call_args.args[0]
            self.assertIn('只有场景明确写了别人帮她拍，才用那个人的拍摄视角', prompt)
            self.assertIn('这次的场景：朋友小林帮她拍窗边喝咖啡的样子', prompt)

            chat._make_photo(member, ('窗外的晚霞', True, False), space)
            prompt = send.call_args.args[0]
            self.assertIn('只拍场景，角色本人不出现在画面里', prompt)
            self.assertNotIn('前置镜头', prompt)
            self.assertNotIn('别人帮她拍', prompt)
            self.assertIn('在「场景」里写明是谁拍的', chat._photo_prompt(member, None, chat.net))

    def test_photo_chat_carries_the_scene_and_reuses_an_existing_photo(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        chat.pulse.features('instant_reply', True)
        chat.photo_album(member, upload=b'\xff\xd8\xfforiginal')
        raw = b'\xff\xd8\xffgenerated'

        def draw(prompt, cancelled=None, images=(), drawn=None, **options):
            drawn.append(('p.jpg', raw, 'jpg'))

        def send_photo(text, **photo):
            self.model.replies = ['给你。<拍照片>' + json.dumps(photo, ensure_ascii=False) + '</拍照片>']
            chat.send(text)

        with (patch.object(chat, 'drawers', return_value=['codex']),
              patch.object(self.codex, 'send', side_effect=draw) as send,
              patch.object(chat, '_photo_after_reply', side_effect=lambda member, photo, space, original, lane:
                           chat._make_photo(member, photo, space, lane))):
            self.model.replies = ['我还在办公室，穿着蓝衬衫改稿。']
            chat.send('你在哪儿？')
            send_photo('拍张自拍吧', 场景='办公桌前', 当时='办公室，蓝衬衫，在改稿', 取景='平视近景', 应邀=True)
            self.assertIn('我还在办公室，穿着蓝衬衫改稿。', self.model.prompts[-1][0])
            self.assertIn('已知情况：办公室，蓝衬衫，在改稿', send.call_args.args[0])
            first = chat._photo_records(chat.net, member, '')[0][0]
            self.model.replies = ['今天在家办公。']
            chat.send('今天在哪里工作？')
            send_photo('再拍一张', 场景='家里书桌旁', 当时='在家办公', 取景='侧脸半身', 应邀=True)
            self.assertIn('已知情况：在家办公', send.call_args.args[0])
            self.assertIn('近期照片的拍法（仅用来避免重复）：平视近景', send.call_args.args[0])
            send_photo('再来一张刚才那种角度', 场景='家里书桌旁', 取景='侧脸半身', 沿用取景=True, 应邀=True)
            self.assertIn(('framing.jpg', raw, 'jpg'), send.call_args.kwargs['images'])
            self.assertIn('人物参考图仅用于保持脸、发型、外观和画风', send.call_args.args[0])
            send_photo('把办公室那张旧照再发我', 来源='旧照', 编号=first, 应邀=True)
            self.assertEqual(send.call_count, 3)
            reused = chat.net.db.execute('SELECT max(id) FROM originals').fetchone()[0]
            self.assertEqual(chat.net.care_original(reused)['photo_details'], {'来源': '旧照', '编号': first})
            self.assertEqual(chat.read_file(reused, 1)[1], raw)
            self.assertIn('办公桌前', self.model.prompts[-1][0])

    def test_past_photo_requires_a_saved_experience_and_labels_the_reconstruction(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        chat.photo_album(member, upload=b'\xff\xd8\xfforiginal')
        with chat.net.own.lock:
            db = chat.net.own.db
            event = life_experiences._insert(db, member, 'own', life_experiences.ROUTINE_SPACE, 1, '2026-12-06',
                                             '2026-12-06T14:00:00-05:00', '绕湖散步', 'done', None,
                                             result='在湖边长椅旁看见一群白鸟')

        def draw(prompt, cancelled=None, images=(), drawn=None, **options):
            drawn.append(('p.jpg', b'\xff\xd8\xffgenerated', 'jpg'))

        with patch.object(chat, 'drawers', return_value=['codex']), patch.object(self.codex, 'send', side_effect=draw) as send:
            chat._make_photo(member, ('湖边', True, False, {'来源': '往事重现', '编号': event + 1}), space)
            send.assert_not_called()
            chat._make_photo(member, ('湖边', True, False, {'来源': '往事重现', '编号': event}), space)
            self.assertIn('在湖边长椅旁看见一群白鸟', send.call_args.args[0])
            photo = chat._photo_records(chat.net, member, '')[0]
            self.assertEqual(photo[3]['来源'], '往事重现')
            self.assertEqual(photo[3]['编号'], event)
            self.assertEqual(chat.net.care_original_text(photo[0]), '按当时的经历重现了一张。')

    def test_resending_special_photos_keeps_the_caption_and_original_details(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        net = chat.net
        raw = b'\xff\xd8\xffgenerated'
        with patch.object(chat, 'drawers', return_value=[]), patch.object(self.codex, 'send') as draw:
            for details, label in (
                ({'来源': '往事重现', '场景': '湖边', '取景': '远景', '编号': 17,
                  '经历时间': '2026-12-06T14:00:00-05:00'}, '按当时经历重现'),
                ({'来源': '指定场景', '场景': '月台', '取景': '近景'}, '之前按你指定的场景'),
            ):
                with self.subTest(origin=details['来源']):
                    first = chat._life_record(net, member, label, None, 'photo', False, space,
                                              photo=('生活照片.jpg', raw), photo_details=details)
                    legacy = chat._life_record(net, member, '', None, 'photo', False, space,
                                               photo=('生活照片.jpg', raw), photo_details={'来源': '旧照', '编号': first})
                    source = first
                    for target in (first, legacy, None):
                        target = source if target is None else target
                        chat._make_photo(member, ('', True, False, {'来源': '旧照', '编号': target}), space)
                        source = net.db.execute('SELECT max(id) FROM originals').fetchone()[0]
                        self.assertIn(label, net.care_original_text(source))
                        self.assertEqual(net.care_original(source)['photo_details'], details | {'重发自': target})
                        self.assertEqual(chat.read_file(source, 1)[1], raw)
                    self.assertEqual(chat._photo_records(net, member, '')[0][0], first)
            draw.assert_not_called()

    def test_photo_style_and_reference_requirements_for_known_and_original_characters(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        draws = []

        def draw(prompt, cancelled=None, images=(), drawn=None, **options):
            draws.append((prompt, [raw for _, raw, _ in images]))
            if len(draws) != 2:
                drawn.append(('p.jpg', b'\xff\xd8\xff' + bytes([len(draws)]), 'jpg'))

        chat.pulse.photo_appearance(member, {'style': 'anime', 'source_work': ''})
        with patch.object(chat, 'drawers', return_value=['codex']), patch.object(self.codex, 'send', side_effect=draw):
            self.assertIn('目前无法拍照', chat._photo_prompt(member, None, chat.net))
            chat._make_photo(member, ('窗边', True, True), space)
            self.assertEqual(draws, [])

            chat.pulse.photo_appearance(member, {'style': 'anime', 'source_work': '雾灯'})
            self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
            chat._make_photo(member, ('窗边', True, False), space)
            self.assertIn('角色本人不出现在画面里', draws[-1][0])
            chat._make_photo(member, ('窗边', True, True), space)  # The drawer returns no image.
            self.assertEqual(chat.photo_album(member), {'photos': [], 'original': ''})
            chat._make_photo(member, ('窗边', True, True), space)
            self.assertIn('大肥鱼，出自《雾灯》', draws[-1][0])
            self.assertIn('二次元画风', draws[-1][0])
            self.assertEqual(draws[-1][1], [])
            self.assertEqual(chat.photo_album(member), {'photos': ['0.jpg'], 'original': '0.jpg'})
            chat._make_photo(member, ('桥边', True, True), space)
            self.assertEqual(draws[-1][1], [b'\xff\xd8\xff\x03'])

            chat.pulse.photo_appearance(member, {'style': 'anime', 'source_work': ''})
            self.assertIn('目前无法拍照', chat._photo_prompt(member, None, chat.net))
            chat._make_photo(member, ('窗边', True, True), space)
            self.assertEqual(len(draws), 4)
            chat.pulse.photo_appearance(member, {'style': 'anime', 'source_work': '雾灯'})
            user = b'\xff\xd8\xffuser'
            self.assertEqual(chat.photo_album(member, upload=user)['original'], '1.jpg')
            chat._make_photo(member, ('海边', True, True), space)
            self.assertEqual(draws[-1][1], [user])
            self.assertIn('二次元画风', draws[-1][0])
            chat.pulse.photo_appearance(member, {'style': 'game_cg', 'source_work': ''})
            self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
            chat._make_photo(member, ('街上', True, True), space)
            self.assertEqual(draws[-1][1], [user])
            self.assertIn('游戏 CG', draws[-1][0])
            self.assertEqual(chat.photo_album(member), {'photos': ['0.jpg', '1.jpg'], 'original': '1.jpg'})

    def test_old_virtual_character_classifies_from_its_card_and_biography_once(self):
        member, chat = 'dafeiyu', self.chat
        chat.switch_space(self.turn_on()['id'])
        store = own.store(self.root, True)
        with store.lock:
            persona_biography.save(store.db, member, {'setting': '她是雾灯里的人物。', 'entries': [
                {'source': 'canon', 'reference': '雾灯第一章'}, {'source': 'ai', 'reference': '补写的世界'}]})
        result = {'appearance': {'style': 'anime', 'source_work': '雾灯'}}
        with patch.object(chat, 'drawers', return_value=['codex']), \
                patch.object(chat, '_life_background', return_value=json.dumps(result)) as classify:
            self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
            self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
            classify.assert_called_once()
            prompt = classify.call_args.args[3]
            self.assertIn(CORE, prompt)
            self.assertIn('雾灯第一章', prompt)
            self.assertNotIn('补写的世界', prompt)
        self.assertEqual(companion.Pulse(chat.pulse.file).photo_appearance(member), result['appearance'])

    def test_photo_style_lookup_failure_keeps_uploaded_photo_and_retries_next_day(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        chat.pulse.photo_appearance(member, {'style': '', 'source_work': ''})
        raw = b'\xff\xd8\xffuser'
        chat.photo_album(member, upload=raw)

        def draw(prompt, *, drawn, **options):
            drawn.append(('p.jpg', b'\xff\xd8\xffgenerated', 'jpg'))

        with (patch.object(chat, 'drawers', return_value=['codex']),
              patch.object(chat, '_life_background') as classify,
              patch.object(self.codex, 'send', side_effect=draw) as drawer,
              patch('memorynet.life_photos.datetime') as clock):
            for day, reply in enumerate(('', '这不是 JSON', '{}'), start=1):
                with self.subTest(reply=reply):
                    clock.date.today.return_value = datetime.date(2026, 12, day)
                    classify.return_value = reply
                    self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
                    self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
                    self.assertEqual(classify.call_count, day)

            with patch.object(chat, 'pulse', companion.Pulse(chat.pulse.file)):
                self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
                self.assertEqual(classify.call_count, 3)
                chat._make_photo(member, ('窗边', True, True), space)
            drawer.assert_called_once()
            self.assertIn('真人写实', drawer.call_args.args[0])
            self.assertEqual(drawer.call_args.kwargs['images'], [('original.jpg', raw, 'jpg')])

            clock.date.today.return_value = datetime.date(2026, 12, 4)
            result = {'style': 'anime', 'source_work': '雾灯'}
            classify.return_value = json.dumps({'appearance': result})
            self.assertIn('<拍照片>', chat._photo_prompt(member, None, chat.net))
            self.assertEqual(classify.call_count, 4)
            self.assertEqual(chat.pulse.photo_appearance(member), result)

    def test_paced_photo_waits_for_visible_text_and_is_dropped_if_interrupted(self):
        self.chat.switch_space(self.turn_on()['id'])
        space = self.chat.space_id
        member = 'dafeiyu'
        photo = ('窗边', True, True)
        plan = {'parts': ['等我一会儿。'], 'shown': 0, 'due': 100, 'user': None, 'score': 42}
        with patch.object(self.chat, '_space_thread') as start:
            waiting = self.chat.net.record('ai', '', member, life_delivery=plan)
            self.chat._photo_after_reply(member, photo, space, waiting)
            start.assert_not_called()
            self.chat._end_life_delivery(self.chat.net, space, 99, interrupt=True)
            start.assert_not_called()
            self.assertIsNone(self.chat.pulse.take_deferred_photo(space, waiting))

            waiting = self.chat.net.record('ai', '', member, life_delivery=plan)
            self.chat._photo_after_reply(member, photo, space, waiting)
            self.chat._end_life_delivery(self.chat.net, space, 100)
            start.assert_called_once_with(self.chat._make_photo, member, photo, space, '', name='leswi-photo')

    def test_photos_count_by_local_date_keep_invited_exceptions_and_survive_reopen(self):
        member, day = 'dafeiyu', '2026-11-29'
        pulse = self.chat.pulse
        for _ in range(10):
            self.assertTrue(pulse.reserve_photo(member, day, False))
        from_background = companion.take_photo('好呀<拍照片>{"场景":"阳台","应邀":true}</拍照片>')[1]
        self.assertFalse(pulse.reserve_photo(member, day, from_background[1]))
        invited = companion.take_photo('好呀<拍照片>{"场景":"阳台","应邀":true}</拍照片>', user_turn=True)[1]
        self.assertTrue(pulse.reserve_photo(member, day, invited[1]))
        pulse.release_photo(member, day)
        reopened = companion.Pulse(pulse.file)
        self.assertEqual(reopened.photos_today(member, day), 10)
        self.assertTrue(reopened.reserve_photo(member, '2026-11-30', False))
        self.assertEqual(reopened.photos_today(member, '2026-11-30'), 1)


class OwnDayTests(unittest.TestCase):
    """Her own day, planned the way fish plans it (user 2026-12-03): a few broad stretches and the day's tone."""

    def setUp(self):
        from types import SimpleNamespace
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.addCleanup(own.close_all)
        self.net = SimpleNamespace(own=own.store(t.name, True))

    def plans(self):
        with self.net.own.lock:
            return [(r['start'], r['end'], r['what'], r['reachable'])
                    for r in self.net.own.db.execute('SELECT * FROM day_plans ORDER BY start')]

    def test_old_new_friend_list_is_dropped_and_look_back_corrections_kept(self):
        """User 2026-12-03: drop the new-friend list; keep the corrections the monthly look-back still reads."""
        with self.net.own.lock:
            db = self.net.own.db
            db.execute('CREATE TABLE known_people(id INTEGER PRIMARY KEY, member TEXT, name TEXT)')
            db.execute("INSERT INTO known_people(member, name) VALUES('her', '阿青')")
            db.execute("INSERT INTO day_reply_reviews(member, space, original, correction) VALUES('her', 's', 1, '改')")
            own.ensure(db)
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn('known_people', tables)
            self.assertEqual(db.execute('SELECT correction FROM day_reply_reviews').fetchall()[0][0], '改')

    def test_a_day_is_broad_stretches_and_a_tone(self):
        prompt = own.day_plan_prompt('小书', '作息：早上七点起，晚上十一点睡。', '我喜欢慢慢来。', '2026-11-28')
        self.assertIn('周六', prompt)
        self.assertIn('作息：早上七点起', prompt)
        self.assertIn('不要写成已经发生过的事', prompt)
        self.assertIn('"基调"', prompt)
        self.assertTrue(own.claim_day(self.net, 'her', '2026-11-27'))
        reply = json.dumps({'基调': '慵懒', '安排': [
            {'时段': '09:00 - 12:00', '在做什么': '在忙点正事', '状态': '忙'},
            {'时段': '11:00 - 13:00', '在做什么': '跟前一段重叠', '状态': '闲'},
            {'时段': '13:00-18:00', '在做什么': '有点闲，想找人说说话', '状态': '闲'},
            {'时段': '25:00 - 26:00', '在做什么': '时间不对'},
            {'时段': '18:00 - 19:00', '在做什么': ''},
            {'时段': '23:00 - 07:00', '在做什么': '睡觉', '状态': '睡'},
        ]}, ensure_ascii=False)
        self.assertTrue(own.save_day(self.net, 'her', '2026-11-27', '```json\n' + reply + '\n```'))
        self.assertEqual(self.plans(), [('00:00', '07:00', '睡觉', 0), ('09:00', '12:00', '在忙点正事', 0),
                                        ('13:00', '18:00', '有点闲，想找人说说话', 1), ('23:00', '24:00', '睡觉', 0)])
        self.assertEqual(own.day_carried(self.net, 'her', '2026-11-28'), [('00:00', '07:00', '睡觉')])
        line = own.day_timeline(self.net, 'her', '2026-11-27', '14:00')
        self.assertIn('不是已经发生的事', line)
        self.assertIn('今天的基调：慵懒。', line)
        self.assertIn('09:00-12:00 在忙点正事（已经过去，不太方便回消息）', line)
        self.assertIn('13:00-18:00 有点闲，想找人说说话（这会儿）', line)
        self.assertIn('23:00-24:00 睡觉（还没到，不太方便回消息）', line)
        self.assertNotIn('00:00', line)  # the small hours of Friday night belong to Saturday
        self.assertIn('23:00-24:00 睡觉（这会儿', own.day_timeline(self.net, 'her', '2026-11-27', '23:59'))
        own.settle_day(self.net, 'her', '2026-11-27', '14:00')
        self.assertEqual(own.day_story(self.net, 'her', '2026-11-27'), [['09:00', '12:00', '在忙点正事']])
        self.assertFalse(own.claim_day(self.net, 'her', '2026-11-27'))  # planned once a day
        self.assertEqual(own.day_timeline(self.net, 'her', '2026-11-29', '09:00'), '')

    def test_a_night_past_midnight_carries_into_the_next_day(self):
        # Friday ends at 23:00 into Saturday 07:00; Saturday is a weekend with a different routine.
        own.save_day(self.net, 'her', '2026-11-27', json.dumps({'安排': [
            {'时段': '19:00 - 23:00', '在做什么': '加班', '状态': '忙'},
            {'时段': '23:00 - 07:00', '在做什么': '睡觉', '状态': '睡'}]}, ensure_ascii=False))
        carried = own.day_carried(self.net, 'her', '2026-11-28')
        self.assertEqual(carried, [('00:00', '07:00', '睡觉')])
        prompt = own.day_plan_prompt('小书', '作息：周末睡到十点。', '', '2026-11-28', carried)
        self.assertIn('00:00-07:00 睡觉', prompt)
        self.assertNotIn('延续', own.day_plan_prompt('小书', '', '', '2026-11-28'))
        line = own.day_timeline(self.net, 'her', '2026-11-28', '03:00')  # Saturday before its own plan
        self.assertIn('00:00-07:00 睡觉（这会儿，不太方便回消息）', line)
        own.save_day(self.net, 'her', '2026-11-28', json.dumps({'基调': '慵懒', '安排': [
            {'时段': '00:00 - 10:00', '在做什么': '睡懒觉', '状态': '睡'},
            {'时段': '07:00 - 10:00', '在做什么': '赖床', '状态': '睡'},
            {'时段': '10:00 - 15:00', '在做什么': '出门逛逛', '状态': '闲'},
            {'时段': '01:00 - 02:00', '在做什么': '跟夜里重叠', '状态': '闲'},
            {'时段': '22:00 - 01:00', '在做什么': '熬夜看剧', '状态': '闲'}]}, ensure_ascii=False))
        with self.net.own.lock:
            rows = [tuple(r) for r in self.net.own.db.execute(
                'SELECT day, start, end, what FROM day_plans ORDER BY day, start')]
        self.assertEqual(rows, [('2026-11-27', '19:00', '23:00', '加班'), ('2026-11-27', '23:00', '24:00', '睡觉'),
                                ('2026-11-28', '00:00', '07:00', '睡觉'), ('2026-11-28', '07:00', '10:00', '赖床'),
                                ('2026-11-28', '10:00', '15:00', '出门逛逛'), ('2026-11-28', '22:00', '24:00', '熬夜看剧'),
                                ('2026-11-29', '00:00', '01:00', '熬夜看剧')])
        self.assertIn('07:00-10:00 赖床（这会儿', own.day_timeline(self.net, 'her', '2026-11-28', '08:00'))
        self.assertIn('00:00-07:00 睡觉（已经过去', own.day_timeline(self.net, 'her', '2026-11-28', '08:00'))
        self.assertIn('23:00-24:00 睡觉（这会儿', own.day_timeline(self.net, 'her', '2026-11-27', '23:30'))
        # Two stretches past midnight that overlap: the one starting first keeps both its halves, the other neither.
        own.save_day(self.net, 'her', '2026-11-30', json.dumps({'安排': [
            {'时段': '23:00 - 01:00', '在做什么': '看剧', '状态': '闲'},
            {'时段': '22:00 - 07:00', '在做什么': '睡觉', '状态': '睡'}]}, ensure_ascii=False))
        with self.net.own.lock:
            rows = [tuple(r) for r in self.net.own.db.execute(
                "SELECT day, start, end, what FROM day_plans WHERE day>='2026-11-30' ORDER BY day, start")]
        self.assertEqual(rows, [('2026-11-30', '22:00', '24:00', '睡觉'), ('2026-12-01', '00:00', '07:00', '睡觉')])
        # A half past midnight that would overlap what the next day already has drops the evening half too.
        own.save_day(self.net, 'her', '2026-12-02', json.dumps({'安排': [
            {'时段': '00:00 - 06:00', '在做什么': '赶夜车', '状态': '忙'}]}, ensure_ascii=False))
        own.save_day(self.net, 'her', '2026-12-01', json.dumps({'安排': [
            {'时段': '23:00 - 02:00', '在做什么': '熬夜', '状态': '闲'}]}, ensure_ascii=False))
        self.assertEqual(own.day_carried(self.net, 'her', '2026-12-02'), [('00:00', '06:00', '赶夜车')])
        self.assertNotIn('熬夜', own.day_timeline(self.net, 'her', '2026-12-01', '23:30'))

    def test_an_unreadable_plan_is_tried_once_more(self):
        self.assertTrue(own.claim_day(self.net, 'her', '2026-11-28'))
        self.assertFalse(own.save_day(self.net, 'her', '2026-11-28', '不是 JSON'))
        self.assertFalse(own.save_day(self.net, 'her', '2026-11-28', json.dumps({'基调': '平静'})))
        self.assertTrue(own.claim_day(self.net, 'her', '2026-11-28'))
        self.assertFalse(own.claim_day(self.net, 'her', '2026-11-28'))
        self.assertEqual(self.plans(), [])


class OwnDayRoomTests(unittest.TestCase):
    turn_on = CompanionTests.turn_on

    def setUp(self):
        CompanionTests.setUp(self)
        # These tests check what is saved before a reply is shown, independent of the live sleep schedule.
        self.chat.pulse.features('instant_reply', True)

    @staticmethod
    def review(*, detail='', people=(), friends=(), start='00:00'):
        phase = '已结束' if datetime.datetime.now().strftime('%H:%M') >= '23:59' else '进行中'
        return {'通过': True, '细节': [{'段': start, '经过': detail, '心情': '怀念', '状态': phase}] if detail else [],
                '人物': list(people), '新朋友': list(friends)}

    def open_day(self):
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        self.chat.pulse.features('self_life', True)
        day = datetime.date.today().isoformat()
        own.claim_day(self.chat.net, 'dafeiyu', day)
        own.save_day(self.chat.net, 'dafeiyu', day,
                     json.dumps({'安排': [{'时段': '00:00 - 23:59', '在做什么': '整理照片', '状态': '闲'}]}))
        return life

    def test_a_storage_failure_retries_the_write_without_regenerating(self):
        self.open_day()
        self.model.replies = ['保存不下来的回复。', '不要再请模型写一遍。']
        events = []
        self.chat.on_event = lambda kind, data: events.append(kind)
        with patch('memorynet.life._save_life_original', side_effect=OSError('存不进去')) as write:
            result = self.chat.send('在吗')['dafeiyu']
        self.assertIn('没能存好', result['error'])
        self.assertEqual([args.args[2] for args in write.call_args_list], ['保存不下来的回复。'] * 2)
        self.assertEqual(len(self.model.prompts), 1)
        self.assertNotIn('reply', events)

    def test_original_write_retry_saves_and_shows_the_same_words_once(self):
        self.open_day()
        net = self.chat.net
        flush = net.originals.flush
        attempts = 0
        reply = '我整理照片时翻到一张合影。'
        self.model.replies = [reply]

        def write_original():
            nonlocal attempts
            segment = net.originals.open_segment
            if segment and segment[1] and segment[1][-1]['text'] == reply:
                attempts += 1
                if attempts == 1:
                    raise OSError('磁盘临时写入失败')
            return flush()

        events = []
        self.chat.on_event = lambda kind, data: events.append((kind, data.get('text')))
        with patch.object(net.originals, 'flush', side_effect=write_original):
            self.assertEqual(self.chat.send('在吗')['dafeiyu']['text'], reply)
        self.assertEqual(attempts, 2)
        self.assertEqual(len(self.model.prompts), 1)
        self.assertEqual([text for kind, text in events if kind == 'reply'], [reply])
        self.assertEqual([row['text'] for row in net.originals.open_segment[1]], ['在吗', reply])

    def test_a_proactive_reply_does_not_wait_for_diary_review(self):
        life = self.open_day()
        text = '刚把窗户推开，风进来了。来陪我说两句吗？'
        self.model.replies = [text]
        events = []
        self.chat.on_event = lambda kind, data: events.append((kind, data.get('text')))
        with patch.object(self.chat, '_life_background') as background:
            self.assertEqual(self.chat.companion_say('dafeiyu', '来聊几句。', space_id=life['id']), text)
        background.assert_not_called()
        self.assertEqual([message for kind, message in events if kind in ('reply', 'companion_ping')], [text])

    def test_cold_pacing_keeps_every_line_the_model_replied_with(self):
        self.open_day()
        member = 'dafeiyu'
        companion.rhythm.update(self.chat.pulse, self.chat.space_id, member, datetime.datetime.now().timestamp(),
                               '闹别扭', '刚有点不高兴')
        reply = '深蓝。\n雨点敲窗的声音。\n热茶的味道。'
        self.model.replies = [reply]
        result = self.chat.send('用颜色、声音和味道各说一句。')[member]
        self.assertEqual(result['text'], reply)
        self.assertIn(reply, [line['text'] for line in self.chat.history_page()])

    def test_a_chat_diary_does_not_trigger_a_shared_personal_review(self):
        self.open_day()
        net, member = self.chat.net, 'dafeiyu'
        local = datetime.datetime.now().astimezone()
        day = (local.date() - datetime.timedelta(days=2)).isoformat()
        net.life_review_cutoffs = {None: (local.date() - datetime.timedelta(days=3)).isoformat()}
        own.claim_diary(net, member, day)
        own.save_diary(net, member, day, '把旧照片分到了三个盒子里。')
        self.chat.pulse.features('diary', True)
        with patch.object(self.chat, '_day_timeline'):
            self.chat.companion_tick(now=local.replace(hour=9).timestamp(), local_hour=9)
        cancel = self.chat.caretaker.stopping
        with patch.object(self.chat, '_review_life_member') as review:
            self.chat._review_personal_day(net, cancel)
        review.assert_not_called()
        self.assertEqual(own.diary_entries(net.own, member, space=net.own_space)[0]['body'], '把旧照片分到了三个盒子里。')

    def test_finished_plans_become_saved_experiences_for_diary_and_next_day_chat(self):
        member, chat = 'dafeiyu', self.chat
        space = self.turn_on()['id']
        chat.switch_space(space)
        net = chat.net
        local = datetime.datetime.now().replace(hour=12, minute=0) - datetime.timedelta(days=1)
        day = local.date().isoformat()
        old = (local.date() - datetime.timedelta(days=1)).isoformat()
        plan = json.dumps({'安排': [{'时段': '09:00 - 10:00', '在做什么': '在阳台整理'},
                                   {'时段': '18:00 - 19:00', '在做什么': '看一会书'}]}, ensure_ascii=False)
        own.save_day(net, member, day, plan)
        own.save_day(net, member, old, plan)
        with net.own.lock:
            slot = net.own.db.execute('SELECT id FROM day_plans WHERE day=? ORDER BY start LIMIT 1', (day,)).fetchone()[0]
        reply = json.dumps([{'时段编号': slot, '事情': '修好花盆托盘',
                             '经过': '给漏水的陶土托盘换了垫片，浇水时桌上没再湿。', '感受': '很踏实'}], ensure_ascii=False)
        cancel = chat.caretaker.stopping
        with patch.object(chat, '_life_background', return_value=reply) as background:
            chat._advance_own_life(net, [member], local.timestamp(), cancel)
            background.assert_not_called()
            chat.pulse.features('self_life', True)
            chat._advance_own_life(net, [member], local.timestamp(), cancel)
            chat._advance_own_life(net, [member], local.timestamp(), cancel)
            background.assert_called_once()
            self.assertIn('在阳台整理', background.call_args.args[3])
            self.assertNotIn('看一会书', background.call_args.args[3])
            chat.pulse.features('self_life', False)

        with own.Store(net.own.file) as reopened:
            rows = reopened.db.execute('SELECT source,space,day,ref FROM life_experiences').fetchall()
            self.assertEqual([tuple(row) for row in rows], [('own', life_experiences.ROUTINE_SPACE, day, slot)])
            self.assertEqual(life_experiences.claim_routine(reopened.db, member, day, '12:00'), [])

        chat.pulse.features('diary', True)
        with patch.object(chat, '_life_background', return_value='今天给托盘换了垫片。') as background:
            chat._life_diary(net, local.replace(hour=23).timestamp(), cancel)
            background.assert_called_once()
            self.assertIn('给漏水的陶土托盘换了垫片', background.call_args.args[3])
            self.assertNotIn('看一会书', background.call_args.args[3])
        chat.send('昨天做过什么？')
        self.assertIn('给漏水的陶土托盘换了垫片', self.model.prompts[-1][0])

    def test_relative_dates_recall_saved_routine_events_with_photo_basis_ids(self):
        member, chat = 'dafeiyu', self.chat
        chat.switch_space(self.turn_on()['id'])
        today = datetime.date.today()
        titles = {2: '绕湖散步', 3: '去海边捡贝壳', 13: '参观博物馆'}
        with chat.net.own.lock:
            events = {}
            for days, title in titles.items():
                day = (today - datetime.timedelta(days=days)).isoformat()
                events[days] = life_experiences._insert(chat.net.own.db, member, 'own', life_experiences.ROUTINE_SPACE,
                                                        days, day, day + 'T12:00:00', title, 'done', None)
        for question, days in (('前天做了什么？', 2), ('大前天做了什么？', 3), ('三天前去了哪里？', 3),
                               ('能重现 3 天前的照片吗？', 3), ('十三天前呢？', 13), ('１３ 天前呢？', 13)):
            with self.subTest(question=question):
                chat.send(question)
                prompt = self.model.prompts[-1][0]
                self.assertIn(f'"经历": {events[days]},', prompt)
                self.assertIn(titles[days], prompt)
                for other in titles.keys() - {days}:
                    self.assertNotIn(titles[other], prompt)

    def test_her_own_day_is_planned_once_when_enabled_and_never_checked_afterward(self):
        life = self.turn_on()
        self.chat.switch_space(life['id'])
        self.chat.pulse.features('self_life', False)
        self.chat.send('在吗')
        self.assertEqual(len(self.model.prompts), 1)  # off: nothing is planned
        self.assertNotIn('[你今天的安排]', self.model.prompts[-1][0])
        self.chat.pulse.features('self_life', True)
        plan = json.dumps({'基调': '平静', '安排': [{'时段': '00:00 - 23:59', '在做什么': '在家慢慢收拾', '状态': '闲'}]},
                          ensure_ascii=False)
        self.model.replies = [plan, '在收拾呢。']
        self.chat.send('你在干嘛')
        self.assertEqual(len(self.model.prompts), 3)
        self.assertIn('不要写成已经发生过的事', self.model.prompts[1][0])
        self.assertNotIn('你在干嘛', self.model.prompts[1][0])  # planned from her card, not from today's chat
        self.assertIn('在家慢慢收拾', self.model.prompts[2][0])
        self.assertIn('今天的基调：平静。', self.model.prompts[2][0])
        self.model.replies = ['嗯，翻到一张小时候在海边的照片。']
        with patch.object(self.chat, '_life_background') as background:
            result = self.chat.send('好玩吗')
        background.assert_not_called()  # nothing checks what she said against the plan
        self.assertEqual(len(self.model.prompts), 4)  # planned once a day
        self.assertEqual(result['dafeiyu']['text'], '嗯，翻到一张小时候在海边的照片。')
        late = datetime.datetime.now().replace(hour=23, minute=59, second=30)  # the diary's hour: the stretch is over
        self.assertEqual(self.chat._life_day_story(self.chat.net, 'dafeiyu', late), [['00:00', '23:59', '在家慢慢收拾']])
        self.chat.pulse.features('self_life', False)
        self.assertEqual(self.chat._life_day_story(self.chat.net, 'dafeiyu', late), [])
        self.chat.send('晚安')
        self.assertNotIn('[你今天的安排]', self.model.prompts[-1][0])


class OriginalLikenessTests(unittest.TestCase):
    def test_style_does_not_report_small_variations_or_tiny_samples(self):
        old = ['好呀！', '走吧。', '现在就来。']
        self.assertEqual(original_likeness.style_warnings(old, ['好呀！', '走吧。', '我现在就来了。']), [])
        self.assertEqual(original_likeness.style_warnings(old, ['非常不同的一句话！！？'] * 2), [])

    def test_only_validated_experiences_can_explain_a_change(self):
        traits = [{'source': 1, 'id': 'manual_1', 'value': '先询问意见'}]
        core = {'编号': 1, '结论': original_likeness.EXPLAINED, '原因': '举了一个没有的例子。', '经历': 55, '违背': True}
        response = {'核心': [core], '其他': [{'特点': '伪造特点', '原主依据': '捏造的来源', '结论': original_likeness.PRESENT}]}
        entries, conflicts = original_likeness._report(response, traits, {}, {1: {'经历': 1}})
        entry, = entries
        self.assertEqual(entry['status'], original_likeness.UNEXPLAINED)
        self.assertIsNone(entry['experience'])
        self.assertIn('未能核对', entry['reason'])
        self.assertEqual(conflicts, [(traits[0], entry['reason'], None)])
        self.assertIsNone(original_likeness._report(dict(response, 核心=[]), traits, {}, {}))


if __name__ == '__main__':
    unittest.main()
