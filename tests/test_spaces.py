import json
import pathlib
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import chapters, companion, own
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels
from test_groupchat import FakeMember, GateMember


class SpacesTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)

    def test_the_existing_container_is_the_first_space_and_the_list_is_kept(self):
        spaces = Spaces(self.root)
        self.assertEqual(spaces.folder(), self.root / 'container')  # nothing moves for existing users
        game = spaces.create('猫咪跑酷')
        self.assertEqual(spaces.folder(game['id']), self.root / 'spaces' / game['id'])
        self.assertIn('猫咪跑酷', (self.root / 'spaces.json').read_text(encoding='utf-8'))  # plain since 2026-10-29
        again = Spaces(self.root)
        self.assertEqual([s['name'] for s in again.all()], ['默认空间', '猫咪跑酷'])
        self.assertEqual(again.current()['id'], 'default')  # creating does not switch

    def test_default_stays_new_until_the_guide_can_decide_how_to_use_it(self):
        chat = self.make({})
        self.assertTrue(chat.spaces.state['initial_default'])
        self.assertTrue(chat.net.folder.exists())
        self.assertTrue(Spaces(self.root).state['initial_default'])

    def test_names_are_checked(self):
        spaces = Spaces(self.root)
        spaces.create('甲')
        for bad in ('', '   ', '甲'):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                spaces.create(bad)
        spaces.rename('default', '工作')
        self.assertEqual(Spaces(self.root).current()['name'], '工作')

    def test_shared_life_room_is_retired_for_plain_and_sealed_indexes(self):
        work = {'id': 'previous-work', 'name': '上次工作', 'folder': 'spaces/previous-work', 'kind': 'work'}
        legacy = {'id': 'legacy', 'name': '旧生活区', 'folder': 'spaces/legacy', 'kind': 'life'}

        for index_name in ('spaces.mns', 'spaces.json'):
            with self.subTest(index=index_name):
                root = self.root / index_name.split('.')[1]
                spaces = Spaces(root)
                legacy_folder = root / legacy['folder']
                legacy_folder.mkdir(parents=True)
                recorded = legacy_folder / 'net.db'
                recorded.write_bytes(b'retired original bytes')
                state = dict(spaces.saved_state(), current=legacy['id'], last_work=work['id'], legacy_left=True)
                state['spaces'].extend([work, legacy])
                raw = spaces.protector.seal(json.dumps(state, ensure_ascii=False).encode('utf-8'))
                index = root / index_name
                index.write_bytes(raw)
                opened = Spaces(root)
                self.assertEqual(index.read_bytes(), raw)
                self.assertEqual(opened.current(), work)
                self.assertNotIn(legacy, opened.all())
                self.assertEqual(opened.lives(), [])
                self.assertIn(legacy, opened.stored())
                for action in (lambda: opened.get(legacy['id']), lambda: opened.set_current(legacy['id']),
                               lambda: opened.rename(legacy['id'], '改名'), lambda: opened.remove(legacy['id'])):
                    with self.assertRaises(KeyError):
                        action()
                opened.create('旧生活区')
                with self.assertRaises(ValueError):
                    opened.create('过时的房间', 'life')
                self.assertEqual(Spaces(root).current(), work)
                self.assertEqual(recorded.read_bytes(), b'retired original bytes')

    def test_old_life_counter_migration_keeps_shared_settings_and_source(self):
        old_pulse = self.root / 'companion.json'
        old = b'{"unread":9,"pings":[[2,"late"]],"joins_work":["a"],"stickers":[1]}'
        old_pulse.write_bytes(old)
        pulse = companion.Pulse(old_pulse)
        self.assertEqual(pulse.unread(), 0)
        self.assertEqual(pulse.state['joins_work'], ['a'])
        self.assertEqual(pulse.state['stickers'], [1])
        self.assertEqual(companion.Pulse(old_pulse).state['v'], 2)
        self.assertEqual([f.read_bytes() for f in (self.root / 'removed').glob('companion-*.json')], [old])

    def test_new_life_chats_are_invisible_to_the_older_space_index(self):
        spaces = Spaces(self.root)
        work = spaces.create('工作')
        spaces.set_current(work['id'])
        legacy = {'id': 'legacy', 'name': '旧生活区', 'folder': 'spaces/legacy', 'kind': 'life'}
        spaces.state['spaces'].append(legacy)
        single = spaces.ensure_single('a', '工作')
        self.assertEqual(single, spaces.ensure_single('a', '改名也找得到'))
        for roster in (['a'], ['a', 'a'], ['a', {}]):
            with self.subTest(roster=roster), self.assertRaises(ValueError):
                spaces.create('无效群', 'life', life='group', members=roster)
        group = spaces.create('群聊', 'life', life='group', members=['a', 'b'])
        spaces.set_current(single['id'])
        persisted = json.loads(spaces.file.read_text(encoding='utf-8'))
        self.assertEqual(persisted['current'], work['id'])
        self.assertEqual([s['id'] for s in persisted['spaces'] if s.get('kind') == 'life'], [legacy['id']])
        self.assertEqual({s['id'] for s in persisted['life_chats']}, {single['id'], group['id']})
        restored = Spaces(self.root)
        self.assertEqual(restored.current()['id'], single['id'])
        self.assertEqual(restored.get(group['id'])['members'], ['a', 'b'])
        self.assertEqual({item['id'] for item in restored.lives()}, {single['id'], group['id']})
        restored.set_current(work['id'])
        restored.remove(single['id'])
        self.assertIsNone(Spaces(self.root).state.get('last_life'))

    def test_a_removed_space_is_moved_aside_not_deleted(self):
        spaces = Spaces(self.root)
        test = spaces.create('空白测试')
        (spaces.folder(test['id']) / 'net.db').parent.mkdir(parents=True)
        (spaces.folder(test['id']) / 'net.db').write_bytes(b'kept')
        with self.assertRaises(ValueError):
            spaces.remove('default')  # the first space stays
        spaces.set_current(test['id'])
        with self.assertRaises(ValueError):
            spaces.remove(test['id'])  # the open one is switched away from first
        spaces.set_current('default')
        spaces.remove(test['id'])
        self.assertEqual([s['name'] for s in Spaces(self.root).all()], ['默认空间'])
        self.assertNotEqual(Spaces(self.root).state.get('last_work'), test['id'])
        moved = list((self.root / 'removed').glob(test['id'] + '-*'))
        self.assertEqual(len(moved), 1)
        self.assertEqual((moved[0] / 'net.db').read_bytes(), b'kept')
        self.assertFalse((self.root / 'spaces' / test['id']).exists())

    def make(self, members):
        chat = GroupChat(members=members, models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_each_space_has_its_own_memory_chat_and_project(self):
        chat = self.make({'codex': FakeMember('codex', reply='收到')})
        project = self.root / 'game_a'
        project.mkdir()
        chat.set_project(project)
        chat.send('主角是一只猫')
        chapters.set_standing(chat.net, ['主角是猫'])  # since 2026-10-31 no cards: an agreement of this space
        other = chat.spaces.create('第二个游戏')
        chat.switch_space(other['id'])
        self.assertEqual(chat.transcript(), [])  # a new space is completely empty (user decision)
        self.assertEqual(chapters.standing(chat.net)[0], [])
        self.assertEqual(chat.project(), '')
        chat.send('这个游戏的主角是狗')
        chat.switch_space('default')
        self.assertEqual([t for _, t in chat.transcript()], ['主角是一只猫', '收到'])
        self.assertEqual(chat.project(), str(project.resolve()))
        self.assertEqual(chapters.standing(chat.net)[0], ['主角是猫'])
        reopened = Spaces(self.root)
        self.assertEqual(reopened.current()['id'], 'default')

    def test_a_new_work_space_does_not_inherit_page_or_notes(self):
        chat = self.make({'codex': FakeMember('codex', reply='好的<我是谁>我是 Codex，先读日志再下结论</我是谁>'
                                              '<记忆>[{"种类":"自己","标题":"别急着下结论","内容":"上次没看完日志就说了原因"}]</记忆>')})
        chat.send('存档又坏了')
        chat.caretaker.wait_idle(10)
        other = chat.spaces.create('第二个游戏')
        chat.switch_space(other['id'])
        self.assertEqual(chat.transcript(), [])  # the chat itself stays in its space
        mine = chat.memory_for('codex', '日志').text
        self.assertNotIn('我是 Codex，先读日志再下结论', mine)
        self.assertNotIn('别急着下结论', mine)
        self.assertEqual(chapters.search_notes(chat.net, 'codex', '日志'), [])
        chat.switch_space('default')
        self.assertIn('我是 Codex，先读日志再下结论', chat.memory_for('codex', '日志').text)
        self.assertEqual(chapters.search_notes(chat.net, 'codex', '日志')[0][:13], '我记下的 · 别急着下结论')
        self.assertTrue((self.root / 'own-work.db').exists())
        self.assertFalse((self.root / 'own-life.db').exists())  # the life area has its own, untouched by work

    def test_an_isolated_space_keeps_her_page_and_notes_to_itself_both_ways(self):
        # Found in the real-conversation check 2026-10-31: notes crossed into and out of an isolated space.
        chat = self.make({'codex': FakeMember('codex', reply='好的<记忆>[{"种类":"自己","标题":"共用的笔记","内容":"写在普通空间"}]</记忆>')})
        chat.send('随便聊聊')
        chat.caretaker.wait_idle(10)
        sealed = chat.spaces.create('隔离的')
        chat.spaces.set_isolated(sealed['id'])
        chat.switch_space(sealed['id'])
        self.assertEqual(chapters.own_notes(chat.net, 'codex', 5), [])  # nothing comes in
        chapters.add_note(chat.net, 'codex', '只在隔离空间', '不出去')
        chat.switch_space('default')
        self.assertEqual([r['title'] for r in chapters.own_notes(chat.net, 'codex', 5)], ['共用的笔记'])  # nothing goes out

    def test_unverified_legacy_local_page_and_note_remain_in_the_original_container(self):
        from memorynet.net import MemoryNet
        spaces = Spaces(self.root)
        old = MemoryNet(spaces.folder())  # a space from before 2026-10-31: her page and notes inside it
        chapters.take_identity(old, 'claude', '<我是谁>旧的那一页</我是谁>')
        chapters.add_note(old, 'claude', '旧笔记', '写在旧空间里')
        old.db.close()
        chat = self.make({'claude': FakeMember('claude')})
        self.assertEqual(chapters.identity(chat.net, 'claude'), '')
        self.assertFalse(chapters.own_notes(chat.net, 'claude', 5))
        self.assertEqual(chat.net.db.execute('SELECT text FROM identity_pages').fetchone()[0], '旧的那一页')
        self.assertEqual(chat.net.db.execute('SELECT title FROM self_notes').fetchone()[0], '旧笔记')
        chapters.take_identity(chat.net, 'claude', '<我是谁>新的一页</我是谁>')
        own.bind(chat.net, self.root, False, 'default')
        self.assertEqual(chapters.identity(chat.net, 'claude'), '新的一页')
        self.assertFalse(chapters.own_notes(chat.net, 'claude', 5))

    def test_the_space_the_user_was_in_opens_next_time(self):
        chat = self.make({'codex': FakeMember('codex')})
        other = chat.spaces.create('乙')
        chat.switch_space(other['id'])
        chat.send('在乙里说的话')
        chat.caretaker.stop(save=True)
        chat.net.db.close()
        again = GroupChat(members={'codex': FakeMember('codex')}, models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600)
        self.addCleanup(again.net.db.close)
        self.assertEqual(again.space()['name'], '乙')
        self.assertEqual(again.transcript()[0][1], '在乙里说的话')

    def test_no_switching_while_a_member_is_working(self):
        claude = GateMember('claude', ['好'])
        chat = self.make({'claude': claude})
        other = chat.spaces.create('乙')
        worker = threading.Thread(target=chat.send, args=('Claude 慢慢想',), daemon=True)
        worker.start()
        self.assertTrue(claude.entered.wait(5))
        with self.assertRaisesRegex(RuntimeError, '等它们结束再切换'):
            chat.switch_space(other['id'])
        claude.gate.set()
        worker.join(10)
        chat.switch_space(other['id'])
        self.assertEqual(chat.space()['name'], '乙')

    def test_switching_closes_the_old_database_only_under_its_lock(self):
        # Found 2026-11-12: the window's notices read held the net's lock and was mid-query when the switch closed the
        # database without it; sqlite took the whole process down (access violation, no output at all).
        chat = self.make({'codex': FakeMember('codex')})
        other = chat.spaces.create('乙')
        old, held = chat.net, []

        class Watched:  # the old connection, telling whether its closer holds the net's lock
            def __init__(self, db):
                self.db = db

            def __getattr__(self, name):
                return getattr(self.db, name)

            def __enter__(self):
                return self.db.__enter__()

            def __exit__(self, *exc):
                return self.db.__exit__(*exc)

            def close(self):
                free = []

                def try_lock():  # from another thread: the lock is free unless the closer holds it
                    free.append(old.lock.acquire(blocking=False))
                    if free[0]:
                        old.lock.release()
                probe = threading.Thread(target=try_lock)
                probe.start()
                probe.join()
                held.append(not free[0])
                self.db.close()

        old.db = Watched(old.db)
        chat.switch_space(other['id'])
        self.assertEqual(held, [True], '旧空间的数据库在没拿锁时被关掉了')
        self.assertEqual(chat.space()['name'], '乙')


if __name__ == '__main__':
    unittest.main()
