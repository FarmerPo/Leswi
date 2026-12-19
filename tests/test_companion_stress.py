"""Offline coverage for the isolated clock, fixture, and real-window bubble measurement."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
import importlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from memorynet import chat_import, chat_sources, net, paths, web
from memorynet.accounting import Accounting
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from tests.test_caretaker import FakeModels
from tests.test_chat_import import reading_note
from tests.test_companion import Model
from tests.test_import_assistant import virtual_biography_reply
from tools import companion_test_clock, run_companion_stress, start_blank_leswi
from tools.companion_stress_edge import browser, wait_for
from tools.companion_stress_fixture import HOLDOUT, ORIGINAL, export


class CompanionStressTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.local = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='companion-stress-'))).resolve()
        self.data = self.local / 'AIWorkbench' / start_blank_leswi.COMPANION_TEST / 'local' / 'AIWorkbench' / 'MemoryNet-new'
        self.data.mkdir(parents=True)
        stack.enter_context(patch.object(paths, 'APP_DATA', self.data))

    def install(self):
        self.stack.enter_context(patch.object(web.WebApp, 'window_action', web.WebApp.window_action))
        self.stack.enter_context(patch.object(Accounting, 'send', Accounting.send))
        for name in companion_test_clock.CLOCK_MODULES:
            module = importlib.import_module('memorynet.' + name)
            for attr in ('time', 'datetime'):
                if hasattr(module, attr):
                    self.stack.enter_context(patch.object(module, attr, getattr(module, attr)))
        companion_test_clock.install(web, self.data)

    def test_clock_offsets_original_timestamps_and_survives_reopen(self):
        wrong = self.local / 'AIWorkbench' / 'MemoryNet-new'
        with self.assertRaisesRegex(ValueError, '独立'):
            companion_test_clock.install(web, wrong)
        path = self.data / 'companion-stress-clock.txt'
        clock = companion_test_clock.Clock(path)
        later = clock.now() + 2 * 86400
        clock.advance(later)
        reopened = companion_test_clock.Clock(path)
        self.assertAlmostEqual(reopened.now(), later, delta=2)
        with self.assertRaisesRegex(ValueError, '向前'):
            reopened.advance(later - 1)
        self.assertLess(datetime.now().timestamp(), reopened.now() - 86400)
        # A fresh test process reads the offset before it binds the app's dated modules.
        self.install()
        self.assertAlmostEqual(datetime.fromisoformat(net._now()).timestamp(), later, delta=2)

    def test_synthetic_wechat_preview_preserves_large_record_and_holdouts(self):
        end = date(2026, 11, 30)
        raw, count, chars = export(end)
        found, warnings = chat_sources.inspect([('两年微信.jsonl', raw)], {})
        self.assertFalse(warnings)
        room, = found.values()
        self.assertEqual(len(room['messages']), count)
        self.assertEqual({r['speaker'] for r in room['messages']}, {'用户', '林穗'})
        self.assertGreater(chars, 300_000)
        self.assertEqual((datetime.fromisoformat(room['messages'][-1]['timestamp'])
                          - datetime.fromisoformat(room['messages'][0]['timestamp'])).days, 730)
        self.assertTrue(all(held.encode() not in raw for _, held in HOLDOUT))

    def test_default_and_custom_days_only_check_fixtures_offline(self):
        with patch.object(run_companion_stress, 'Copy') as copy, \
             patch.object(run_companion_stress, 'browser') as browser_call, \
             redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            self.assertEqual(run_companion_stress.main([]), 0)
            self.assertEqual(run_companion_stress.main(['--days', '9']), 0)
            with self.assertRaises(SystemExit) as invalid:
                run_companion_stress.main(['--days', '6'])
        self.assertEqual(invalid.exception.code, 2)
        copy.assert_not_called()
        browser_call.assert_not_called()
        self.assertIn('导入 1043 条，留出 100 条，逐日观察 7 天', output.getvalue())
        self.assertIn('逐日观察 9 天', output.getvalue())

    def test_record_import_uses_only_the_approved_main_file(self):
        run = run_companion_stress.Run(Mock(), None, Mock())
        run.copy.act.side_effect = [{'imports': [{'turns': 1043}]}, {'original': ''}]
        with patch.object(run, 'create', return_value=({'text': ''}, {'saved': 1})) as create, \
             patch.object(run, 'turn', return_value='嗯'), patch.object(run, 'grade'), \
             patch.object(run, 'relationship_checks'), patch.object(run, 'organize_records'), patch.object(run, 'long_chat'):
            self.assertTrue(run.import_records())
        self.assertEqual(run.copy.act.call_args_list[0].args, ('chat_import_status',))
        fixture = Path(__file__).parent / 'fixtures' / 'lin_sui_chat.jsonl'
        self.assertEqual(create.call_args.args[2], fixture.read_bytes())
        self.assertEqual(create.call_args.kwargs, {'expected_count': 1043})

    def test_record_organization_estimates_before_starting_and_checks_saved_progress(self):
        run = run_companion_stress.Run(Mock(), None, Mock())
        run.space, run.member = 'room', 'member'
        run.copy.clock.return_value = {'busy': False}
        run.copy.act.side_effect = [
            {'id': 'source'}, {'speakers': [{'name': '用户'}, {'name': '林穗'}]},
            {'id': 'estimate'}, {'id': 'import'},
            {'imports': [{'id': 'import', 'state': 'done', 'done': 7, 'total': 7}]},
        ]

        run.organize_records('原话'.encode())

        preview, select, plan, start, status = run.copy.act.call_args_list
        scope = {'space': 'room', 'member': 'member'}
        self.assertEqual(preview.args, ('chat_import_preview',))
        self.assertEqual(preview.kwargs, {**scope, 'name': run_companion_stress.LIN_SUI_MAIN, 'text': '原话'})
        self.assertEqual(select.args, ('chat_import_select',))
        self.assertEqual(plan.args, ('chat_import_plan',))
        self.assertEqual(plan.kwargs, {**scope, 'id': 'source', 'ordinal': 0, 'speaker': '林穗', 'user': '用户'})
        self.assertEqual(start.args, ('chat_import_start',))
        self.assertEqual(start.kwargs, {**scope, 'id': 'source', 'plan': 'estimate', 'organize': True})
        self.assertEqual(status.args, ('chat_import_status',))
        self.assertTrue(run.report.check.call_args.args[1])

    def test_cross_days_advances_each_calendar_day_using_the_copy_clock(self):
        clock = companion_test_clock.Clock(self.data / 'clock.txt')
        dates = []

        def clock_call(action, **body):
            if action == 'advance':
                clock.advance(body['at'])
                dates.append(datetime.fromtimestamp(body['at']))
            return {'now': clock.now(), 'busy': False, 'reason': '安静'}

        def evidence():
            now = datetime.fromtimestamp(clock.now())
            return {'day': now.date().isoformat(), 'last_ping': None, 'pacing': {'unanswered': 0},
                    'diary': '日记' if now.hour == 23 else '', 'experiences': ['当天的事'],
                    'identity': '开始' if len(dates) <= 1 else '结束'}

        run = run_companion_stress.Run(Mock(), None, run_companion_stress.Report(self.local))
        run.copy.clock.side_effect = clock_call
        with patch.object(run, 'turn', return_value='嗯'), patch.object(run, 'grade'), \
             patch.object(run, 'evidence', side_effect=evidence), patch.object(run, 'state', return_value={'avatar_members': []}), \
             redirect_stdout(io.StringIO()):
            run.cross_days(9)
        start = dates[0].date()
        self.assertEqual(dates[1:-1], [datetime.combine(start + timedelta(days=i), datetime.min.time())
                                      .replace(hour=hour, minute=5) for i in range(1, 10) for hour in (9, 23)])
        self.assertEqual(dates[-1].date(), start + timedelta(days=10))
        self.assertIn(('准备 · 跨天 · 连续 9 天', '通过'), [(name, result) for name, result, _ in run.report.checks])

    def test_cleanup_only_removes_the_prepared_copy_after_a_failed_start(self):
        workbench = self.local / 'AIWorkbench'
        (workbench / 'MemoryNet-new' / 'app' / 'runtime' / 'vendor').mkdir(parents=True)
        root = workbench / run_companion_stress.STRESS_FOLDER
        unowned_key = 'a' * 32
        unowned = root / unowned_key
        unowned.mkdir(parents=True)
        with patch.dict(os.environ, LOCALAPPDATA=str(self.local)), \
             patch.object(start_blank_leswi.subprocess, 'call', side_effect=OSError('模拟启动中断')), \
             redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            self.assertEqual(run_companion_stress.main(['--prepare']), 1)
            created, = [item for item in root.iterdir() if item.is_dir() and item != unowned]
            profile = created / 'AIWorkbench' / start_blank_leswi.COMPANION_TEST
            (profile / '测试证据.jsonl').touch()
            with patch.object(run_companion_stress, 'run_stress', side_effect=OSError('模拟实跑中断')) as run:
                self.assertEqual(run_companion_stress.main(['--run', '--copy', created.name, '--days', '9']), 1)
            run.assert_called_once_with(profile, 9)
            self.assertEqual(run_companion_stress.main(['--cleanup', '../MemoryNet-new']), 1)
            self.assertEqual(run_companion_stress.main(['--cleanup', unowned_key]), 1)
            with patch.object(run_companion_stress.Path, 'is_junction', lambda path: path == profile):
                self.assertEqual(run_companion_stress.main(['--cleanup', created.name]), 1)
            self.assertTrue(profile.exists())
            real_remove = run_companion_stress.shutil.rmtree

            def remove(path):
                self.assertIn(f'将删除本次测试目录 {path}', output.getvalue())
                real_remove(path)

            with patch.object(run_companion_stress.shutil, 'rmtree', side_effect=OSError('模拟文件暂时占用')):
                self.assertEqual(run_companion_stress.main(['--cleanup', created.name]), 1)
            with patch.object(run_companion_stress.shutil, 'rmtree', side_effect=remove):
                self.assertEqual(run_companion_stress.main(['--cleanup', created.name]), 0)
        self.assertFalse(created.exists())
        self.assertTrue(unowned.exists())
        self.assertTrue(self.data.exists())
        self.assertTrue((workbench / 'MemoryNet-new').exists())

    def test_cleanup_signals_running_copy_and_waits_for_launcher(self):
        workbench = self.local / 'AIWorkbench'
        (workbench / 'MemoryNet-new' / 'app' / 'runtime' / 'vendor').mkdir(parents=True)
        root = workbench / run_companion_stress.STRESS_FOLDER
        started = threading.Event()
        completed = []

        def child(_command, *, cwd, env):
            Path(env['LESWI_RELAUNCH']).touch()
            started.set()
            wait_for(Path(env['LESWI_STRESS_STOP']).exists, 5, '未收到清理退出信号。')
            self.assertTrue(cwd.exists())
            return 0

        def prepare():
            completed.append(run_companion_stress.main(['--prepare']))

        with patch.dict(os.environ, LOCALAPPDATA=str(self.local)), \
             patch.object(start_blank_leswi.subprocess, 'call', side_effect=child) as process, \
             redirect_stdout(io.StringIO()):
            worker = threading.Thread(target=prepare)
            worker.start()
            try:
                self.assertTrue(started.wait(5))
                created, = [item for item in root.iterdir() if item.is_dir()]
                self.assertEqual(run_companion_stress.main(['--cleanup', created.name]), 0)
            finally:
                worker.join(6)
        process.assert_called_once()
        self.assertEqual(completed, [0])
        self.assertFalse(created.exists())

    def test_window_creates_roles_and_projects_bubbles_on_edge(self):
        edge = run_companion_stress.find_edge()
        if not edge:
            self.skipTest('本机没有 Edge。')
        self.install()
        reply_once = []

        class ScreenModel(Model):
            def send(self, prompt, cancelled=None, **options):
                if '写今天的一篇日记' in prompt:
                    return '今天把旧围巾缝好了。'
                if reply_once:
                    reply = reply_once.pop(0)
                    if isinstance(reply, Exception):
                        raise reply
                    return reply
                return '我在这里。\n楼下的猫刚刚叫了一声。\n我给你留了一盏灯。'

        chat = GroupChat(spaces=Spaces(self.data), members={'deepseek': ScreenModel()},
                         models=FakeModels(), autosave_seconds=3600)
        self.stack.callback(chat.close)
        chat.spaces.set_guide({'done': True})
        for name in ('proactive', 'topics', 'self_life', 'typing_typos'):
            chat.pulse.features(name, False)
        chat.start()
        app = web.WebApp(chat, companion_test=True)
        app.login_status['deepseek'] = (True, '替身')
        app.upgrade_info = lambda: {'version': '测试', 'unreleased': 0}
        url = urlsplit(app.serve())
        def stop_server():
            app.server.shutdown()
            app.server.server_close()
            if app._homenet:
                app._homenet.close()
            if app._home:
                app._home.close()

        self.stack.callback(stop_server)
        stopped = threading.Event()

        def tick():
            while not stopped.wait(.25):
                app.view.life_delivery_tick()

        worker = threading.Thread(target=tick, daemon=True)
        worker.start()
        self.stack.callback(lambda: (stopped.set(), worker.join(5)))
        self.stack.enter_context(patch.object(run_companion_stress, 'wait_for',
                                               lambda test, seconds, *a, **k: wait_for(test, min(seconds, 30), *a, **k)))
        (self.data / 'window.json').write_text(json.dumps({'port': url.port,
            'token': parse_qs(url.query)['t'][0], 'pid': os.getpid()}), encoding='utf-8')
        debug = browser(edge, self.local / 'headless', self.stack)
        report = run_companion_stress.Report(self.local)
        run = run_companion_stress.Run(run_companion_stress.Copy(self.data), debug, report)
        run.open_page()
        run.next_morning()

        def draft(_store, _member, _base, prompt, *_args, **_kwargs):
            if prompt.startswith('起草虚拟角色的角色卡和生平'):
                return virtual_biography_reply()
            if prompt.startswith((chat_import.chat_drafting.READ_GUIDE, chat_import.chat_drafting.WRITE_GUIDE)):
                return reading_note(prompt, '{"name":"林穗","text":"听闻川讲完。"}')
            return '{"reply":"我先看看已有记录。"}'

        with patch.object(chat_import.Imports, 'send', side_effect=draft):
            _, result = run.create('virtual', ORIGINAL, portrait=True)
        self.assertTrue(result['reference_saved'])
        debug.evaluate("note('上一轮未能回答：旧错误', 'error')")
        reply_once.append('一条短消息。')
        text = run.turn('晚上冷吗？', capture=True)
        self.assertIn('留了一盏灯', text)
        self.assertIn(('准备 · 气泡逐条显示', '通过', '该条消息实际出现的气泡数 [1, 2, 3]。'), report.checks)
        self.assertEqual(len([row for row in report.checks if '气泡逐条显示' in row[0]]), 1)
        self.assertGreaterEqual(len(list(self.local.glob('*气泡.png'))), 3)
        reply_once.append(ValueError('模拟回复失败'))
        with patch.object(run_companion_stress, 'wait_for',
                          lambda test, _seconds, *a, **k: wait_for(test, 15, *a, **k)):
            self.assertIsNone(run.case('回复报错', run.turn, '请处理这一轮。'))
        self.assertEqual(report.checks[-1][:2], ('回复报错', '未通过'))
        self.assertIn('未能回答：模拟回复失败', report.checks[-1][2])
        now = datetime.fromtimestamp(run.copy.clock('read')['now'])
        run.advance(now.replace(hour=23, minute=5))
        self.assertEqual(wait_for(lambda: run.evidence()['diary'], 20, '日记没有随虚拟时钟触发。'),
                         '今天把旧围巾缝好了。')
        run.copy.act('companion_features', name='proactive', on=True, space=run.space)
        unanswered = []
        for _ in range(4):
            run.next_morning()
            run.copy.clock('outreach')
            unanswered.append(run.evidence()['pacing']['unanswered'])
        self.assertEqual(unanswered, [1, 2, 3, 3])
        run.copy.act('companion_features', name='proactive', on=False, space=run.space)
        run.next_morning()
        raw, _count, _chars = export(date(2026, 11, 30))
        with patch.object(chat_import.Imports, 'send', side_effect=draft):
            _, imported = run.create('records', '按聊天记录起草林穗。', raw)
        self.assertEqual(imported['saved'], 1)
        run.next_morning()
        raw, count, _ = run_companion_stress.lin_sui_records()
        with patch.object(chat_import.Imports, 'send', side_effect=draft):
            _, imported = run.create('records', '按聊天记录起草林穗。', raw, expected_count=count)
        self.assertEqual(imported['saved'], 1)

    def test_three_single_bubble_replies_leave_reopen_unmeasured(self):
        report = run_companion_stress.Report(self.local)
        run = run_companion_stress.Run(None, None, report)
        with patch.object(run, '_turn', return_value=('一条消息。', 1)) as reply:
            self.assertEqual(run.turn('先说几句。', reopen=True), '一条消息。')
        self.assertEqual(reply.call_count, 3)
        self.assertEqual(report.checks, [('准备 · 进程重开续发', '待评审', '三轮都没有多气泡回复，本项未测。')])

    def test_reopen_measures_the_entire_pending_reply(self):
        pending = {'original': 1, 'shown': 1, 'count': 3, 'due': 0}
        for delivered in (2, 3):
            with self.subTest(delivered=delivered):
                copy, edge = Mock(), Mock()
                copy.clock.return_value = {'now': 0}
                edge.evaluate.side_effect = lambda expression: (
                    {'samples': []} if 'stressSamples.splice' in expression else delivered)
                report = run_companion_stress.Report(self.local)
                run = run_companion_stress.Run(copy, edge, report)
                run.member = 'role'
                row = {'id': 1, 'member': run.member, 'session': '', 'text': '回来了。',
                       'bubbles': ['第一句。', '第二句。', '第三句。'][:delivered]}
                with patch.multiple(run, rows=Mock(side_effect=[[], [row], [row]]), busy=Mock(return_value=False),
                                    evidence=Mock(side_effect=[{'pending': pending}, {'pending': None}]),
                                    reopen=Mock()):
                    self.assertEqual(run.turn('回来继续说。', reopen=True), '回来了。')
                    run.reopen.assert_called_once_with(pending, [])
                self.assertEqual(report.checks[-1][1], '通过' if delivered == 3 else '未通过')


if __name__ == '__main__':
    unittest.main()
