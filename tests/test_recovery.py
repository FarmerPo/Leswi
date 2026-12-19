"""The three ways out of "stuck for good" (user 2026-11-13):

1. a change round stopped halfway, was finished later in an ordinary conversation and reviewed — the "half done" mark
   stayed and held back every publish (build 567 was cleared by hand with release.finish_unfinished);
2. a publish lock written halfway, or one whose owner cannot be named, kept blocking every publish;
3. a ticket a crashed full-suite keeper left behind stopped every full-suite run on this machine (testjobs._active).

Each one is reproduced first, then fixed: nothing is cleared on a guess — the process recorded in the lock or ticket
must be confirmed gone, and the test tree the ticket started must have ended (user's requirement).
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from memorynet import release, testjobs, web
from memorynet.paths import runtime_dir
from test_release import fake_source


def dead_pid():
    """A process number that really existed and has exited (its creation time is gone with it)."""
    proc = subprocess.Popen([sys.executable, '-B', '-c', 'pass'])
    proc.wait(timeout=30)
    return proc.pid


def plain_source(root):
    """A project folder with the layout a change round writes in (release.is_source), small enough to scan quickly:
    these tests are about the bookkeeping, not about copying the real package."""
    src = pathlib.Path(root) / 'source'
    (src / 'memorynet').mkdir(parents=True)
    (src / 'tests').mkdir()
    (src / 'memorynet' / '__init__.py').write_text('', encoding='utf-8')
    (src / 'memorynet' / 'release.py').write_text('CODE = "memorynet"\n', encoding='utf-8')
    (src / 'memorynet' / 'web.py').write_text('# before\n', encoding='utf-8')
    (src / 'tests' / 'test_tiny.py').write_text('import unittest\n', encoding='utf-8')
    return src


class UnfinishedReviewedTests(unittest.TestCase):
    """已经做完并审过: the user himself says it was finished later and who reviewed it, and the block is lifted."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='ls-recovery-')
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)

    def chat_with_half_done(self, members=('codex', 'claude'), real=False):
        from test_build import Base
        from test_caretaker import FakeModels
        from memorynet.groupchat import GroupChat
        case = Base('setUp')
        case.setUp()
        self.addCleanup(case.doCleanups)
        src = fake_source(case.root) if real else plain_source(case.root)
        chat = GroupChat(case.root / 'container', members={m: case.fake(m) for m in members}, models=FakeModels(),
                         autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.release_home = case.root / 'home'
        chat.set_project(src)
        self.events = []
        chat.on_event = lambda kind, data: self.events.append((kind, data))
        outcome = chat._change('codex', '改一下', '把窗口改一下', action=self.breaks_halfway(src))
        chat._cancel('codex').clear()
        return chat, src, outcome['build']['id']

    @staticmethod
    def breaks_halfway(src):
        def work():
            (src / 'memorynet' / 'web.py').write_text('# 改到一半\n', encoding='utf-8')
            raise RuntimeError('断开了')
        return work

    def test_reproduced_first_the_mark_stays_and_holds_the_publish_back(self):
        chat, _, build_id = self.chat_with_half_done()
        held = release.unfinished(chat.release_home)
        self.assertEqual([e['build_id'] for e in held], [build_id])
        with patch.object(release, 'publish_apart') as publish:
            with self.assertRaisesRegex(RuntimeError, '改到一半'):
                chat.publish_held()
        publish.assert_not_called()

    def test_saying_who_reviewed_it_lifts_the_block_and_the_change_goes_out(self):
        chat, src, build_id = self.chat_with_half_done(real=True)  # the real package: this one publishes for real
        answer = chat.finish_unfinished_reviewed(build_id, 'claude')
        self.assertEqual((answer['reviewed_by'], answer['build_id']), ('claude', build_id))
        self.assertEqual(release.unfinished(chat.release_home), [])
        self.assertEqual(chat.unfinished_changes(), [])
        kept = release.unreleased(chat.release_home)
        self.assertEqual([e['build_id'] for e in kept], [build_id])
        self.assertEqual((kept[0]['reviewed_by'], kept[0]['reviewed_how']), ('claude', '用户点“已经做完并审过”'))
        self.assertNotIn('unfinished', kept[0])  # an ordinary held change from now on
        self.assertTrue(any(kind == 'unfinished' and data['items'] == [] for kind, data in self.events))
        self.assertTrue(any('审核人是 claude' in str(data.get('text')) for kind, data in self.events if kind == 'notice'))
        result = release.publish(src, chat.release_home, wait=0)  # the publish still runs every test; it is not held
        self.assertTrue(result['ok'], result)
        self.assertEqual(release.unreleased(chat.release_home), [])

    def test_no_reviewer_means_no_release(self):
        chat, _, build_id = self.chat_with_half_done()
        for said in ('', '   ', None):
            with self.subTest(said=said):
                with self.assertRaisesRegex(ValueError, '要写明是谁审过的'):
                    chat.finish_unfinished_reviewed(build_id, said)
        self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])

    def test_the_one_who_changed_it_cannot_be_the_reviewer(self):
        chat, _, build_id = self.chat_with_half_done()
        with self.assertRaisesRegex(ValueError, '不能写改这处的人自己'):
            chat.finish_unfinished_reviewed(build_id, 'codex')
        with self.assertRaisesRegex(ValueError, '不能写改这处的人自己'):  # the label she shows in the chat counts too
            chat.finish_unfinished_reviewed(build_id, chat.label('codex'))
        self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])

    def test_it_is_not_released_under_a_member_who_is_finishing_it_right_now(self):
        chat, _, build_id = self.chat_with_half_done()
        job = {'ticket': ('claude', None), 'needs': [], 'project': chat.project(), 'unfinished': build_id,
               'done': threading.Event(), 'stopped': threading.Event(), 'ok': False}
        chat.assignment_jobs.append(job)
        try:
            with self.assertRaisesRegex(RuntimeError, '已经有成员在接着做'):
                chat.finish_unfinished_reviewed(build_id, 'claude')
        finally:
            job['done'].set()
            chat.assignment_jobs.clear()
        self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])

    def test_a_round_of_another_space_is_not_released_here(self):
        chat, _, build_id = self.chat_with_half_done()
        elsewhere = [dict(e, space_id='elsewhere') for e in release.unfinished(chat.release_home)]
        with patch.object(release, 'unfinished', return_value=elsewhere):
            with self.assertRaisesRegex(KeyError, '已经处理过了'):
                chat.finish_unfinished_reviewed(build_id, 'claude')
        self.assertEqual([e['build_id'] for e in release.unfinished(chat.release_home)], [build_id])

    def test_one_already_finished_is_refused_the_second_time(self):
        chat, _, build_id = self.chat_with_half_done()
        chat.finish_unfinished_reviewed(build_id, 'claude')
        with self.assertRaisesRegex(KeyError, '已经处理过了'):
            chat.finish_unfinished_reviewed(build_id, 'claude')

    def test_the_check_and_the_lifting_stay_under_the_same_lock(self):
        """Reproduced first (Codex 2026-11-13, two threads): the mark was lifted after the locks were released, so a
        member could register "正在接着做" in between and be left working on a change nobody was held by any more."""
        chat, _, build_id = self.chat_with_half_done()
        real, seen = release.finish_unfinished, {}

        def spy(*args, **kwargs):
            def other():  # a member starting to finish it right now, as 接着做完 does
                seen['free'] = chat.busy_lock.acquire(blocking=False)
                if seen['free']:  # it got in: then the mark must already be gone, or it must see itself registered
                    seen['live'] = chat._unfinished_live(build_id)
                    seen['still_there'] = bool(release.unfinished(chat.release_home))
                    chat.assignment_jobs.append({'ticket': ('claude', None), 'needs': [], 'project': chat.project(),
                                                 'unfinished': build_id, 'done': threading.Event(),
                                                 'stopped': threading.Event(), 'ok': False})
                    chat.busy_lock.release()
            thread = threading.Thread(target=other)
            thread.start()
            thread.join(20)
            return real(*args, **kwargs)
        try:
            with patch.object(release, 'finish_unfinished', spy):
                chat.finish_unfinished_reviewed(build_id, 'claude')
        finally:
            chat.assignment_jobs.clear()
        self.assertIn('free', seen, '用来插进中间的那条线程没有跑起来')
        self.assertFalse(seen['free'], '检查和解除之间放着锁不放：另一个成员能在这时候登记“正在接着做”')
        self.assertEqual(release.unfinished(chat.release_home), [])


