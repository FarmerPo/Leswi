"""The gallery and drawing tasks (user decisions 2026-10-27): pictures apart from memory, 30 days of full images,
thumbnails for good, favourites, a size cap, versions of one drawing, 定稿 into one memory, and drawing it again."""
import os
import pathlib
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import gallery as gallery_module, modes, portable
from memorynet.connectors import CLIConnector
from memorynet.gallery import Gallery
from memorynet.groupchat import GroupChat
from memorynet.net import MemoryNet
from memorynet.protect import default_protector
from memorynet.spaces import Spaces
from test_attachments import PNG
from test_caretaker import FakeModels
from test_draw import DRAW, Drawer
from test_groupchat import FakeMember

DAY = 86400


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class GalleryTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.clock = Clock()
        self.g = Gallery(pathlib.Path(t.name) / 'gallery', default_protector(), thumbnailer=lambda raw: b'THUMB', clock=self.clock)

    def draw(self, n=1, task=None):
        task = task or self.g.start_task('画一条白龙', 1, '画一条白龙')
        return task, [self.g.add(task, 10 + i, [(f'image-{i}.png', PNG)], '一条白龙')[0] for i in range(n)]

    def test_versions_belong_to_one_task_until_it_is_finished_or_left_alone(self):
        task, items = self.draw(3)
        self.assertEqual([i['version'] for i in items], [1, 2, 3])
        self.assertEqual(self.g.open_task()['id'], task)
        self.g.finalize(items[1]['id'])
        self.assertIsNone(self.g.open_task())
        self.g.finalize(items[0]['id'])  # changed its mind: an earlier version is the final one
        self.assertEqual([self.g.item(i['id'])['final'] for i in items], [True, False, False])
        task2, _ = self.draw(1)
        self.clock.now += 3 * 3600
        self.assertIsNone(self.g.open_task())  # left alone for hours: the next drawing is a new task

    def test_thirty_days_then_only_the_thumbnail_and_favourites_stay(self):
        _, (a, b, c) = self.draw(3)
        self.g.set_favorite(b['id'], True)
        self.clock.now += 27 * DAY
        reminded = self.g.maintain()['reminders']
        self.assertEqual(sorted(i['id'] for i in reminded), [a['id'], c['id']])
        self.assertEqual(self.g.maintain()['reminders'], [])  # once
        self.clock.now += 3 * DAY
        self.assertEqual(sorted(self.g.maintain()['expired']), [a['id'], c['id']])
        self.assertEqual(self.g.picture(a['id']), (b'THUMB', 'image/jpeg'))  # the framework stays
        self.assertEqual(self.g.picture(b['id'])[0], PNG)                   # the favourite keeps its picture
        self.assertFalse(self.g._full(a['id']).exists())

    def test_the_size_cap_drops_the_oldest_drafts_first(self):
        _, items = self.draw(4)
        self.g.finalize(items[0]['id'])
        one = self.g._full(items[0]['id']).stat().st_size
        expired = self.g.maintain(cap_bytes=self.g.usage() - one)['expired']
        self.assertEqual(expired, [items[1]['id']])  # the oldest draft, not the older final one

    def test_clean_now_keeps_favourites_and_finals(self):
        _, items = self.draw(3)
        self.g.set_favorite(items[0]['id'], True)
        self.g.finalize(items[1]['id'])
        self.assertEqual(self.g.clean_now(), [items[2]['id']])


class CodexCopiesTests(unittest.TestCase):
    def test_only_folders_made_during_the_call_are_removed(self):
        with tempfile.TemporaryDirectory() as d:
            old = pathlib.Path(d) / 'users-own'
            old.mkdir()
            (old / 'mine.png').write_bytes(PNG)
            time.sleep(1.2)
            since = time.time()
            new = pathlib.Path(d) / 'leswi-call'
            new.mkdir()
            (new / 'x.png').write_bytes(PNG)
            self.assertEqual(CLIConnector.forget_codex_copies(since, root=d), ['leswi-call'])
            self.assertTrue((old / 'mine.png').exists())


class DrawingTaskTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.events = []
        self.drawer = Drawer('codex', reply='画好了：一条白色的龙。')
        self.other = FakeMember('claude', reply='好看')
        self.chat = GroupChat(members={'codex': self.drawer, 'claude': self.other}, models=FakeModels(), spaces=Spaces(self.root),
                              autosave_seconds=3600, on_event=lambda k, d: self.events.append((k, d)), warm_score=0.2)
        self.chat.gallery.thumbnailer = lambda raw: b'THUMB'
        self.chat.start()
        self.addCleanup(lambda: (self.chat.caretaker.stop(save=False), self.chat.net.db.close()))

    def test_ten_changes_one_task_no_scattered_memories_and_one_artwork_when_finished(self):
        self.chat.send('画一条白色的龙', **DRAW)
        for change in ('角不对，改成向后弯', '翅膀再大一点', '背景换成夜晚'):
            self.assertEqual(list(self.chat.send(change, **DRAW)), ['codex'])  # still the same drawing, not the whole group
        self.assertTrue(self.chat.caretaker.wait_idle(30))
        items = self.chat.gallery.all()
        self.assertEqual(sorted(i['version'] for i in items), [1, 2, 3, 4])
        self.assertEqual(len({i['task'] for i in items}), 1)
        self.assertEqual(self.chat.net.db.execute('SELECT count(*) FROM self_notes').fetchone()[0], 0)  # "角不对" leaves no note
        self.assertIn('[画图]', self.drawer.prompts[-1])
        self.assertEqual(self.drawer.images[0][1], PNG)  # each change starts from the previous version
        self.assertEqual(sorted(self.chat.send('这张怎么样？')), ['claude', 'codex'])  # an opinion goes to the group
        project = self.root / 'game'
        project.mkdir()
        self.chat.set_project(project)
        third = next(i for i in items if i['version'] == 3)
        done = self.chat.finalize_picture(third['id'])
        self.assertTrue(pathlib.Path(done['saved_to']).read_bytes() == PNG)
        self.assertTrue(done['saved_to'].startswith(str(project.resolve())))
        # since 2026-10-31 the drawing keeps one summary itself (no card): ten changes, one summary
        summary = self.chat.gallery.state['tasks'][str(third['task'])]['summary']
        self.assertIn('白色的龙（定稿）', summary)
        for asked in ('角不对，改成向后弯', '翅膀再大一点', '背景换成夜晚', '第 3 版'):
            self.assertIn(asked, summary)
        self.assertIn(f'画廊{third["id"]}', self.chat.find_pictures('白色的龙 向后弯'))  # found by it

    def test_drawing_it_again_brings_the_finished_picture_named_in_the_request(self):
        # User decision 2026-10-29: "上次那条龙" is no longer guessed from words. The member finds the number and names it
        # in her drawing request ("参考"); the user's 同意 draws it from that picture.
        self.chat.send('画一条白色的龙', **DRAW)
        item = self.chat.gallery.all()[0]
        self.chat.finalize_picture(item['id'])
        self.drawer.images = []
        self.chat._skill_blocks('claude', [{'技能': '画图', '请求': '再画一条白色的龙', '参考': f"画廊{item['id']}"}], [], None)
        request = next(d for k, d in self.events if k == 'skill_request')
        self.assertEqual(request['references'], [f"画廊{item['id']}"])
        self.chat.answer_skill(request['id'], True)
        self.assertEqual(self.drawer.images[0][1], PNG)
        self.assertIn('带上了申请里写的参考图', ' '.join(d.get('text', '') for k, d in self.events if k == 'notice'))
        self.assertEqual(len({i['task'] for i in self.chat.gallery.all()}), 2)

    def test_thumbnails_travel_with_an_export_but_full_pictures_do_not(self):
        self.chat.send('画一条白色的龙', **DRAW)
        out = self.root / 'me.mnx'
        portable.export(self.chat.net, out, 'passphrase-123')
        target = self.root / 'restored'
        portable.install(out, 'passphrase-123', target, default_protector())
        restored = Gallery(target / 'gallery', default_protector())
        item = restored.all()[0]
        self.assertFalse(item['full'])
        self.assertEqual(restored.picture(item['id']), (b'THUMB', 'image/jpeg'))
        self.assertEqual(list((target / 'gallery').glob(f"{item['id']}.mna")), [])


class RuleTests(unittest.TestCase):
    def test_subject(self):  # the tweak routing was retired 2026-11-10 (tests/retired/drawing_by_words_2026_11_10.py)
        self.assertEqual(modes.subject('帮我画一条白色的龙'), '白色的龙')


if __name__ == '__main__':
    unittest.main()
