"""A companion chat whose companion is not loaded says why, instead of only 「添加成员」 (2026-12-06)."""
import pathlib
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from memorynet.companion import Companion
from memorynet.plugins import Plugins
from memorynet.web import WebApp
from memorynet.web_spaces import SpaceSwitching


class FakePlugins:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return [dict({'type': 'persona', 'problem': ''}, **r) for r in self.rows]


def fake_chat(members, plugins, life=True, space_members=('yao',), kind='single'):
    return types.SimpleNamespace(
        in_life=lambda: life, members=dict.fromkeys(members), plugins=FakePlugins(plugins),
        space=lambda: {'id': 's1', 'name': '瑶', 'life': kind, 'members': list(space_members)})


class LifeAbsentTest(unittest.TestCase):
    def absent(self, chat):
        return SpaceSwitching.life_absent(None, chat)

    def test_unticked_companion_says_so(self):
        found = self.absent(fake_chat([], [{'id': 'yao', 'name': '瑶', 'state': 'off'}]))
        self.assertEqual(found, [{'id': 'yao', 'label': '瑶', 'why': '没有启用', 'plugin': True}])

    def test_changed_card_and_broken_card(self):
        self.assertEqual(self.absent(fake_chat([], [{'id': 'yao', 'name': '瑶', 'state': 'pending'}]))[0]['why'],
                         '角色卡改过，要重新确认')
        broken = self.absent(fake_chat([], [{'id': 'yao', 'name': '瑶', 'state': 'on', 'problem': '读不出'}]))
        self.assertEqual(broken[0]['why'], '角色卡出错：读不出')

    def test_missing_card_uses_chat_name(self):
        found = self.absent(fake_chat([], []))
        self.assertEqual(found, [{'id': 'yao', 'label': '瑶', 'why': '角色卡不在了', 'plugin': False}])

    def test_loaded_companion_and_work_space_say_nothing(self):
        self.assertEqual(self.absent(fake_chat(['yao'], [{'id': 'yao', 'name': '瑶', 'state': 'on'}])), [])
        self.assertEqual(self.absent(fake_chat([], [], life=False)), [])

    def test_group_lists_only_the_missing_one(self):
        chat = fake_chat(['a'], [{'id': 'a', 'name': 'A', 'state': 'on'}, {'id': 'b', 'name': 'B', 'state': 'off'}],
                         space_members=('a', 'b'), kind='group')
        self.assertEqual([x['id'] for x in self.absent(chat)], ['b'])

    def test_unreadable_card_is_broken_not_gone(self):
        """Codex 12-06: a plugin.json that no longer reads leaves no type; it said 「角色卡不在了」 with no way in."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp, 'plugins', 'yao')
            folder.mkdir(parents=True)
            (folder / 'plugin.json').write_text('{broken', encoding='utf-8')
            plugins = Plugins(folder.parent, builtin=pathlib.Path(tmp, 'none'))
            chat = fake_chat([], [])
            chat.plugins = plugins
            found = self.absent(chat)
        self.assertEqual(found[0]['plugin'], True)
        self.assertTrue(found[0]['why'].startswith('角色卡出错：'))


class Model:
    label = 'DeepSeek'

    def __init__(self):
        self.answer = (False, '未登录')

    def status(self):
        return self.answer


class CompanionStatusTest(unittest.TestCase):
    """Codex 12-06: started in the work room, the companion stayed 「检查中」 though her model was known to be signed
    out, and once it was back she still said 「未登录」."""
    def app(self, companions, work=None):
        app = types.SimpleNamespace(login_status={}, hub=types.SimpleNamespace(put=lambda *a: None), rooms=lambda: [],
                                    status_lock=threading.RLock(),
                                    chat=types.SimpleNamespace(companions=companions, work_members=work or {}, members=work or {}))
        app.events = []
        app.hub.put = lambda kind, data: app.events.append((kind, data))
        app.record_status = lambda *a: WebApp.record_status(app, *a)
        app.follow_companions = lambda *a: WebApp.follow_companions(app, *a)
        return app

    def companion(self, base, model='deepseek'):
        return Companion(types.SimpleNamespace(name='瑶', avatar=None, model_member=model), base)

    def test_companion_follows_her_model_both_ways(self):
        model = Model()
        app = self.app({'yao': self.companion(model)})
        app.record_status('deepseek', False, '未登录')
        self.assertEqual(app.login_status['yao'], (False, '未登录'))
        app.record_status('deepseek', True, '已连接')
        self.assertEqual(app.login_status['yao'], (True, '用 DeepSeek 的模型 · 已连接'))
        app.record_status('claude', False, '未登录')  # another model leaves her as she is
        self.assertTrue(app.login_status['yao'][0])

    def test_companion_without_a_model_is_checked_from_the_work_room(self):
        """Codex 12-06: no model to borrow is final; it went through the 3 + 8 second retries of a sign-in check."""
        app = self.app({'yao': self.companion(None)})
        with mock.patch('memorynet.web.threading.Thread') as thread, mock.patch('memorynet.web.time.sleep') as sleep:
            thread.side_effect = lambda target, args, daemon: types.SimpleNamespace(start=lambda: target(*args))
            WebApp.check_members(app)
        self.assertEqual(app.login_status['yao'], (False, '缺少借用的模型'))
        sleep.assert_not_called()

    def test_switched_on_after_her_model_was_checked(self):
        """Codex 12-06: the model was checked while 瑶 was unticked; ticked again she stayed 「检查中」."""
        model = Model()
        app = self.app({})
        app.record_status('deepseek', True, '已连接')
        app.chat.companions = {'yao': self.companion(model)}  # refresh_companions builds a new dict
        app.follow_companions()
        self.assertEqual(app.login_status['yao'], (True, '用 DeepSeek 的模型 · 已连接'))

    def test_model_swapped_follows_the_new_one(self):
        """Codex 12-06: after another model was lent to her, the side bar kept the old model's state."""
        old, new = Model(), Model()
        new.label = 'Claude'
        app = self.app({'yao': self.companion(old)})
        app.record_status('deepseek', True, '已连接')
        app.record_status('claude', False, '未登录')
        app.chat.companions = {'yao': self.companion(new, 'claude')}
        app.follow_companions()
        self.assertEqual(app.login_status['yao'], (False, '未登录'))
        app.record_status('deepseek', True, '已连接')  # the old model no longer speaks for her
        self.assertEqual(app.login_status['yao'], (False, '未登录'))
        app.record_status('claude', True, '已连接')
        self.assertEqual(app.login_status['yao'], (True, '用 Claude 的模型 · 已连接'))

    def test_swapped_to_a_model_not_checked_yet_says_checking(self):
        app = self.app({'yao': self.companion(Model())})
        app.record_status('deepseek', True, '已连接')
        app.chat.companions = {'yao': self.companion(Model(), 'kimi')}
        app.follow_companions()
        self.assertNotIn('yao', app.login_status)
        self.assertEqual(app.events[-1], ('status', {'member': 'yao', 'ok': None, 'text': '检查中…'}))

    def test_model_taken_away_is_final_at_once(self):
        app = self.app({'yao': self.companion(Model())})
        app.record_status('deepseek', True, '已连接')
        app.chat.companions = {'yao': self.companion(None, 'gone')}
        app.follow_companions()
        self.assertEqual(app.login_status['yao'], (False, '缺少借用的模型'))

    def test_answer_asks_her_model_again(self):
        """Codex 12-06: once she had answered, the recheck read her model's last failure again and the red mark stayed."""
        model = Model()
        app = self.app({'yao': self.companion(model)}, work={'deepseek': model})
        app.record_status('deepseek', False, '超时')
        model.answer = (True, '已连接')
        with mock.patch('memorynet.web.threading.Thread') as thread:
            thread.side_effect = lambda target, args, daemon: types.SimpleNamespace(start=lambda: target(*args))
            WebApp.check_members(app, 'yao', waits=())
        self.assertEqual(app.login_status['yao'], (True, '用 DeepSeek 的模型 · 已连接'))
        self.assertEqual(app.login_status['deepseek'], (True, '已连接'))

    def test_late_answer_of_the_old_model_does_not_overwrite(self):
        """Codex 12-06: the old model's answer, already on its way to her old self, came after the new model's state."""
        entered, go = threading.Event(), threading.Event()
        old = self.companion(Model())
        follow = old.follow
        old.follow = lambda *a: (entered.set(), go.wait(5), follow(*a))[2]
        app = self.app({'yao': old})
        late = threading.Thread(target=app.record_status, args=('deepseek', True, '已连接'))
        late.start()
        self.assertTrue(entered.wait(5))
        app.login_status['claude'] = (False, '未登录')
        app.chat.companions = {'yao': self.companion(Model(), 'claude')}  # model swapped meanwhile
        swap = threading.Thread(target=app.follow_companions)
        swap.start()
        time.sleep(0.1)
        go.set()
        late.join(5), swap.join(5)
        self.assertEqual(app.login_status['yao'], (False, '未登录'))

    def test_new_model_answer_just_in_is_not_cleared(self):
        """Codex 12-06: the new model's answer, written while she was being set to 检查中, was cleared again."""
        entered, go = threading.Event(), threading.Event()

        class Status(dict):
            def __contains__(self, key):
                found = dict.__contains__(self, key)
                if key == 'kimi':
                    entered.set(), go.wait(5)
                return found

        app = self.app({'yao': self.companion(Model(), 'kimi')})
        app.login_status = Status()
        swap = threading.Thread(target=app.follow_companions)
        swap.start()
        self.assertTrue(entered.wait(5))
        answer = threading.Thread(target=app.record_status, args=('kimi', True, '已连接'))
        answer.start()
        time.sleep(0.1)
        go.set()
        swap.join(5), answer.join(5)
        self.assertEqual(app.login_status['yao'], (True, '用 DeepSeek 的模型 · 已连接'))


if __name__ == '__main__':
    unittest.main()