class WebRecoveryRouteTests(unittest.TestCase):
    """The three entries the window calls: 已经做完并审过 / 清掉发布锁 / 清掉队列里的票."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='ls-recovery-web-')
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)

    def hub(self, home):
        """WebApp.act without a window: the action table is what these tests are about."""
        app = object.__new__(web.WebApp)
        app.view = type('View', (), {'release_home': home})()
        app.upgrade_info = lambda home=None: {'ok': 'fresh'}
        return app

    def test_the_unfinished_entry_lifts_the_block_through_the_window(self):
        from memorynet.changes import ChangesMixin

        class Room(ChangesMixin):
            def __init__(self, home):
                self.release_home = home
                self.space_id = 'one'
                self.members = {}
                self.busy_lock = threading.RLock()
                self.net = type('Net', (), {'lock': threading.RLock()})()

            def label(self, member):
                return member

            def _unfinished_live(self, build_id):
                return False

            def unfinished_changes(self):
                return []

            def on_event(self, kind, data):
                pass
        release.note_unfinished(self.root, files=['memorynet/web.py'], source='s', member='codex', build_id=7,
                                space_id='one')
        hub = self.hub(self.root)
        hub.view = Room(self.root)
        result = web.WebApp.act(hub, 'unfinished_finished', {'build_id': '7', 'reviewer': 'claude'})
        self.assertEqual(result['reviewed_by'], 'claude')
        self.assertEqual(result['upgrade'], {'ok': 'fresh'})
        self.assertEqual(release.unfinished(self.root), [])
        self.assertEqual(release.unreleased(self.root)[0]['reviewed_by'], 'claude')

    def test_the_lock_entry_clears_only_a_lock_nobody_owns(self):
        self.root.mkdir(exist_ok=True)
        lock = self.root / 'release.lock'
        lock.write_text('{"pid": ', encoding='utf-8')  # cut off while it was written
        result = web.WebApp.act(self.hub(self.root), 'release_lock_clear', {})
        self.assertTrue(result['cleared'])
        self.assertFalse(lock.exists())
        self.assertEqual(result['upgrade'], {'ok': 'fresh'})

    def test_a_lock_nobody_owns_shows_as_blocked_not_as_an_endless_publish(self):
        self.root.mkdir(exist_ok=True)
        (self.root / 'release.lock').write_text('{"pid": ', encoding='utf-8')
        view = type('View', (), {'release_home': self.root, 'sibling': None, 'release_pending': 0,
                                 'unfinished_changes': lambda self: []})()
        app = object.__new__(web.WebApp)
        app.view, app.upgrading, app.release_failed = view, None, None
        info = web.WebApp.upgrade_info(app, self.root)
        self.assertIsNone(info['preparing'], 'a lock nobody owns was shown as a publish in progress')
        self.assertEqual((info['lock']['state'], info['lock']['can_clear']), ('unknown', True))
        self.assertEqual(info['test_queue'], [])

    def test_the_queue_entry_clears_the_ticket_it_names(self):
        calls = []
        hub = self.hub(self.root)
        with patch.object(testjobs, 'clear_stale_tickets', side_effect=lambda names=None: calls.append(names) or names):
            result = web.WebApp.act(hub, 'test_queue_clear', {'tickets': ['0001-dead.ticket']})
        self.assertEqual(calls, [['0001-dead.ticket']])
        self.assertEqual(result['cleared'], ['0001-dead.ticket'])


class PublishLockRecoveryTests(unittest.TestCase):
    """解除发布锁: a lock file cut off, or one naming nobody, blocked every publish for good. It is cleared only after
    the process it names is confirmed gone; a lock whose process still runs is never touched."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='ls-lock-')
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.home = self.root / 'app'
        self.home.mkdir()
        self.lock = self.home / 'release.lock'
        self.enterContext(patch.dict(os.environ, MEMORYNET_RUNTIME=str(runtime_dir())))

    def test_a_lock_cut_off_while_it_was_written_is_named_by_nobody_and_can_be_cleared(self):
        self.lock.write_text('{"pid": ', encoding='utf-8')
        state = release.lock_state(self.home)
        self.assertEqual((state['state'], state['can_clear']), ('unknown', True))
        self.assertIn('读不出', state['why'])
        self.assertTrue(release.publishing(self.home))  # it does block, as it always did
        self.assertFalse(release._take_lock(self.lock), 'a lock nobody can name must never be guessed away')
        self.assertEqual(self.lock.read_text(encoding='utf-8'), '{"pid": ')
        self.assertTrue(release.clear_lock(self.home)['cleared'])
        self.assertFalse(self.lock.exists())
        self.assertFalse(release.publishing(self.home))
        self.assertEqual(release.lock_state(self.home)['state'], 'none')

    def test_a_lock_whose_process_still_runs_is_never_cleared(self):
        self.lock.write_text(json.dumps(release._process_identity(os.getpid())), encoding='utf-8')
        state = release.lock_state(self.home)
        self.assertEqual((state['state'], state['can_clear']), ('running', False))
        self.assertEqual(state['pid'], os.getpid())
        with self.assertRaisesRegex(RuntimeError, '还在运行'):
            release.clear_lock(self.home)
        self.assertTrue(self.lock.exists())

    def test_a_lock_that_cannot_be_read_is_never_cleared(self):
        """Reproduced first (Codex 2026-11-13): a read error was handled as a corrupt file, so a live process's lock
        was removed. Reading failure says nothing about the owner: refuse."""
        self.lock.write_text(json.dumps(release._process_identity(os.getpid())), encoding='utf-8')
        with patch.object(release, '_lock_owner', side_effect=PermissionError(13, '拒绝访问')):
            state = release.lock_state(self.home)
            self.assertEqual((state['state'], state['can_clear']), ('unknown', False))
            self.assertIn('读不出', state['why'])
            with self.assertRaisesRegex(RuntimeError, '读不出发布锁文件'):
                release.clear_lock(self.home)
        self.assertTrue(self.lock.exists())
        self.assertEqual(release.lock_state(self.home)['state'], 'running')  # the owner is still this process

    def test_a_lock_of_a_process_that_ended_is_cleared_and_its_staging_removed(self):
        self.lock.write_text(json.dumps({'pid': dead_pid(), 'started': 1}), encoding='utf-8')
        (self.home / 'release-half-done').mkdir()
        self.assertEqual(release.lock_state(self.home)['state'], 'stale')
        result = release.clear_lock(self.home)
        self.assertTrue(result['cleared'])
        self.assertFalse(self.lock.exists())
        self.assertFalse((self.home / 'release-half-done').exists())
        self.assertEqual(list(self.home.glob('release-*')), [])

    def test_a_publish_waits_on_a_lock_nobody_owns_instead_of_publishing_over_it(self):
        src = fake_source(self.root)
        self.lock.write_text('not json at all', encoding='utf-8')
        result = release.publish(src, self.home, wait=0)
        self.assertEqual((result['ok'], result['stage']), (False, 'lock'))
        self.assertTrue(self.lock.exists())  # nothing was published over an unnamed lock
        self.assertTrue(release.clear_lock(self.home)['cleared'])
        self.assertTrue(release.publish(src, self.home, wait=0)['ok'])

    def test_a_dead_owner_is_taken_over_by_the_next_publish_by_itself(self):
        self.lock.write_text(json.dumps({'pid': dead_pid(), 'started': 1}), encoding='utf-8')
        (self.home / 'release-left-behind').mkdir()
        self.assertTrue(release._take_lock(self.lock))
        try:
            self.assertEqual(json.loads(self.lock.read_text(encoding='utf-8'))['pid'], os.getpid())
            self.assertFalse((self.home / 'release-left-behind').exists())
        finally:
            release._drop_lock(self.lock)
        self.assertFalse(self.lock.exists())


