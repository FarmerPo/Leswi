"""Slips between the life area and the work group (roadmap 29, MEETING.md): only the slip crosses, the meeting book
is neither side's memory, the day's count survives reopening, and a slip only moves forward, once."""
import json
import pathlib
import sys
import tempfile
import time
import unittest
from threading import Thread

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet import meet

SLIP = {'需求': '一套拍水表情', '找谁': 'Codex', '完成标准': '能在生活区直接发'}
BACK = {'交了什么': '六张拍水表情', '怎么用': '聊天时写表情名就能发'}


class SlipTests(unittest.TestCase):
    def test_reading_a_request_keeps_the_three_fields_only(self):
        reply = '我想要点新表情。<来访请求>' + json.dumps(SLIP, ensure_ascii=False) + '</来访请求>'
        self.assertEqual(meet.read_request(reply, 0), SLIP)
        self.assertIsNone(meet.read_request(reply, meet.DAILY))  # the day's slips are used up
        extra = dict(SLIP, 记忆='用户昨天说她很累')
        self.assertIsNone(meet.read_request('<来访请求>' + json.dumps(extra, ensure_ascii=False) + '</来访请求>', 0))

    def test_reading_a_delivery_wants_exactly_one_card_with_its_two_fields(self):
        card = '<交货单>' + json.dumps(BACK, ensure_ascii=False) + '</交货单>'
        self.assertEqual(meet.read_delivery('做好了。' + card), BACK)
        self.assertIsNone(meet.read_delivery(card + card))
        self.assertIsNone(meet.read_delivery('<交货单>{"交了什么":"x"}</交货单>'))
        self.assertIsNone(meet.read_delivery('<交货单>{"交了什么":"x","怎么用":"y","讨论":"z"}</交货单>'))
        self.assertIsNone(meet.read_delivery('`<交货单>' + json.dumps(BACK, ensure_ascii=False) + '</交货单>`'))  # an example
        self.assertIsNone(meet.read_delivery(None))

    def test_the_work_side_gets_the_slip_and_her_name_nothing_else(self):
        entry = {'id': 1, 'member': 'dafeiyu', 'slip': dict(SLIP), 'state': 'working', 'task': 7}
        brief = meet.work_brief(entry, '大肥鱼')
        for value in SLIP.values():
            self.assertIn(value, brief)
        self.assertIn('生活区的大肥鱼', brief)
        self.assertIn('<交货单>', brief)

    def test_her_why_line_is_her_own_optional_and_kept_on_the_slip(self):
        mine = dict(SLIP, 为什么想要='下雨天拍水最开心')
        reply = '<来访请求>' + json.dumps(mine, ensure_ascii=False) + '</来访请求>'
        self.assertEqual(meet.read_request(reply, 0), mine)
        self.assertEqual(meet.read_request('<来访请求>' + json.dumps(dict(SLIP, 为什么想要='  '), ensure_ascii=False)
                                           + '</来访请求>', 0), SLIP)  # left empty: the slip still goes
        for bad in ('长' * (meet.WHY_MAX + 1), 7, None):
            with self.subTest(bad=bad):
                card = '<来访请求>' + json.dumps(dict(SLIP, 为什么想要=bad), ensure_ascii=False) + '</来访请求>'
                self.assertIsNone(meet.read_request(card, 0))
        self.assertIn('为什么想要', meet.companion.visit_how(2))
        with tempfile.TemporaryDirectory() as folder:
            book = meet.Book(pathlib.Path(folder) / 'meet.json')
            self.assertEqual(book.ask('dafeiyu', mine)['slip'], mine)
            self.assertEqual(book.ask('dafeiyu', SLIP)['slip'], SLIP)
            self.assertIsNone(book.ask('dafeiyu', dict(SLIP, 为什么想要='长' * (meet.WHY_MAX + 1))))

    def test_the_life_side_sees_progress_and_delivery_not_the_work_job(self):
        entry = {'id': 1, 'member': 'dafeiyu', 'slip': dict(SLIP), 'state': 'delivered', 'task': 7,
                 'delivery': dict(BACK), 'working_at': 1.0}
        view = meet.life_view(entry)
        self.assertEqual(set(view), {'id', 'slip', 'state', 'delivery'})


class BookTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.file = pathlib.Path(t.name) / 'meet.json'
        self.book = meet.Book(self.file)

    def test_three_a_day_counted_on_disk(self):
        now = time.time()
        for _ in range(meet.DAILY):
            self.assertTrue(self.book.ask('dafeiyu', SLIP, now))
        reopened = meet.Book(self.file)  # Leswi closed and opened again
        self.assertEqual(reopened.used_today('dafeiyu', now), meet.DAILY)
        self.assertIsNone(reopened.ask('dafeiyu', SLIP, now))
        self.assertTrue(reopened.ask('nuomi', SLIP, now))  # counted per companion
        self.assertTrue(reopened.ask('dafeiyu', SLIP, now + 86400))  # a new day

    def test_a_declined_slip_still_used_the_days_quota(self):
        now = time.time()
        first = self.book.ask('dafeiyu', SLIP, now)
        self.book.move(first['id'], 'declined')
        self.assertEqual(self.book.used_today('dafeiyu', now), 1)

    def test_only_the_slip_is_written(self):
        self.assertIsNone(self.book.ask('dafeiyu', dict(SLIP, 心情='难过')))
        self.assertIsNone(self.book.ask('dafeiyu', dict(SLIP, 需求='  ')))
        self.assertIsNone(self.book.ask('dafeiyu', dict(SLIP, 需求='长' * 301)))
        self.assertFalse(self.file.exists())

    def test_a_slip_moves_forward_once_and_never_arrives_early(self):
        entry = self.book.ask('dafeiyu', SLIP)
        with self.assertRaises(ValueError):
            self.book.move(entry['id'], 'delivered', delivery=BACK)  # not before the user's yes and the work
        self.assertTrue(self.book.move(entry['id'], 'working', task=7))
        self.assertFalse(self.book.move(entry['id'], 'working', task=8))  # a retry changes nothing
        self.assertEqual(self.book.get(entry['id'])['task'], 7)
        self.assertEqual([s['id'] for s in self.book.open()], [entry['id']])
        with self.assertRaises(ValueError):
            self.book.move(entry['id'], 'delivered')  # "到了" needs the delivery slip
        with self.assertRaises(ValueError):
            self.book.move(entry['id'], 'told')
        self.assertTrue(self.book.move(entry['id'], 'delivered', delivery=BACK))
        self.assertFalse(meet.Book(self.file).move(entry['id'], 'delivered', delivery=BACK))  # after reopening too
        self.assertEqual(self.book.open(), [])
        self.assertTrue(self.book.move(entry['id'], 'told'))
        mine = self.book.of('dafeiyu')
        self.assertEqual((mine[0]['state'], mine[0]['delivery']), ('told', BACK))
        self.assertNotIn('task', mine[0])
        with self.assertRaises(KeyError):
            self.book.move(99, 'working')
        with self.assertRaises(ValueError):
            self.book.move(entry['id'], 'gone')

    def test_a_damaged_book_is_preserved_and_blocks_new_slips(self):
        entry = self.book.ask('dafeiyu', SLIP)
        for broken in ('不是 JSON', '{}', '[]'):
            with self.subTest(broken=broken):
                self.file.write_text(broken, encoding='utf-8')
                for action in (self.book.open, lambda: self.book.used_today('dafeiyu'),
                               lambda: self.book.ask('dafeiyu', SLIP),
                               lambda: self.book.move(entry['id'], 'working')):
                    with self.assertRaises(ValueError):
                        action()
                    self.assertEqual(self.file.read_text(encoding='utf-8'), broken)

    def test_invalid_delivery_cannot_mark_a_slip_delivered(self):
        entry = self.book.ask('dafeiyu', SLIP)
        self.book.move(entry['id'], 'working')
        before = self.file.read_bytes()
        for value in ('', '   ', None, 7, {}, '长' * 301):
            for key in BACK:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError):
                        self.book.move(entry['id'], 'delivered', delivery=dict(BACK, **{key: value}))
                    self.assertEqual(self.file.read_bytes(), before)


class Doer:
    """A work member who may change files and run commands; records what it was sent."""
    can_change_files = can_run_commands = True

    def __init__(self, label):
        self.label, self.prompts = label, []

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(str(prompt))
        return '好的。'

    def status(self):
        return True, '可用'


