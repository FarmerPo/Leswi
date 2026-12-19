"""Whole exports and companion drafts left by earlier builds."""
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from memorynet import MemoryNet, portable, web, web_guide, web_import, web_spaces
from memorynet.groupchat import GroupChat
from memorynet.plugins import Plugins
from memorynet.spaces import Spaces
from tests.test_caretaker import FakeModels
from tests.test_groupchat import FakeMember
from tests.test_plugins import write_plugin


class CompanionCompatibilityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)

    def test_waiting_for_companion_appearance_blocks_only_its_own_chat(self):
        spaces = Spaces(self.root)
        target = spaces.ensure_single('fish', '大肥鱼')
        other = spaces.ensure_single('cat', '小猫')
        spaces.set_guide({'done': True, 'kind': 'life', 'target': target['id'], 'appearance_pending': ['fish']})
        for space, pending in ((spaces.current(), None), (other, None), (target, {'members': ['fish']})):
            with self.subTest(space=space['id']):
                room = SimpleNamespace(spaces=spaces, space_id=space['id'], in_life=lambda: space.get('kind') == 'life')
                self.assertEqual(web_guide.state(room)['appearance'], pending)
                self.assertEqual(web_spaces.room_awaits_guide(room), bool(pending))

    def test_whole_export_restores_work_active_chats_and_retired_room_originals(self):
        data = self.root / 'data'
        spaces = Spaces(data)
        work = spaces.current()
        single = spaces.ensure_single('fish', '大肥鱼')
        group = spaces.create('群', 'life', life='group', members=['fish', 'cat'])
        retired = {'id': 'shared', 'name': '旧陪伴区', 'folder': 'spaces/shared', 'kind': 'life'}
        spaces.state['spaces'].append(retired)
        spaces.set_current(group['id'])
        card = write_plugin(data, 'fish', {'name': '大肥鱼', 'type': 'persona'}, code=None) / 'persona.md'
        card.write_text('你是大肥鱼。', encoding='utf-8')
        for space in (work, single, retired):
            net = MemoryNet(data / space['folder'])
            try:
                net.record('user', space['name'] + '的原话')
                net.save()
            finally:
                net.db.close()
        current = MemoryNet(data / group['folder'])
        self.addCleanup(current.db.close)
        current.record('user', group['name'] + '的原话')
        target = self.root / 'all.mnx'
        manifest = portable.export_all(spaces, current, target, 'a-long-passphrase')
        self.assertEqual({s['id'] for s in manifest['spaces']}, {s['id'] for s in (work, single, group, retired)})
        other = self.root / 'other'
        portable.install_all(target, 'a-long-passphrase', other, current.protector)
        restored = Spaces(other)
        self.assertEqual(restored.current(), group)
        self.assertEqual({s['id'] for s in restored.lives()}, {single['id'], group['id']})
        with self.assertRaises(KeyError):
            restored.get(retired['id'])
        self.assertEqual((other / card.relative_to(data)).read_bytes(), card.read_bytes())
        for space in (work, single, group, retired):
            net = MemoryNet(other / space['folder'], read_only=True)
            try:
                ids = [row[0] for row in net.db.execute('SELECT id FROM originals')]
                self.assertEqual([r['text'] for r in net.read_original('user', ids, track=False)], [space['name'] + '的原话'])
            finally:
                net.db.close()

    def test_work_onboarding_keeps_and_resumes_companion_drafts_held_by_old_builds(self):
        for kind, in_creation in (('card', True), ('card', False), ('life', False)):
            with self.subTest(kind=kind, in_creation=in_creation):
                data = self.root / f'{kind}-{in_creation}'
                spaces = Spaces(data)
                target = 'default'
                pending = 'pending_card' if kind == 'card' else 'pending_import'
                legacy = {'step': 3, 'draft_kind': 'life', 'importing': True}
                if kind == 'life':
                    folder = write_plugin(data, 'fish', {'name': '大肥鱼', 'type': 'persona', 'model': 'deepseek'}, code=None)
                    (folder / 'persona.md').write_text('你是大肥鱼。', encoding='utf-8')
                    Plugins(data / 'plugins').set_state('fish', True)
                    target = spaces.ensure_single('fish', '大肥鱼')['id']
                    legacy = {'step': 4, 'kind': 'life', 'target': target, 'life_member': 'fish', 'default_decision': 'empty'}
                draft = dict(web_import._ready_stage(kind, '旧草稿'), welcome=True, creation=in_creation, space=target)
                draft.update(payload=draft['id'], files=[], reference=('旧参考图.png', b'fake image'))
                source = web_import._guide_payload_file(spaces, draft['payload'])
                web_import._write_guide_payload(spaces, source, draft)
                original_source = source.read_bytes()
                web_import._store_guide_stage(spaces, draft)
                legacy[pending] = draft['id']
                guide = {'step': 3, 'kind': 'work', 'kept_life_guide': legacy}
                if in_creation:
                    guide['kept_life_creation'] = dict(legacy, kind='life', origin='default', onboarding=True, page='files')
                spaces.set_guide(guide)

                def open_app():
                    return web.WebApp(GroupChat(members={'deepseek': FakeMember('模拟连接器')}, models=FakeModels(),
                                                spaces=Spaces(data)))

                with patch.object(web_guide, 'folder_root', return_value=data / 'Leswi'):
                    app = open_app()
                    try:
                        app.record_status('deepseek', True, '已连接')
                        self.assertIsNone(app.state()['creation'])
                        app.space_action({'do': 'create_start', 'kind': 'work', 'onboarding': True, 'wizard': True})
                        app.space_action({'do': 'create_choose', 'name': '我的项目', 'work': ['deepseek']})
                        state = app.space_action({'do': 'create_finish'})
                        self.assertIsNone(state['welcome'])
                        self.assertTrue(state['creation']['deferred'])
                        finished = app.view.spaces.guide()
                        project = app.view.project()
                    finally:
                        for room in app.rooms():
                            room.close()
                app = open_app()
                try:
                    state = app.state()
                    self.assertIsNone(state['welcome'])
                    self.assertEqual(state['creation'][pending], draft['id'])
                    state = app.space_action({'do': 'create_resume'})
                    self.assertFalse(state['creation'].get('onboarding'))
                    self.assertEqual(app.view.space_id, target)
                    if kind == 'card' and not in_creation:
                        app.space_action({'do': 'create_page', 'page': 'route'})
                    context = {'kind': kind, 'creation': True, 'space': target}
                    restored = app.window_action('import_assistant_open', context)
                    self.assertEqual((restored['id'], restored['reply']), (draft['id'], '旧草稿'))
                    self.assertEqual(restored['reference_name'], '旧参考图.png')
                    self.assertEqual(source.read_bytes(), original_source)
                    if kind == 'life':
                        app.window_action('import_assistant_cancel', dict(context, id=restored['id']))
                        app.space_action({'do': 'create_finish'})
                    else:
                        app.space_action({'do': 'create_cancel'})
                    self.assertEqual(Spaces(data).creation(), {})
                    self.assertEqual(Spaces(data).guide(), finished)
                    work = app.work_room()
                    self.assertEqual((work.space()['name'], work.project()), ('我的项目', project))
                finally:
                    for room in app.rooms():
                        room.close()