CHILD = '''
import sys
from memorynet.testjobs import full_slot
with full_slot(lambda text: print(text, flush=True), root=sys.argv[1]):
    print('ACQUIRED', flush=True)
    sys.stdin.readline()
print('RELEASED', flush=True)
'''


class WindowDialogsTests(unittest.TestCase):
    """The two new ways out are buttons in the window: 已经做完并审过 in the half-done list, and one place for a lock or
    a queue ticket nobody can clear. The real functions from app.js run here, only the dialog shell is a stand-in."""

    def test_the_buttons_ask_who_reviewed_it_and_clear_the_right_thing(self):
        from memorynet.web import find_edge
        from tests.edge_flags import HEADLESS
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        blocks = source[source.index('function blocksPublish(u)'):source.index('async function doUpgrade()')]
        unfinished = source[source.index('function showUnfinished(u)'):source.index('async function doPublish(u)')]
        script = '''
        const calls = [], notes = [];
        let upgrade = null;
        const $ = id => document.getElementById(id);
        const act = async (name, body) => {
          calls.push([name, body]);
          return {ok: true, reviewed_by: (body || {}).reviewer, label: 'Codex',
            cleared: [(body || {}).tickets ? body.tickets[0] : ''],
            upgrade: {unfinished: [], lock: {state: 'unknown', can_clear: true, why: '锁里记的发布进程还在运行'},
                      test_queue: []}};
        };
        const note = text => notes.push(text), toast = text => notes.push('未做成：' + text);
        const renderUpgrade = () => {}, checkUpgrade = () => {};
        const confirmBox = async () => true, ask = async () => 'claude';
        document.body.innerHTML = '<div id="modal" hidden></div><div id="dialog"></div>';
        const dialog = (html, wire) => { $('dialog').innerHTML = html; $('modal').hidden = false;
          const close = () => { $('modal').hidden = true; $('dialog').innerHTML = ''; }; wire && wire(close); };
        ''' + source[source.index('function esc('):source.index('function escLines(')] + blocks + unfinished + '''
        const tick = () => new Promise(r => setTimeout(r, 200));
        (async () => {
          if (!blocksPublish({lock: {state: 'unknown'}}) || !blocksPublish({test_queue: [{ticket: 'a'}]})
              || blocksPublish({lock: {state: 'running'}, test_queue: []})) throw Error('挡着的判断不对');
          // 已经做完并审过: the name asked for is what is recorded, and an empty name releases nothing.
          upgrade = {unfinished: [{build_id: 7, label: 'Codex', files: ['memorynet/web.py'], here: true, rollback: false, why: ''}]};
          showUnfinished(upgrade);
          const reviewed = $('dialog').querySelector('[data-reviewed]');
          if (!reviewed || !reviewed.textContent.includes('已经做完并审过')) throw Error('没有"已经做完并审过"这个选项');
          reviewed.onclick(); await tick();
          if (calls.length !== 1 || calls[0][0] !== 'unfinished_finished' || calls[0][1].reviewer !== 'claude') throw Error('没有按写的审核人解除：' + JSON.stringify(calls));
          if ($('modal').hidden !== true) throw Error('解除后那个弹窗没有关掉');
          // 发布被挡住了: the lock and the queue ticket each have their own button, with the reason beside them.
          upgrade = {lock: {state: 'unknown', can_clear: true, why: '锁文件里读不出是哪个进程'}, test_queue: [{ticket: '0001-x.ticket', keeper: 42, can_clear: true, why: '它启动的测试进程组已经空了，可以清掉。'}]};
          showBlocked(upgrade);
          const text = $('dialog').textContent;
          if (!text.includes('读不出是哪个进程') || !text.includes('0001-x.ticket') || !text.includes('42')) throw Error('挡住的原因没有写清楚：' + text);
          const ticketBtn = $('dialog').querySelector('[data-ticket="0"]');
          if (!ticketBtn) throw Error('没有"清掉这张票"的按钮：' + $('dialog').innerHTML);
          ticketBtn.onclick(); await tick();
          if (!calls.some(c => c[0] === 'test_queue_clear' && c[1].tickets[0] === '0001-x.ticket')) throw Error('没有清掉那张票：' + JSON.stringify(calls));
          // The service answers with what is still blocked, and the dialog shows it again by itself.
          const lockBtn = $('dialog').querySelector('[data-lock]');
          if (!lockBtn) throw Error('清掉票以后没有重新显示还挡着的锁：' + $('dialog').innerHTML);
          lockBtn.onclick(); await tick();
          if (!calls.some(c => c[0] === 'release_lock_clear')) throw Error('没有清发布锁：' + JSON.stringify(calls));
          // Nothing left blocking: the report says so and no button is offered.
          showBlocked({lock: {state: 'none'}, test_queue: []});
          if ($('dialog').querySelector('[data-lock]') || $('dialog').querySelector('[data-ticket]')) throw Error('没有东西挡着还给了按钮');
          document.body.textContent = 'RECOVERY_DIALOGS_OK';
        })().catch(e => { document.body.textContent = 'FAILED: ' + e.message; });
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-recovery-dialogs-') as folder:
            root = pathlib.Path(folder)
            page = root / 'check.html'
            page.write_text('<meta charset="utf-8"><body><script>' + script + '</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=3000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>RECOVERY_DIALOGS_OK</body>', result.stdout, result.stdout[-1500:])

    def test_the_button_and_the_click_follow_one_order(self):
        """Reproduced first (Codex 2026-11-13): with a half-done change and a lock nobody owns at the same time, the
        button said 发布被挡住了 · 解除 but the click opened the half-done dialog, which has no way to clear the lock.
        Both now ask the same function for the branch, so they cannot drift apart again."""
        from memorynet.web import find_edge
        from tests.edge_flags import HEADLESS
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        panel = source[source.index('let upgrade = null;'):source.index("// A member's change round stopped")]
        unfinished = source[source.index('function showUnfinished(u)'):source.index('async function doPublish(u)')]
        esc = source[source.index('function esc('):source.index('function escLines(')]
        script = '''
        const $ = id => document.getElementById(id);
        const calls = [], notes = [];
        const act = async (name, body) => { calls.push([name, body]); return {ok: true}; };
        const note = text => notes.push(text), toast = text => notes.push('未做成：' + text);
        const ask = async () => 'claude', confirmBox = async () => true;
        const ProgressUI = {release: () => {}, context: () => {}, fetchProgress: () => {}};
        const S = {dev: false};
        document.body.innerHTML = '<button id="upgradeBtn"></button><div id="upgradeProgress">'
          + '<div id="upgradeBar"></div><div id="upgradeText"></div></div><div id="modal" hidden></div><div id="dialog"></div>';
        const dialog = (html, wire) => { $('dialog').innerHTML = html; $('modal').hidden = false;
          const close = () => { $('modal').hidden = true; $('dialog').innerHTML = ''; }; wire && wire(close); };
        ''' + esc + panel + unfinished + '''
        const tick = () => new Promise(r => setTimeout(r, 200));
        const halfDone = [{build_id: 7, label: 'Codex', files: ['memorynet/web.py'], here: true, rollback: true, why: ''}];
        const badLock = {state: 'unknown', can_clear: true, why: '锁文件里读不出是哪个进程'};
        const badTicket = {ticket: '0001-x.ticket', keeper: 42, can_clear: true, why: '它启动的测试进程组已经空了，可以清掉。'};
        const preparing = {index: 1, steps: 3, step: 'tests', step_started: Date.now() / 1000, started: Date.now() / 1000};
        const cases = [
          {name: '改到一半 + 坏锁', u: {unfinished: halfDone, lock: badLock, test_queue: []}, branch: 'blocked', says: '解除'},
          {name: '只有改到一半', u: {unfinished: halfDone, lock: {state: 'none'}, test_queue: []}, branch: 'unfinished', says: '改到一半'},
          {name: '只有坏锁', u: {unfinished: [], lock: badLock, test_queue: []}, branch: 'blocked', says: '解除'},
          {name: '准备中被挡', u: {unfinished: halfDone, lock: {state: 'none'}, test_queue: [badTicket], preparing: preparing},
           branch: 'blocked', says: '解除'},
          {name: '排队中被挡', u: {unfinished: halfDone, queued: true, lock: {state: 'none'}, test_queue: [badTicket]},
           branch: 'blocked', says: '解除'},
          {name: '没通过 + 坏锁', u: {unfinished: [], failed: {stage: 'tests'}, lock: badLock, test_queue: []}, branch: 'blocked', says: '解除'},
          {name: '没通过', u: {unfinished: [], failed: {stage: 'tests'}, lock: {state: 'none'}, test_queue: []}, branch: 'failed', says: '没通过'},
          {name: '只有准备中', u: {unfinished: [], lock: {state: 'none'}, test_queue: [], preparing: preparing},
           branch: 'preparing', says: '正在准备新版本'},
        ];
        (async () => {
          for (const c of cases) {
            upgrade = c.u;
            if (upgradeBranch(upgrade) !== c.branch) throw Error(c.name + '：判断成了 ' + upgradeBranch(upgrade));
            renderUpgrade();
            const b = $('upgradeBtn');
            if (!b.textContent.includes(c.says)) throw Error(c.name + '：按钮写的是「' + b.textContent + '」');
            if (c.branch !== 'blocked' && c.branch !== 'unfinished') continue;
            if (b.disabled) throw Error(c.name + '：按钮被禁用了，点不到');
            b.onclick = () => doUpgrade();
            b.onclick(); await tick();
            if ($('modal').hidden) throw Error(c.name + '：点下去没有反应');
            const text = $('dialog').textContent;
            if (c.branch === 'blocked') {
              if (!text.includes('发布被挡住了')) throw Error(c.name + '：按钮说“被挡住了”，点开的是「' + text.slice(0, 40) + '」');
              if (c.u.lock && c.u.lock.state === 'unknown' && !$('dialog').querySelector('[data-lock]'))
                throw Error(c.name + '：解除弹窗里没有清掉发布锁的按钮');
              if (c.u.test_queue.length && !$('dialog').querySelector('[data-ticket]'))
                throw Error(c.name + '：解除弹窗里没有清掉那张票的按钮');
            } else if (!text.includes('有改到一半的改动')) throw Error(c.name + '：按钮说“改到一半”，点开的是「' + text.slice(0, 40) + '」');
            $('modal').hidden = true; $('dialog').innerHTML = '';
          }
          document.body.textContent = 'RECOVERY_ONE_ORDER_OK';
        })().catch(e => { document.body.textContent = 'FAILED: ' + e.message; });
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-recovery-order-') as folder:
            root = pathlib.Path(folder)
            page = root / 'check.html'
            page.write_text('<meta charset="utf-8"><body><script>' + script + '</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=3000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>RECOVERY_ONE_ORDER_OK</body>', result.stdout, result.stdout[-1500:])

    def test_the_way_out_can_be_reached_while_a_publish_is_preparing_or_queued(self):
        """Reproduced first (Codex 2026-11-13): with a leftover ticket and blocksPublish true, the preparing branch came
        first and disabled the button, so the way out could not be reached at all."""
        from memorynet.web import find_edge
        from tests.edge_flags import HEADLESS
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行窗口脚本')
        source = (pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/app.js').read_text(encoding='utf-8')
        panel = source[source.index('let upgrade = null;'):source.index("// A member's change round stopped")]
        esc = source[source.index('function esc('):source.index('function escLines(')]
        script = '''
        const $ = id => document.getElementById(id);
        const act = async () => ({ok: true, upgrade: {lock: {state: 'none'}, test_queue: []}});
        const note = () => {}, toast = () => {}, confirmBox = async () => true;
        const ProgressUI = {release: () => {}, context: () => {}, fetchProgress: () => {}};
        document.body.innerHTML = '<button id="upgradeBtn"></button><div id="upgradeProgress">'
          + '<div id="upgradeBar"></div><div id="upgradeText"></div></div><div id="modal" hidden></div><div id="dialog"></div>';
        const dialog = (html, wire) => { $('dialog').innerHTML = html; $('modal').hidden = false;
          const close = () => { $('modal').hidden = true; $('dialog').innerHTML = ''; }; wire && wire(close); };
        ''' + esc + panel + '''
        const tick = () => new Promise(r => setTimeout(r, 200));
        const blocked = {version: '0.1.100', lock: {state: 'unknown', can_clear: true, why: '锁文件里读不出是哪个进程'},
                         test_queue: [{ticket: '0001-x.ticket', keeper: 42, can_clear: true, why: '它启动的测试进程组已经空了，可以清掉。'}]};
        (async () => {
          for (const state of [{preparing: {index: 1, steps: 3, step: 'tests', step_started: Date.now() / 1000,
                                            started: Date.now() / 1000}}, {queued: true}]) {
            upgrade = Object.assign({}, blocked, state);
            renderUpgrade();
            const b = $('upgradeBtn');
            if (b.disabled) throw Error('正在准备或排队时，解除入口被禁用了：' + b.textContent + ' / ' + b.title);
            if (!b.textContent.includes('解除')) throw Error('没有给出解除入口：' + b.textContent);
            b.onclick = () => doUpgrade();
            b.onclick(); await tick();
            if ($('modal').hidden) throw Error('点了解除入口没有打开弹窗');
            if (!$('dialog').textContent.includes('发布被挡住了')) throw Error('打开的不是解除弹窗');
            if (!$('dialog').querySelector('[data-lock]') || !$('dialog').querySelector('[data-ticket="0"]'))
              throw Error('解除弹窗里少了清掉锁或票的按钮：' + $('dialog').innerHTML);
          }
          document.body.textContent = 'RECOVERY_PREPARING_OK';
        })().catch(e => { document.body.textContent = 'FAILED: ' + e.message; });
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-recovery-preparing-') as folder:
            root = pathlib.Path(folder)
            page = root / 'check.html'
            page.write_text('<meta charset="utf-8"><body><script>' + script + '</script>', encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                     '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                                     '--dump-dom', '--virtual-time-budget=3000', page.as_uri()],
                                    capture_output=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            self.assertIn('<body>RECOVERY_PREPARING_OK</body>', result.stdout, result.stdout[-1500:])


class QueueTicketRecoveryTests(unittest.TestCase):
    """解除队列里的票: while a crashed keeper's ticket is there, testjobs._active refuses to admit any full-suite run on
    this machine. It is cleared only after the process it names is confirmed gone and its test tree is confirmed empty."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix='ls-queue-recovery-')
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name) / 'queue'
        self.root.mkdir()

    def ticket(self, data, name='0001-left.ticket'):
        path = self.root / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
        return path

    def ended_job(self):
        """A job object that really existed and is gone now, as a keeper's test tree is once it ended."""
        name = 'Local\\LeswiRecoveryGone-' + uuid.uuid4().hex
        job = testjobs._WinJob(name)
        job.close()  # no process inside: the object goes away with its last handle
        return name

    @unittest.skipUnless(os.name == 'nt', 'Windows job objects')
    def test_reproduced_first_the_ticket_stops_the_whole_queue_until_it_is_cleared(self):
        path = self.ticket({'keeper': dead_pid(), 'job': self.ended_job()})
        with self.assertRaisesRegex(RuntimeError, '尚未确认子树结束'):
            testjobs._active(self.root)
        items = testjobs.stale_tickets(self.root)
        self.assertEqual([(i['ticket'], i['alive'], i['can_clear']) for i in items], [(path.name, False, True)])
        self.assertTrue(path.exists(), 'nothing is cleared without the user asking')
        self.assertEqual(testjobs.clear_stale_tickets(self.root, [path.name]), [path.name])
        self.assertFalse(path.exists())
        self.assertEqual(testjobs._active(self.root), [])
        with testjobs.full_slot(write=lambda text: None, root=self.root):
            self.assertEqual(len(list(self.root.glob('*.ticket'))), 1)  # the new run really was admitted
        self.assertEqual(list(self.root.glob('*.ticket')), [])

    def test_a_ticket_its_keeper_still_holds_is_running_not_left_over(self):
        path = self.ticket({'keeper': os.getpid()})
        with path.open('r+b') as stream:
            testjobs._lock(stream, False)  # as a live keeper holds it: queued or running
            self.assertEqual(testjobs.stale_tickets(self.root), [])
            self.assertEqual(testjobs.clear_stale_tickets(self.root), [])
            with self.assertRaisesRegex(RuntimeError, '还在排队或正在跑'):
                testjobs.clear_stale_tickets(self.root, [path.name])
            self.assertEqual(testjobs._active(self.root), [path])
        self.assertTrue(path.exists())

    def test_a_ticket_that_names_no_test_tree_is_refused_with_what_to_do_by_hand(self):
        """Old tickets (only a process number) and records cut off while they were written say nothing about the
        children: clearing them would be a guess, so they are refused and told how to remove them by hand
        (Codex 2026-11-13: a running child was released this way)."""
        legacy = json.dumps({'keeper': dead_pid()})
        for body, why in ((legacy, '旧格式'), ('{"keeper": 4242, "sta', '切断了'), ('4242', '切断了')):
            with self.subTest(body=body):
                path = self.ticket(body)
                items = testjobs.stale_tickets(self.root)
                self.assertEqual([i['can_clear'] for i in items], [False], items)
                self.assertIn(why, items[0]['why'])
                self.assertIn(path.name, items[0]['why'])  # says which file to delete by hand
                self.assertIn('手动删掉', items[0]['why'])
                with self.assertRaisesRegex(RuntimeError, '手动删掉'):
                    testjobs.clear_stale_tickets(self.root, [path.name])
                self.assertTrue(path.exists())
                path.unlink()

    @unittest.skipUnless(os.name == 'nt', 'Windows job objects')
    def test_a_ticket_without_a_usable_keeper_is_refused_but_never_cleared(self):
        """Reproduced first (Codex 2026-11-13): a ticket whose keeper was missing, null, a string or a float skipped the
        holder check altogether, so its test tree name alone decided — and a tree that is gone meant "clear it", with
        nobody having looked at any process. The record's fields are checked before anything else is believed."""
        gone = self.ended_job()  # a job that really existed and is gone: on the tree alone this would read as clearable
        # Also numbers no keeper can write (Codex 2026-11-13, third review): 0 and below, and past a Windows process
        # number (DWORD) — 2**32 passed "positive integer" and the system call cut it down to 0, "no such process".
        for body in ({'job': gone}, {'keeper': None, 'job': gone}, {'keeper': '4242', 'job': gone},
                     {'keeper': 4242.0, 'job': gone}, {'keeper': True, 'job': gone},
                     {'keeper': 0, 'job': gone}, {'keeper': -4, 'job': gone},
                     {'keeper': 2 ** 32, 'job': gone}, {'keeper': 2 ** 40, 'job': gone}):
            with self.subTest(body=body):
                path = self.ticket(body)
                items = testjobs.stale_tickets(self.root)
                self.assertEqual([i['can_clear'] for i in items], [False], items)
                self.assertIn('没有记下是哪个进程', items[0]['why'])
                self.assertIn('手动删掉', items[0]['why'])  # and how to get out by hand
                self.assertIn(path.name, items[0]['why'])
                with self.assertRaisesRegex(RuntimeError, '手动删掉'):
                    testjobs.clear_stale_tickets(self.root, [path.name])
                self.assertTrue(path.exists(), '一张没有可用进程号的票被清掉了')
                path.unlink()

    @unittest.skipUnless(os.name == 'nt', 'process start times are Windows')
    def test_a_ticket_without_a_usable_start_time_is_not_taken_as_a_reused_number(self):
        """Same family (Codex 2026-11-13): a start time that is not a number differs from every real one, so the ticket
        read as "that number was reused by another program", the holder check was skipped — and with this process still
        running, its ended test tree cleared it."""
        gone = self.ended_job()
        # Also start times no process can have (Codex 2026-11-13, third review): negative, zero, or past the 64-bit
        # FILETIME range; each differs from every real one and so read as "the number was reused".
        for stamp in ('soon', None, 1.5, -1, 0, 2 ** 63, 2 ** 64):
            with self.subTest(stamp=stamp):
                body = {'keeper': os.getpid(), 'job': gone}
                if stamp is not None:
                    body['stamp'] = stamp
                path = self.ticket(body)
                items = testjobs.stale_tickets(self.root)
                self.assertEqual([i['can_clear'] for i in items], [False], items)
                self.assertIn('没记下它是什么时候启动的', items[0]['why'])
                self.assertIn('手动删掉', items[0]['why'])
                with self.assertRaisesRegex(RuntimeError, '手动删掉'):
                    testjobs.clear_stale_tickets(self.root, [path.name])
                self.assertTrue(path.exists(), '认不出是不是同一个进程，却把票清掉了')
                path.unlink()

    def test_a_ticket_that_names_nothing_stops_the_queue_instead_of_being_deleted(self):
        """Reproduced first (Codex 2026-11-13): an empty or half-written ticket was deleted by _active while a process
        of its tree was still running. Nothing is removed there on a guess any more."""
        for name, body in (('0001-empty.ticket', ''), ('0002-cut.ticket', '{"keeper": 4242, "sta'),
                           ('0003-legacy.ticket', '4242')):
            with self.subTest(name=name):
                path = self.ticket(body, name)
                with self.assertRaisesRegex(RuntimeError, '尚未确认子树结束'):
                    testjobs._active(self.root)
                self.assertTrue(path.exists(), '一张没写出内容的票被自动删掉了，队列就自己放开了')
                path.unlink()

    def test_a_lease_whose_first_write_fails_takes_its_ticket_away(self):
        """Nothing was started under that lease, so nothing can be running behind it: it is removed instead of stopping
        every full-suite run on this machine (Codex 2026-11-13)."""
        real = pathlib.Path.open

        class Broken:
            def __init__(self, opened):
                self.opened = opened

            def __getattr__(self, name):
                return getattr(self.opened, name)

            def write(self, data):
                raise OSError('磁盘满了')

        def opened(self, mode='r', *args, **kwargs):
            stream = real(self, mode, *args, **kwargs)
            return Broken(stream) if mode == 'x+b' else stream

        with patch.object(pathlib.Path, 'open', opened):
            with self.assertRaises(OSError):
                with testjobs._local_slot(lambda text: None, self.root, guarded=True):
                    pass
        self.assertEqual(list(self.root.glob('*.ticket')), [])
        with testjobs._local_slot(lambda text: None, self.root, guarded=True):  # and the next one is admitted at once
            self.assertEqual(len(list(self.root.glob('*.ticket'))), 1)

    def test_the_record_is_never_truncated_before_the_new_one_is_in(self):
        """Reproduced first (Codex 2026-11-13): mark() cut the ticket to zero and then wrote, so a failed write left an
        empty ticket. The record is now rewritten in place and only then cut to size."""
        path = self.ticket(json.dumps({'keeper': 11, 'stamp': 22, 'job': 'Local\\LeswiLong-' + 'x' * 40}))

        class Cut:
            def __init__(self, opened):
                self.opened = opened

            def __getattr__(self, name):
                return getattr(self.opened, name)

            def write(self, data):
                self.opened.write(data[:3])
                raise OSError('写票时被切断了')

        with path.open('r+b') as opened:
            with self.assertRaises(OSError):
                testjobs._write_record(Cut(opened), b'{"keeper": 33, "stamp": 44}')
        after = path.read_bytes()
        self.assertTrue(after.startswith(b'{"k'), after)  # a cut-off record still reads as a record, not as a lease
        self.assertGreater(len(after), 0, '写之前就把票截空了')

    @unittest.skipUnless(os.name == 'nt', 'process start times and job objects are Windows')
    def test_a_number_reused_by_another_program_still_has_its_test_tree_checked(self):
        """Reproduced first (Codex 2026-11-13): a number reused by another program skipped the tree check, and the
        ticket was cleared while one process of its test tree was still running."""
        name = 'Local\\LeswiReused-' + uuid.uuid4().hex
        job = testjobs._WinJob(name)
        self.addCleanup(job.close)
        proc = testjobs._TreePopen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'], jobs=[job],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(job.stop)
        deadline = time.monotonic() + 15
        while not job.active() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(job.active(), 'the test tree never started')
        # This process is alive, but it is not that keeper: its number was reused (the recorded start time differs).
        path = self.ticket({'keeper': os.getpid(), 'stamp': 1, 'job': name})
        items = testjobs.stale_tickets(self.root)
        self.assertEqual([(i['tree'], i['can_clear']) for i in items], [('running', False)], items)
        with self.assertRaisesRegex(RuntimeError, '还有 1 个进程在跑'):
            testjobs.clear_stale_tickets(self.root, [path.name])
        self.assertTrue(path.exists())
        job.stop()
        self.assertEqual([(i['tree'], i['can_clear']) for i in testjobs.stale_tickets(self.root)], [('ended', True)])
        self.assertEqual(testjobs.clear_stale_tickets(self.root), [path.name])

    def test_a_process_that_cannot_be_looked_at_is_never_taken_as_gone(self):
        """Reproduced first (Codex 2026-11-13): access denied was reported as "no such process", so a live keeper's
        ticket was clearable. Not being able to look is not evidence of anything."""
        path = self.ticket({'keeper': 4242, 'job': 'Local\\LeswiIgnored'})
        with patch.object(testjobs, '_open', side_effect=PermissionError(13, '拒绝访问')):
            items = testjobs.stale_tickets(self.root)
            self.assertEqual([i['can_clear'] for i in items], [False], items)
            self.assertIn('没查到', items[0]['why'])
            with self.assertRaisesRegex(RuntimeError, '没查到'):
                testjobs.clear_stale_tickets(self.root, [path.name])
        self.assertTrue(path.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows job objects')
    def test_a_test_tree_that_cannot_be_looked_at_is_never_taken_as_ended(self):
        """Reproduced first (Codex 2026-11-13): every failure to open the job object was read as "the tree ended"."""
        path = self.ticket({'keeper': dead_pid(), 'job': 'Local\\LeswiDenied-' + uuid.uuid4().hex})
        denied = OSError(5, '拒绝访问')
        denied.winerror = 5
        with patch.object(testjobs, '_WinJob', side_effect=denied):
            items = testjobs.stale_tickets(self.root)
            self.assertEqual([i['can_clear'] for i in items], [False], items)
            self.assertIn('没打开', items[0]['why'])
            with self.assertRaisesRegex(RuntimeError, '没打开'):
                testjobs.clear_stale_tickets(self.root, [path.name])
        self.assertTrue(path.exists())

        class Uncounted:
            def __init__(self, *args, **kwargs):
                pass

            def active(self):
                raise OSError(5, '拒绝访问')

            def close(self):
                pass
        with patch.object(testjobs, '_WinJob', Uncounted):
            self.assertEqual([i['can_clear'] for i in testjobs.stale_tickets(self.root)], [False])
        self.assertTrue(path.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows job objects')
    def test_its_test_tree_still_running_is_refused_until_it_is_empty(self):
        import uuid
        name = 'Local\\LeswiRecoveryTest-' + uuid.uuid4().hex
        job = testjobs._WinJob(name)
        self.addCleanup(job.close)
        proc = testjobs._TreePopen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'], jobs=[job],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(job.stop)
        deadline = time.monotonic() + 15
        while not job.active() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(job.active(), 'the test tree never started')
        path = self.ticket({'keeper': dead_pid(), 'job': name})
        items = testjobs.stale_tickets(self.root)
        self.assertEqual([(i['tree'], i['can_clear']) for i in items], [('running', False)])
        with self.assertRaisesRegex(RuntimeError, '还有 1 个进程在跑'):
            testjobs.clear_stale_tickets(self.root, [path.name])
        self.assertTrue(path.exists())
        job.stop()
        items = testjobs.stale_tickets(self.root)
        self.assertEqual([(i['tree'], i['can_clear']) for i in items], [('ended', True)])
        self.assertEqual(testjobs.clear_stale_tickets(self.root), [path.name])

    @unittest.skipUnless(os.name == 'nt', 'the keeper runs on Windows')
    def test_a_live_keeper_writes_who_it_is_and_which_tree_it_started(self):
        env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', **{testjobs._SLOT_ENV: ''})
        proc = subprocess.Popen([sys.executable, '-B', '-u', '-c', CHILD, str(self.root)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', env=env,
                                cwd=str(pathlib.Path(__file__).resolve().parents[1]))
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(timeout=20),
                                 proc.stdin.close(), proc.stdout.close()))

        def line():
            got = proc.stdout.readline().strip()
            self.assertTrue(got, 'the keeper exited without a word: ' + str(proc.poll()))
            return got
        self.assertIn('已取得全机', line())
        self.assertEqual(line(), 'ACQUIRED')
        tickets = list(self.root.glob('*.ticket'))
        self.assertEqual(len(tickets), 1)
        # Byte 0 is locked by the keeper, so the record is read from the byte after it (the lock is the point).
        with tickets[0].open('rb') as stream:
            stream.seek(1)
            written = json.loads(b'{' + stream.read())
        # The ticket is written by the keeper process (a child of the executor), naming itself and its Windows job.
        self.assertIsInstance(written['keeper'], int)
        self.assertNotEqual(written['keeper'], os.getpid())
        self.assertIsInstance(written['stamp'], int)
        self.assertTrue(written['job'].startswith('Local\\LeswiSuite-'), written)
        self.assertEqual(testjobs.stale_tickets(self.root), [])  # a live keeper is not a leftover ticket
        proc.stdin.write('\n')
        proc.stdin.flush()
        self.assertEqual(line(), 'RELEASED')
        self.assertEqual(proc.wait(timeout=30), 0)
        self.assertEqual(list(self.root.glob('*.ticket')), [])


if __name__ == '__main__':
    unittest.main()