class CardTests(unittest.TestCase):
    """Roadmap 30, changed 2026-11-06 (user: no roadmap around it): her slip becomes a card (three fields word for word,
    cost, where it goes); one 确定 starts the doer's own change round under the usual permission rules, with no second
    member reviewing it; 不送 and 改一下再送; 做不了 hands it back."""
    PRIVATE = '我今天被老板骂了，好难过'

    def setUp(self):
        from unittest.mock import patch
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        from test_caretaker import FakeModels
        from test_companion import Model, write_persona
        from memorynet.groupchat import GroupChat
        from memorynet.spaces import Spaces
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        # Single scripted requests. Burst timing is exercised in test_two_rooms.
        self.enterContext(patch('memorynet.companion_rhythm.QUIET_SECONDS', 0))
        self.project = self.root / 'leswi'
        self.project.mkdir()
        write_persona(self.root)
        self.model = Model(['好呀，我想要一套拍水表情。<来访请求>' + json.dumps(SLIP, ensure_ascii=False) + '</来访请求>'])
        self.codex, self.claude = Doer('Codex'), Doer('Claude')
        self.work = GroupChat(members={'codex': self.codex, 'claude': self.claude, 'deepseek': self.model},
                              models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600).start()
        for name in ('topics', 'self_life', 'diary', 'typing_typos'):
            self.work.pulse.features(name, False)
        self.addCleanup(lambda: (self.work.caretaker.stop(save=False), self.work.net.db.close()))
        self.work.members['deepseek'].can_change_files = False
        self.work.plugins.set_state('dafeiyu', True)
        self.work.refresh_companions()
        self.work.set_project(self.project)
        self.life = self.work.room(self.work.spaces.single_of('dafeiyu')['id'])
        self.life.caretaker.start()
        self.addCleanup(lambda: (self.life.caretaker.stop(save=False), self.life.net.db.close()))
        self.events = []
        for room in (self.work, self.life):
            room.on_event = lambda kind, data: self.events.append((kind, data))
        self.offer = patch.object(self.work, '_offer_build')
        self.offered = self.offer.start()
        self.addCleanup(self.offer.stop)

    def ask(self):
        result = self.life.send(self.PRIVATE + '，想要点新表情')
        cards = [d for k, d in self.events if k == 'slip_request']
        return result, cards

    def test_her_slip_is_a_card_word_for_word_and_nothing_crosses_before_yes(self):
        result, cards = self.ask()
        self.assertEqual(result['dafeiyu']['text'], '好呀，我想要一套拍水表情。')  # the block is not in her answer
        self.assertIn('今天还能递 3 张', self.model.prompts[-1][0])
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card['slip'], SLIP)
        self.assertEqual((card['cost'], card['where']), (meet.companion.SLIP_COST, meet.companion.SLIP_WHERE))
        self.assertEqual(card['left'], meet.DAILY - 1)
        self.assertEqual([c['id'] for c in self.life.slip_requests()], [card['id']])
        self.assertEqual(self.work.assignment_jobs, [])
        self.offered.assert_not_called()
        self.assertEqual(self.codex.prompts + self.claude.prompts, [])
        reopened = meet.Book(self.root / 'meet.json')  # the card is on disk: there again after reopening Leswi
        self.assertEqual([s['state'] for s in reopened.open()], ['asked'])

    def test_one_yes_calls_the_doer_once_with_the_slip_only(self):
        _, cards = self.ask()
        sid = cards[0]['id']
        out = self.life.answer_slip(sid, True)
        self.assertEqual(out, {'state': 'working', 'doer': 'codex'})  # 找谁 Codex taken as a wish
        member, what, text = self.offered.call_args.args[:3]
        self.assertEqual(member, 'codex')
        for value in SLIP.values():
            self.assertIn(value, text)
        self.assertIn('<做不了>', text)
        self.assertNotIn('老板', text + what)  # nothing of the life chat
        job = self.offered.call_args.kwargs['job']
        self.assertEqual((job['slip'], job['project']), (sid, self.work.project()))
        self.assertNotIn('confirmed', job)  # the usual permission rules decide whether a card asks first
        entry = self.life.meetings.get(sid)
        self.assertEqual((entry['state'], entry['doer'], entry['project']), ('working', 'codex', self.work.project()))
        self.assertEqual(self.life.slip_requests(), [])
        with self.assertRaises(ValueError):
            self.life.answer_slip(sid, True)  # a second click does nothing
        self.assertEqual(self.offered.call_count, 1)  # one round; no reviewer is called after it

    def test_a_slip_round_follows_the_usual_permission_rules(self):
        from unittest.mock import patch
        self.offer.stop()
        self.codex.max_power = False  # a switch of her own, off: the usual card asks first
        _, cards = self.ask()
        with patch('memorynet.groupchat.threading.Thread') as worker:
            self.life.answer_slip(cards[0]['id'], True)
        self.assertFalse(worker.called)
        self.assertEqual([r['member'] for r in self.work.build_requests.values()], ['codex'])
        self.codex.max_power = True  # maximum permissions: it starts at once, no card
        self.model.replies = ['<来访请求>' + json.dumps(SLIP, ensure_ascii=False) + '</来访请求>']
        _, cards = self.ask()
        with patch('memorynet.groupchat.threading.Thread') as worker:
            self.life.answer_slip(cards[-1]['id'], True)
        self.assertTrue(worker.called)
        self.assertEqual(len(self.work.build_requests), 1)
        self.offer.start()

    def test_no_and_edit_then_send(self):
        _, cards = self.ask()
        self.life.answer_slip(cards[0]['id'], False)
        self.assertEqual(self.life.meetings.get(cards[0]['id'])['state'], 'declined')
        self.assertEqual(self.work.assignment_jobs, [])
        self.assertEqual(self.life.meetings.used_today('dafeiyu'), 1)  # it still used one of the day's three
        self.model.replies = ['<来访请求>' + json.dumps(SLIP, ensure_ascii=False) + '</来访请求>']
        _, cards = self.ask()
        edited = dict(SLIP, 需求='一套拍水表情，六张就够')
        for bad in (dict(edited, 心情='难过'), dict(edited, 需求=' '), {'需求': 'x'}):
            with self.assertRaises(ValueError):
                self.life.answer_slip(cards[-1]['id'], True, bad)
        self.assertEqual(self.life.meetings.get(cards[-1]['id'])['slip'], SLIP)
        self.life.answer_slip(cards[-1]['id'], True, edited)
        self.assertEqual(self.life.meetings.get(cards[-1]['id'])['slip'], edited)
        self.assertIn('六张就够', self.offered.call_args.args[2])

    def test_three_a_day_then_she_is_told_and_no_card(self):
        for _ in range(meet.DAILY):
            self.life.meetings.ask('dafeiyu', SLIP)
        _, cards = self.ask()
        self.assertEqual(cards, [])
        self.assertIn('用完', self.model.prompts[-1][0])
        notices = [d['text'] for k, d in self.events if k == 'notice']
        self.assertTrue(any('没有递出' in n and '用完' in n for n in notices))
        self.assertIn('没有递出', self.life.notices_block('dafeiyu'))

    def test_without_a_work_project_the_card_waits(self):
        _, cards = self.ask()
        self.work.remove_project(self.work.project())
        with self.assertRaises(RuntimeError):
            self.life.answer_slip(cards[0]['id'], True)
        self.assertEqual(self.life.meetings.get(cards[0]['id'])['state'], 'asked')
        self.assertEqual(self.work.assignment_jobs, [])

    def test_slip_web_action_validates_answers_and_sends_user_edits(self):
        from memorynet import web
        app = web.WebApp.__new__(web.WebApp)
        app.view = self.life
        _, cards = self.ask()
        sid = cards[0]['id']
        for body in ({'id': sid, 'accept': 'false'}, {'id': True, 'accept': True},
                     {'id': sid, 'accept': False, 'slip': SLIP}):
            with self.assertRaises(ValueError):
                app.act('slip_answer', body)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'asked')
        edited = dict(SLIP, 需求='六张拍水表情')
        result = app.act('slip_answer', {'id': sid, 'accept': True, 'slip': edited})
        self.assertTrue(result['ok'])
        self.assertEqual((result['state'], result['slips']), ('working', []))
        self.assertEqual(self.life.meetings.get(sid)['slip'], edited)
        with self.assertRaises(ValueError):
            app.act('slip_answer', {'id': sid, 'accept': True})
        self.assertEqual(self.offered.call_count, 1)

    def test_out_of_scope_is_handed_back_and_nothing_is_delivered_after(self):
        _, cards = self.ask()
        sid = cards[0]['id']
        self.life.answer_slip(sid, True)
        job = self.offered.call_args.kwargs['job']
        block = '<做不了>{"原因":"要装新依赖"}</做不了>'
        raw, problems = self.work._take_cannot('deepseek', '不行。' + block)
        self.assertEqual(raw, '不行。')
        self.assertTrue(problems)  # not the round of a slip
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        self.work.busy['codex'] = entry = {'since': 0, 'slip': sid}
        raw, problems = self.work._take_cannot('codex', '超出范围了。' + block)
        self.assertEqual((raw, problems), ('超出范围了。', []))
        kept = self.life.meetings.get(sid)
        self.assertEqual((kept['state'], kept['reason']), ('failed', '要装新依赖'))
        self.work._free('codex', entry)
        job['ok'] = True  # her round itself went through: the slip stays handed back, nobody is called again
        self.work._finish_assignment(job)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'failed')
        self.assertEqual(self.offered.call_count, 1)

    def test_a_reason_in_plain_words_is_taken_and_an_empty_one_is_not(self):
        _, cards = self.ask()
        sid = cards[0]['id']
        self.life.answer_slip(sid, True)
        self.work.busy['codex'] = {'since': 0, 'slip': sid}
        _, problems = self.work._take_cannot('codex', '<做不了>{"原因":" "}</做不了>')
        self.assertTrue(problems)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        _, problems = self.work._take_cannot('codex', '<做不了>要跑安装命令</做不了>')
        self.assertEqual(problems, [])
        self.assertEqual(self.life.meetings.get(sid)['reason'], '要跑安装命令')


PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32  # enough for the signature check; never opened as a picture


class Now(Thread):
    """Run the worker inline while preserving Thread initialization for threading.Timer."""
    def start(self):
        self.run()


class DeliveryTests(unittest.TestCase):
    """Roadmap 31, changed 2026-11-06: the goods wait until the doer's round has finished well, then skills go into
    the life library only and stickers into her sticker book; she tells the user herself; a failed install retries
    into the same library and never says "到了" early; a round that does not finish closes the slip with why."""
    SECRET = '暗号是蓝鲸四十七'
    PRIVATE = '我跟你说个秘密，' + SECRET
    setUp = CardTests.setUp
    ask = CardTests.ask

    def start_slip(self):
        _, cards = self.ask()
        sid = cards[0]['id']
        self.life.answer_slip(sid, True)
        (self.project / 'art').mkdir()
        (self.project / 'art' / 'splash.png').write_bytes(PNG)
        return sid, self.offered.call_args.kwargs['job']

    def goods(self, skill='拍水', sticker='art/splash.png'):
        return ('做好了。<交货单>' + json.dumps(BACK, ensure_ascii=False) + '</交货单>'
                + '<新技能>' + json.dumps({'名称': skill, '说明': '怎么拍水', '内容': '先拍左手再拍右手'}, ensure_ascii=False) + '</新技能>'
                + '<交表情>' + json.dumps({'名称': '拍水', '文件': sticker}, ensure_ascii=False) + '</交表情>')

    def round(self, member, sid, reply):
        """The doer's round of the slip (sid None: an ordinary round), as _finish takes its goods."""
        self.work.busy[member] = entry = {'since': 0, 'slip': sid}
        self.work._cancel(member).clear()
        raw = self.work._take_goods(member, reply)
        self.work._free(member, entry)
        return raw

    def finish(self, job, ok=True):
        """Her round is over (_continue_job): done well or not."""
        from unittest.mock import patch
        job['ok'] = ok
        with patch('memorynet.groupchat.threading.Thread', Now):
            self.work._finish_assignment(job)

    def in_work_library(self, name):
        work = self.work.work_skills
        return (any(s['name'] == name for s in work.all()) or (work.folder / name).exists()
                or name in work.prompt_block() or name in self.work.skills.prompt_block())

    def test_goods_wait_for_the_round_then_go_into_the_life_area_and_she_tells_the_user(self):
        from memorynet import skills as skill_blocks
        sid, job = self.start_slip()
        raw = self.round('codex', sid, self.goods())
        self.assertEqual(raw, '做好了。')  # the blocks are taken out of the reply
        self.assertEqual(skill_blocks.split(raw)[2], [])  # so no <新技能> reaches the work library through it
        entry = self.life.meetings.get(sid)
        self.assertEqual(entry['state'], 'working')  # kept, not installed, before the round is over
        self.assertEqual(entry['goods']['delivery'], BACK)
        self.assertIsNone(self.work.life_skills.find('拍水'))
        self.assertEqual(self.life.sticker_book('dafeiyu').names(), [])
        self.assertFalse(self.in_work_library('拍水'))
        (self.project / 'art' / 'splash.png').write_bytes(b'not a png any more')  # what was handed in is kept aside
        self.model.replies = ['你要的拍水表情和做法都到啦！']
        self.finish(job)
        entry = self.life.meetings.get(sid)
        self.assertEqual((entry['state'], entry['delivery']), ('told', BACK))
        self.assertEqual(self.work.life_skills.find('拍水')['state'], 'on')
        self.assertFalse(self.in_work_library('拍水'))
        self.assertEqual(self.life.sticker_book('dafeiyu').get('拍水'), PNG)
        told = self.model.prompts[-1][0]  # she was the one to say it, from what came back only
        self.assertIn(BACK['交了什么'], told)
        self.assertIn('自己告诉用户', told)
        with self.life.net.lock:
            said = [self.life.net.care_original_text(r[0]) for r in
                    self.life.net.db.execute("SELECT id FROM originals WHERE speaker='ai' AND session='proactive'")]
        self.assertIn('你要的拍水表情和做法都到啦！', said)
        self.assertFalse(self.work._goods_folder().exists() and any(self.work._goods_folder().iterdir()))
        # her next life prompt lists the skill from her own library
        self.model.replies = ['好呀。']
        self.life.send('在吗')
        self.assertIn('[你的技能] 拍水', self.model.prompts[-1][0])
        self.assertNotIn('[递单到了]', self.model.prompts[-1][0])  # told once

    def test_a_round_that_did_not_finish_closes_the_slip_with_why(self):
        sid, job = self.start_slip()
        self.round('codex', sid, self.goods())
        job['reason'] = '本棒有未合回文件或合回情况未能核实。'
        self.finish(job, ok=False)
        entry = self.life.meetings.get(sid)
        self.assertEqual(entry['state'], 'failed')
        self.assertIn('未合回', entry['reason'])
        self.assertIsNone(self.work.life_skills.find('拍水'))
        self.assertEqual(len(self.model.prompts), 1)  # she was not told anything came
        # a stopped round says so
        self.model.replies = ['<来访请求>' + json.dumps(SLIP, ensure_ascii=False) + '</来访请求>']
        _, cards = self.ask()
        self.life.answer_slip(cards[-1]['id'], True)
        stopped = self.offered.call_args.kwargs['job']
        stopped['stopped'].set()
        self.finish(stopped, ok=False)
        self.assertIn('用户停止了', self.life.meetings.get(cards[-1]['id'])['reason'])

    def test_a_slip_cut_off_by_closing_leswi_is_closed_when_it_opens_again(self):
        sid, job = self.start_slip()
        job['shutdown'] = True  # what closing Leswi does (stop_round(clear_requests=False))
        self.finish(job, ok=False)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        self.work.resume_slips()  # switching spaces: something may still be running, nothing is closed
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        self.work.resume_slips(at_start=True)
        entry = self.life.meetings.get(sid)
        self.assertEqual(entry['state'], 'failed')
        self.assertIn('关闭 Leswi', entry['reason'])

    def test_a_failed_install_is_retried_into_the_life_library_and_says_nothing_early(self):
        from unittest.mock import patch
        sid, job = self.start_slip()
        self.round('codex', sid, self.goods())
        with patch.object(self.work.life_skills, 'add_from_member', side_effect=OSError('磁盘忙')):
            self.finish(job)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')  # not "到了" before it is in place
        self.assertEqual(len(self.model.prompts), 1)  # she was not asked to tell anyone
        self.assertIsNone(self.work.life_skills.find('拍水'))
        self.assertFalse(self.in_work_library('拍水'))
        notices = [d['text'] for k, d in self.events if k == 'notice']
        self.assertTrue(any('还没装好' in n for n in notices))
        self.model.replies = ['到啦！']
        with patch('memorynet.groupchat.threading.Thread', Now):
            self.work.resume_slips(at_start=True)  # what reopening Leswi does: a finished slip is delivered, not closed
            self.work.resume_slips()  # and again: nothing twice
        self.assertEqual(self.life.meetings.get(sid)['state'], 'told')
        self.assertEqual(len(self.model.prompts), 2)  # told once
        self.assertEqual(self.work.life_skills.find('拍水')['state'], 'on')
        self.assertFalse(self.in_work_library('拍水'))
        self.assertEqual(self.life.sticker_book('dafeiyu').names(), ['拍水'])

    def test_goods_that_are_not_right_are_not_taken_and_reach_no_library(self):
        sid, job = self.start_slip()
        (self.root / 'outside.png').write_bytes(PNG)
        for bad in (self.goods(sticker='../outside.png'), self.goods(skill='画图'),
                    self.goods().replace('<交货单>', '<交货>')):
            with self.subTest(bad=bad[:40]):
                raw = self.round('codex', sid, bad)
                self.assertNotIn('<新技能>', raw)
                self.assertNotIn('goods', self.life.meetings.get(sid))
                self.assertFalse(self.in_work_library('拍水'))
        self.assertTrue(any('没有收下' in d['text'] for k, d in self.events if k == 'notice'))
        self.assertIn('没有收下', self.work.notices_block('codex'))

    def test_finished_without_a_delivery_slip_fails_instead_of_saying_it_came(self):
        sid, job = self.start_slip()
        self.round('codex', sid, '做好了。')
        self.finish(job)
        entry = self.life.meetings.get(sid)
        self.assertEqual(entry['state'], 'failed')
        self.assertIn('没有交货单', entry['reason'])
        self.assertEqual(len(self.model.prompts), 1)

    def test_when_she_keeps_quiet_her_next_answer_carries_it_and_then_it_is_told(self):
        sid, job = self.start_slip()
        self.round('codex', sid, self.goods())
        self.model.replies = ['<不说>{"为什么":"等用户来了再说"}</不说>']
        self.finish(job)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'delivered')
        self.model.replies = ['对了，你要的拍水表情到了！']
        self.life.send('在吗')
        self.assertIn('[递单到了]', self.model.prompts[-1][0])
        self.assertEqual(self.life.meetings.get(sid)['state'], 'told')

    def test_a_whole_answer_of_the_doer_goes_through_the_usual_reply_handling(self):
        sid, job = self.start_slip()
        self.work.busy['codex'] = entry = {'since': 0, 'slip': sid}
        self.work._cancel('codex').clear()
        out = self.work._finish('codex', {'reply': self.goods()}, None)
        self.work._free('codex', entry)
        self.assertNotIn('交货单', out['text'])
        self.assertEqual(self.life.meetings.get(sid)['goods']['skills'][0]['名称'], '拍水')
        self.assertFalse(self.in_work_library('拍水'))  # the usual <新技能> handling never saw it
        self.assertFalse(any('新技能' in d['text'] for k, d in self.events if k == 'notice'))

    def test_an_ordinary_round_keeps_its_new_skill_in_the_work_library(self):
        sid, job = self.start_slip()
        raw = self.round('codex', None, '<新技能>{"名称":"存档","说明":"x","内容":"y"}</新技能>')
        self.assertIn('<新技能>', raw)  # not a slip's round: left for the usual skill handling
        self.assertNotIn('goods', self.life.meetings.get(sid))

    def test_existing_life_skill_is_not_overwritten_by_delivery(self):
        sid, job = self.start_slip()
        old = self.work.life_skills.add_from_member('dafeiyu', '拍水', '原来的', '原来的做法')
        self.work.life_skills.set_state(old, True)
        self.round('codex', sid, self.goods())
        self.assertNotIn('goods', self.life.meetings.get(sid))
        self.assertIn('原来的做法', self.work.life_skills.read('拍水'))

    def test_a_skill_whose_folder_name_is_taken_or_whose_text_is_quoted_still_arrives_after_a_retry(self):
        from unittest.mock import patch
        other = self.work.life_skills.add_from_member('dafeiyu', 'A B', '别的', '别的做法')  # folder "A-B"
        self.work.life_skills.set_state(other, True)
        sid, job = self.start_slip()
        reply = self.goods().replace(json.dumps({'名称': '拍水', '说明': '怎么拍水', '内容': '先拍左手再拍右手'}, ensure_ascii=False),
                                     json.dumps({'名称': 'A/B', '说明': '"引号"开头\n两行', '内容': '先拍左手'}, ensure_ascii=False))
        self.round('codex', sid, reply)
        self.assertIn('goods', self.life.meetings.get(sid))  # a different name is not "already there"
        real = self.work.life_skills.add_from_member
        with patch.object(self.work.life_skills, 'add_from_member',  # written, then cut off before it was marked done
                          side_effect=lambda *a: (real(*a), (_ for _ in ()).throw(OSError('磁盘忙')))):
            self.finish(job)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        self.model.replies = ['到啦！']
        with patch('memorynet.groupchat.threading.Thread', Now):
            self.work.resume_slips(at_start=True)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'told')
        self.assertEqual(self.work.life_skills.find('A/B')['description'], '"引号"开头 两行')
        self.assertIn('别的做法', self.work.life_skills.read('A B'))  # the other skill is untouched

    def test_staged_stickers_travel_in_a_whole_export_and_resume_after_import(self):
        from unittest.mock import patch
        from memorynet import life_leftover, portable
        from memorynet.groupchat import GroupChat
        from memorynet.spaces import Spaces
        from test_caretaker import FakeModels
        sid, job = self.start_slip()
        self.round('codex', sid, self.goods())
        with patch.object(self.work.life_skills, 'add_from_member', side_effect=OSError('磁盘忙')):
            self.finish(job)
        target = self.root / 'all.mnx'
        portable.export_all(self.work.spaces, self.work.net, target, 'test-passphrase')
        restored = self.root / 'restored'
        portable.install_all(target, 'test-passphrase', restored, self.work.net.protector)
        other = GroupChat(members={'codex': self.codex, 'claude': self.claude, 'deepseek': self.model},
                          models=FakeModels(), spaces=Spaces(restored), autosave_seconds=3600)
        self.addCleanup(lambda: (other.caretaker.stop(save=False), other.net.db.close()))
        self.addCleanup(life_leftover.settle, other)
        self.model.replies = ['东西到啦！']
        with patch('memorynet.groupchat.threading.Thread', Now):
            other.resume_slips()
            other.resume_slips()
        self.assertEqual(other.meetings.get(sid)['state'], 'told')
        self.assertEqual(other.sticker_book('dafeiyu').get('拍水'), PNG)
        self.assertIsNotNone(other.life_skills.find('拍水'))
        self.assertIsNone(other.work_skills.find('拍水'))

    def test_an_empty_answer_does_not_count_as_telling_the_user(self):
        sid, job = self.start_slip()
        self.round('codex', sid, self.goods())
        self.model.replies = ['<不说>{"为什么":"下次再说"}</不说>']
        self.finish(job)
        self.model.replies = ['']
        self.life.send('在吗')
        self.assertEqual(self.life.meetings.get(sid)['state'], 'delivered')
        self.model.replies = ['对了，东西到了。']
        self.life.send('在吗')
        self.assertIn('[递单到了]', self.model.prompts[-1][0])
        self.assertEqual(self.life.meetings.get(sid)['state'], 'told')

    def test_partial_install_retries_but_preserves_a_skill_changed_meanwhile(self):
        from unittest.mock import patch
        from memorynet.companion import StickerBook
        sid, job = self.start_slip()
        self.round('codex', sid, self.goods())
        with patch.object(StickerBook, 'add', side_effect=OSError('磁盘忙')):
            self.finish(job)
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        self.assertIsNotNone(self.work.life_skills.find('拍水'))
        self.assertEqual(len(self.model.prompts), 1)
        changed = self.work.life_skills.add_from_member('dafeiyu', '拍水', '我的修改', '修改后的做法')
        self.work.life_skills.set_state(changed, True)
        self.work.resume_slips()
        self.assertIn('修改后的做法', self.work.life_skills.read('拍水'))
        self.assertEqual(self.life.meetings.get(sid)['state'], 'working')
        self.assertEqual(len(self.model.prompts), 1)
        # Once the conflicting entry is removed, the same staged goods can finish once.
        self.work.life_skills.delete(changed)
        self.model.replies = ['到了。']
        with patch('memorynet.groupchat.threading.Thread', Now):
            self.work.resume_slips()
            self.work.resume_slips()
        self.assertEqual(self.life.meetings.get(sid)['state'], 'told')
        self.assertEqual(len(self.model.prompts), 2)


if __name__ == '__main__':
    unittest.main()
