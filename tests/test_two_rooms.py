"""The life area keeps talking while a work space is busy (user decision 2026-10-28): two rooms open side by side,
each with its own memory net; the window only changes which one it shows."""
import datetime
import json
import pathlib
import struct
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import web
from memorynet import attachments, chapters, companion, connector_claude, connector_codex, layers, life_browse
from memorynet import life_experiences, life_material, mcp_list, own, paths, persona_biography
from memorynet.connector_deepseek import APIMember
from memorynet.groupchat import GroupChat
from memorynet.net import MemoryNet
from memorynet.spaces import Spaces
from test_caretaker import FakeModels


class Member:
    def __init__(self, name, reply, gate=None):
        self.label, self.reply, self.gate, self.model = name, reply, gate, None

    def send(self, prompt, cancelled=None, **o):
        if self.gate:
            self.gate.wait(10)  # stays busy until the test lets it finish
        return self.reply

    def status(self):
        return True, '可用'


def texts(room):
    return [m['text'] for m in room.history_page('all')]


class TwoRoomsTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name)
        self.enterContext(patch.object(web, 'data_dir', return_value=self.root))
        (self.root / 'attention.json').write_text('{"language":"zh"}', encoding='utf-8')
        persona = self.root / 'plugins' / 'dafeiyu'
        persona.mkdir(parents=True)
        (persona / 'plugin.json').write_text(json.dumps({'id': 'dafeiyu', 'name': '大肥鱼', 'type': 'persona', 'model': 'deepseek'}), encoding='utf-8')
        (persona / 'persona.md').write_text('你是大肥鱼。', encoding='utf-8')
        self.gate = threading.Event()

    def open(self):
        chat = GroupChat(members={'claude': Member('Claude', '改好了', self.gate), 'deepseek': Member('DeepSeek', '哼，在呢')},
                         models=FakeModels(), spaces=Spaces(self.root), autosave_seconds=3600)
        # Isolate room switching and the explicitly enabled features from background prompts and pacing.
        for name in ('topics', 'self_life', 'diary', 'typing_typos'):
            chat.pulse.features(name, False)
        chat.plugins.set_state('dafeiyu', True)
        chat.refresh_companions()
        app = web.WebApp(chat)
        chat.start()
        events = []
        app.hub.put = lambda kind, data: events.append((kind, data))
        self.addCleanup(lambda: (self.gate.set(), chat.close()))
        return chat, app, events

    def add_companion(self, app, member, label):
        folder = self.root / 'plugins' / member
        folder.mkdir()
        (folder / 'plugin.json').write_text(json.dumps({'id': member, 'name': label, 'type': 'persona', 'model': 'deepseek'}),
                                              encoding='utf-8')
        (folder / 'persona.md').write_text('听用户说话。', encoding='utf-8')
        app.view.plugins.load()
        app.act('plugin_state', {'id': member, 'on': True})
        return app.view.spaces.single_of(member)['id']

    def test_companion_and_drawing_prompts_follow_the_same_client_language(self):
        work, app, _ = self.open()
        app.attention_settings = lambda changes=None: {'language': 'en'}
        life = work.sibling
        member = 'dafeiyu'
        brief = '画一只猫。'
        sent = life.life_prompt(member, [member], '中文照旧。', '', [])
        self.assertIn('[Companion space]', sent.base)
        self.assertIn('你是大肥鱼。', sent.base)
        self.assertNotIn('Mermaid', sent.base)
        self.assertEqual(sent.user, '中文照旧。')
        drawing = work.draw_prompt('claude', brief, '', '', index=1, count=2)
        self.assertTrue(layers.extend(drawing, '\nDrawing reference').english)
        self.assertIn('[Drawing] Use your image generation tool', drawing)
        self.assertIn('variation 2 of 2', drawing)
        self.assertIn(brief, drawing)
        self.assertNotIn('Mermaid', drawing)
        app.attention_settings = lambda changes=None: {'language': 'zh'}
        self.assertIn('[画图]', work.draw_prompt('claude', brief, '', ''))
        self.assertIn('[这里是生活区]', life.life_prompt(member, [member], '再聊', '', []).base)

    def test_downloaded_public_png_is_saved_in_the_companions_sticker_book(self):
        work, app, _ = self.open()
        room = work.sibling
        app.switch_to(room.space_id)
        member = 'dafeiyu'
        app.act('companion_features', {'name': 'online_material', 'on': True})
        png = attachments.png_from_dib(struct.pack('<IiiHHI', 40, 1, 1, 1, 24, 0) + bytes(24))
        image_url = 'https://upload.wikimedia.org/wikipedia/commons/a/ab/test.png'
        metadata = {'query': {'pages': [{'pageid': 101, 'imageinfo': [{
            'url': image_url, 'mime': 'image/png', 'size': len(png), 'width': 1, 'height': 1,
            'extmetadata': {'LicenseShortName': {'value': 'CC0'}},
        }]}]}}
        with patch.object(life_material, '_read', side_effect=[json.dumps(metadata).encode('utf-8'), png]) as read:
            name = room._save_public_sticker(member, '开心', room.space_id)
        self.assertEqual(name, '联网开心101')
        read.assert_called_with(image_url, life_material.STICKER_LIMIT)
        book = room.sticker_book(member)
        self.assertEqual(book.get(name), png)
        self.assertEqual(book.emotions([name]), {name: '开心'})
        source = (book.folder / f'{name}.source.txt').read_text(encoding='utf-8').splitlines()
        self.assertEqual(source, ['https://commons.wikimedia.org/?curid=101', 'CC0'])

    def test_companion_searches_with_her_own_tools_and_leswi_does_not_look_up(self):
        # User 2026-12-03: she searches and judges by herself; an old <查资料> habit is hidden, nothing is fetched for her
        work, app, events = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        app.act('companion_features', {'name': 'online_material', 'on': True})
        base = work.work_members['deepseek']
        mcp_list.path(room.mcp_root).write_text(json.dumps({'servers': {
            'search': {'command': 'search', 'when': 'always', 'members': ['deepseek']}}}), encoding='utf-8')
        self.assertIn('search', room.mcp_servers_for(work=False, member='deepseek'))
        offered = []
        def reply(text):
            def send(*_args, **_kwargs):
                offered.append('search' in mcp_list.for_request(base))
                return text
            return send

        with patch.object(life_material, '_read') as read, patch.object(
                base, 'send', side_effect=reply('榫卯还挺有意思。<查资料>木工 工具</查资料>')) as model:
            self.assertEqual(room.send('想聊点新鲜的', targets=[member])[member]['text'], '榫卯还挺有意思。')
        read.assert_not_called()
        model.assert_called_once()
        self.assertIn('自己上网搜', str(model.call_args.args[0]))
        self.assertNotIn('本轮网页搜索已关闭', str(model.call_args.args[0]))
        self.assertNotIn('查资料', str(model.call_args.args[0]))
        self.assertNotIn('查资料', '\n'.join(texts(room)))
        app.act('companion_features', {'name': 'online_material', 'on': False})
        with patch.object(base, 'send', side_effect=reply('聊聊木工。')) as model:
            room.send('还有呢？', targets=[member])
        offline_prompt = str(model.call_args.args[0])
        self.assertNotIn('自己上网搜', offline_prompt)
        self.assertIn('本轮网页搜索已关闭', offline_prompt)
        self.assertIn('不要把未经核实的链接当作本轮查到的来源', offline_prompt)
        self.assertEqual(offered, [True, False])

    def test_what_she_browses_becomes_her_own_life_and_comes_back(self):
        # User 2026-12-03: twice a day in her free time; kept as her life; topics, recall, her day and the monthly review
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        base = work.work_members['deepseek']
        mcp_list.path(room.mcp_root).write_text(json.dumps({'servers': {
            'search': {'command': 'search', 'when': 'always', 'members': ['deepseek']},
            'build': {'command': 'build', 'when': 'work'}}}), encoding='utf-8')
        base.mcp_servers = {'leftover': {'command': 'leftover'}}
        seen = []
        finds = json.dumps([
            {'在哪': '小红书', '看到什么': '有人在海边拍潮间带的寄居蟹搬家', '我怎么想': '好想去赶海',
             '链接': 'https://example.com/crab', '想跟用户聊': True},
            {'在哪': '豆瓣', '看到什么': '一本讲深海鱼的绘本', '我怎么想': '画得一般', '链接': 'javascript:alert(1)',
             '想跟用户聊': False},
            {'在哪': '', '看到什么': '没写在哪的不算'}], ensure_ascii=False)

        def send(conn, prompt, *args, **kwargs):
            seen.append((getattr(conn, 'plain', False), dict(conn.mcp_servers), prompt))
            return finds
        today = datetime.datetime.now().astimezone()
        morning = today.replace(hour=10, minute=30, second=0, microsecond=0)
        cancel = threading.Event()
        with patch.object(type(base), 'send', autospec=True, side_effect=send):
            room._life_browse(room.net, morning.timestamp(), cancel)  # online material off: nothing
            self.assertEqual(seen, [])
            app.act('companion_features', {'name': 'online_material', 'on': True})
            room._life_browse(room.net, morning.timestamp(), cancel)  # 自己的生活 off: nothing either
            self.assertEqual(seen, [])
            app.act('companion_features', {'name': 'self_life', 'on': True})
            room._life_browse(room.net, morning.timestamp(), cancel)
            room._life_browse(room.net, morning.timestamp() + 1800, cancel)  # same slot: once
            room._life_browse(room.net, today.replace(hour=3).timestamp(), cancel)  # asleep hours: never
            with room.net.own.lock:
                room.net.own.db.execute("INSERT INTO day_plans(member,day,start,end,what,reachable) "
                                        "VALUES(?,?,'15:00','24:00','加班',0)", (member, today.date().isoformat()))
            room._life_browse(room.net, today.replace(hour=16).timestamp(), cancel)  # busy by her plan: not now
        self.assertEqual(len(seen), 1)
        plain, servers, prompt = seen[0]
        self.assertEqual((plain, set(servers)), (False, {'search'}))  # her own web, not the shell's leftovers
        self.assertIn('自己上网去看', prompt)
        with room.net.own.lock:
            rows = room.net.own.db.execute("SELECT title,status,result,feeling FROM life_experiences "
                                           "WHERE member=? AND source='own' AND space=? ORDER BY id",
                                           (member, life_browse.SPACE)).fetchall()
        self.assertEqual([tuple(row) for row in rows], [
            ('有人在海边拍潮间带的寄居蟹搬家', 'done', '在小红书看到：有人在海边拍潮间带的寄居蟹搬家', '好想去赶海'),
            ('一本讲深海鱼的绘本', 'done', '在豆瓣看到：一本讲深海鱼的绘本', '画得一般')])

        # only what she wanted to tell, once, and without the link
        topics = room._life_topics(room.net, member)
        self.assertEqual(len(topics), 1)
        self.assertIn('寄居蟹搬家', topics[0])
        self.assertIn('好想去赶海', topics[0])
        self.assertNotIn('example.com', topics[0])
        self.assertEqual(room._life_topics(room.net, member), [])

        # the user's words touch it: she remembers, with the link kept for when asked
        now = datetime.datetime.now(datetime.timezone.utc)
        recalled = own.life_recall(room.net, member, '我周末想去赶海看寄居蟹', (), now=now)[0]
        self.assertIn('[你自己最近刷到过的]', recalled)
        self.assertIn('寄居蟹搬家', recalled)
        self.assertIn('用户问出处再给）：https://example.com/crab', recalled)
        self.assertNotIn('深海鱼', recalled)
        self.assertEqual(own.life_recall(room.net, member, '今天吃什么', (), now=now)[0], '')
        # she told it unprompted; the user's short ask for the link reaches it through the lines before
        asked = own.life_recall(room.net, member, '链接发我', ('今天在小红书刷到有人拍寄居蟹搬家，好想去赶海',), now=now)[0]
        self.assertIn('https://example.com/crab', asked)

        # her day carries what she really did; the monthly review lists it, unsafe links dropped
        day = own.day_timeline(room.net, member, today.date().isoformat(), '23:00')
        self.assertIn('在小红书刷到：有人在海边拍潮间带的寄居蟹搬家（真看过的）', day)
        with room.net.own.lock:
            month = life_browse.month(room.net.own.db, member, today.date().isoformat()[:7])
        self.assertEqual([(row['place'], row['link']) for row in month],
                         [('小红书', 'https://example.com/crab'), ('豆瓣', '')])

    def test_reaching_out_carries_her_own_web_for_that_call_only(self):
        # GPT review 2026-12-03: reaching out (no new topic pool) went straight to the shared shell and its leftovers
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        base = work.work_members['deepseek']
        mcp_list.path(room.mcp_root).write_text(json.dumps({'servers': {
            'search': {'command': 'search', 'when': 'always', 'members': ['deepseek']},
            'other': {'command': 'other', 'when': 'always', 'members': ['claude']},
            'build': {'command': 'build', 'when': 'work'}}}), encoding='utf-8')
        costly = room.plugins.add_web('Costly', 'https://costly.example.com/mcp', costs=True)
        self.assertIn(costly, room.mcp_servers_for(work=False, member='deepseek'))  # on, and left out only for costing
        leftover = {'leftover': {'command': 'leftover'}}
        base.mcp_servers = dict(leftover)
        seen = []

        def send(conn, prompt, *args, **kwargs):
            seen.append(set(mcp_list.for_request(conn)))
            return '刚看到一篇潮间带的文章。'
        for on, reason in ((True, 'long'), (True, 'photo_like'), (False, 'long')):
            app.act('companion_features', {'name': 'online_material', 'on': on})
            with patch.object(type(base), 'send', autospec=True, side_effect=send):
                room.companion_say(member, '用户连续工作很久了', reason, space_id=room.space_id)
        self.assertEqual(seen, [{'search'}, set(), set()])
        self.assertEqual(base.mcp_servers, leftover)  # the shared shell keeps its own setting
        self.assertEqual(mcp_list.for_request(base), leftover)  # and nothing of hers stays on after the call

    def test_companion_saves_an_online_reaction_and_sends_it_on_a_later_turn(self):
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        app.act('companion_features', {'name': 'online_material', 'on': True})
        picture = 'https://img.doutupk.com/production/uploads/image/cat.gif'
        page = f'<img src="https://127.0.0.1/cat.gif"><img src="{picture}" alt="猫猫鼓掌">'.encode()
        gif = bytes.fromhex('47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b')
        with patch.object(life_material, '_read', side_effect=[page, gif]) as read, patch.object(
            work.work_members['deepseek'], 'send', side_effect=['哈哈。<找表情>开心；猫猫鼓掌</找表情>', '接着笑。<表情>开心</表情>'],
        ), patch.object(room, '_space_thread', side_effect=lambda target, *args, **_: target(*args)):
            self.assertEqual(room.send('哈哈', targets=[member])[member]['text'], '哈哈。')
            book = room.sticker_book(member)
            self.assertEqual(len(book.names()), 1)
            name = book.names()[0]
            self.assertEqual(book.file(name), (f'{name}.gif', gif))
            self.assertEqual((book.folder / f'{name}.source.txt').read_text(encoding='utf-8').splitlines()[0], picture)
            sent = room.send('还在笑', targets=[member])[member]['id']
        self.assertEqual(parse_qs(urlsplit(read.call_args_list[0].args[0]).query)['keyword'], ['猫猫鼓掌'])
        self.assertEqual([call.args[0] for call in read.call_args_list[1:]], [picture])
        last = app.messages()[-1]
        self.assertEqual(last['id'], sent)
        self.assertEqual(last['files'][0]['name'], f'{name}.gif')

    def test_empty_sticker_book_can_search_without_being_told_to_fill_it(self):
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        app.act('companion_features', {'name': 'online_material', 'on': True})
        gif = '47494638396101000100800000000000{}21f90401000000002c00000000010001000002024401003b'
        pages, gifs = [], []
        for i, word in enumerate(('cat', 'shy')):
            pages.append(f'<img src="https://img.doutupk.com/production/uploads/image/{word}.gif">'.encode())
            gifs.append(bytes.fromhex(gif.format(f'ffff{i:02x}')))
        with patch.object(life_material, '_read', side_effect=[pages[0], gifs[0], pages[1], gifs[1]]) as read, patch.object(
            work.work_members['deepseek'], 'send',
            side_effect=['我在呢。', '哈哈。<找表情>开心；猫猫鼓掌</找表情><找表情>害羞；捂脸</找表情>', '嗯。'],
        ) as send, patch.object(room, '_space_thread', side_effect=lambda target, *args, **_: target(*args)):
            self.assertEqual(room.send('晚上好', targets=[member])[member]['text'], '我在呢。')
            prompt = str(send.call_args.args[0])
            self.assertIn('[你的表情包] 还没有', prompt)
            self.assertNotIn('你的表情包还是空的', prompt)
            self.assertIn('自己上网搜、自己看', prompt)
            self.assertIn('想给表情库添图时', prompt)
            read.assert_not_called()
            self.assertEqual(room.send('哈哈', targets=[member])[member]['text'], '哈哈。')
            book = room.sticker_book(member)
            self.assertEqual(sorted(book.emotions(book.names()).values()), ['害羞', '开心'])
            room.send('还在笑', targets=[member])
            self.assertNotIn('你的表情包还是空的', send.call_args.args[0])
            self.assertIn('想给表情库添图时', send.call_args.args[0])
            self.assertEqual(read.call_count, 4)
        work.close()

    def test_blocked_sticker_only_replies_do_not_count_as_a_gap(self):
        # GPT review 2026-12-07: two stickers back to back, the blocked tries in between counted as replies.
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        book = room.sticker_book(member)
        for i in range(6):
            book.add(f'笑{i}', bytes([i]), '开心')
        with patch.object(work.work_members['deepseek'], 'send',
                          side_effect=['<表情>开心</表情>'] * 4 + ['好呀', '嗯嗯', '<表情>开心</表情>']):
            said = [room.companion_say(member, '想找你', space_id=room.space_id) for _ in range(7)]
        self.assertEqual(said, ['（发了个表情）', '', '', '', '好呀', '嗯嗯', '（发了个表情）'])
        kept = [bool(room.files_for(row['id'])) for row in reversed(room.history_page())]
        self.assertEqual(kept, [True, False, False, True])
        work.close()

    def test_a_single_chat_reply_counts_for_stickers_only_once_it_shows(self):
        # GPT review 2026-12-07: a reply still at "正在输入…" was counted, even when a new message cut it off.
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        space = room.space_id
        app.switch_to(space)
        book = room.sticker_book(member)
        book.add('笑0', b'0', '开心')

        def counted():
            return book._recent_state()

        wait = patch('memorynet.companion_rhythm.first_wait', return_value=5)
        quiet = patch('memorynet.companion_rhythm.QUIET_SECONDS', 0)
        with patch.object(work.work_members['deepseek'], 'send', return_value='哈哈。<表情>开心</表情>'), wait, quiet:
            cut = room.send('好笑吗', targets=[member])[member]['id']
            self.assertEqual(counted(), (0, {}))  # still typing
            room.send('算了不说这个', targets=[member])  # cuts the first one off before it shows
        self.assertIsNone(room.net.care_original(cut))  # she never said it
        self.assertEqual(counted(), (0, {}))
        due = room.net.life_delivery_job()['due']
        work.close()

        work, app, _ = self.open()  # reopening still counts the one waiting, once
        app.switch_to(space)
        room = app.view
        book = room.sticker_book(member)
        self.assertEqual(room.life_delivery_tick(due + 1), [space])
        self.assertEqual(counted(), (1, {'笑0': 1}))
        room.life_delivery_tick(due + 60)
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        self.assertEqual(counted(), (1, {'笑0': 1}))
        with patch.object(work.work_members['deepseek'], 'send', return_value='嗯。'):
            room.send('好', targets=[member])  # shown at once: counted right away
        self.assertEqual(counted(), (2, {'笑0': 1}))
        work.close()

    def test_paced_reply_reopens_and_interrupts_without_leaking(self):
        work, app, events = self.open()
        room = work.sibling
        space, member = room.space_id, 'dafeiyu'
        app.switch_to(space)
        with patch.object(work.work_members['deepseek'], 'send', return_value='第一句。\n第二句。\n还没说的约定'), patch('memorynet.companion_rhythm.QUIET_SECONDS', 0):
            oid = room.send('测分条', targets=[member])[member]['id']
        self.assertEqual(room.history_page()[0]['bubbles'], ['第一句。'])
        self.assertNotIn('还没说的约定', str(room.net.read_original(member, [oid])))
        due = room.net.life_delivery_job()['due']
        self.assertEqual(room.life_delivery_tick(due - .1), [])
        work.close()

        work, app, events = self.open()
        app.switch_to(space)
        room = app.view
        self.assertEqual(room.history_page()[0]['bubbles'], ['第一句。'])
        self.assertEqual(room.life_delivery_tick(due + .1), [space])
        self.assertEqual(room.history_page()[0]['bubbles'], ['第一句。', '第二句。'])
        self.assertEqual(room.life_delivery_tick(due + .1), [])
        with patch.object(work.work_members['deepseek'], 'send', return_value='接到新消息了。') as sent, patch('memorynet.companion_rhythm.QUIET_SECONDS', 0):
            room.send('打断，另说一件事', targets=[member])
        prompt = str(sent.call_args.args[0])
        self.assertIn('你上一条后面几句用户没看到', prompt)
        self.assertNotIn('还没说的约定', prompt)
        self.assertEqual(room.life_delivery_tick(due + 8), [])
        self.assertEqual(room.search_history('还没说的约定'), [])
        self.assertEqual(room.net.care_original(oid)['life_delivery_state'], 'interrupted')
        self.assertEqual(room.net.care_original_text(oid), '第一句。\n第二句。')
        row = room.net.db.execute('SELECT segment, slot FROM originals WHERE id=?', (oid,)).fetchone()
        self.assertIn('还没说的约定', room.net.originals.read(*row)['life_delivery']['parts'][-1])
        self.assertEqual([d['id'] for kind, d in events if kind == 'reply'].count(oid), 1)

    def test_pending_first_bubble_reopens_then_instant_reply_flushes(self):
        work, app, events = self.open()
        room = work.sibling
        space, member = room.space_id, 'dafeiyu'
        app.switch_to(space)
        with patch.object(work.work_members['deepseek'], 'send', return_value='起床了。\n还在。'), patch('memorynet.companion_rhythm.first_wait', return_value=5), patch('memorynet.companion_rhythm.QUIET_SECONDS', 0):
            oid = room.send('睡了吗', targets=[member])[member]['id']
        due = room.net.life_delivery_job()['due']
        self.assertEqual(room.life_delivery_status()['text'], '正在输入…')
        self.assertIsNone(room.net.care_original(oid))
        self.assertFalse(any(k == 'attention_event' and d['kind'] == 'free' for k, d in events))
        work.close()

        work, app, _ = self.open()
        app.switch_to(space)
        room = app.view
        self.assertIsNone(room.net.care_original(oid))
        self.assertEqual(room.life_delivery_tick(due + 1), [space])
        self.assertEqual(room.net.care_original(oid)['bubbles'], ['起床了。'])
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        self.assertEqual(room.net.care_original(oid)['bubbles'], ['起床了。', '还在。'])
        self.assertIsNone(room.net.life_delivery_job())
        with patch.object(work.work_members['deepseek'], 'send', return_value='一。\n二。'):
            self.assertEqual(room.send('再回两句', targets=[member])[member]['text'], '一。\n二。')
            other = self.add_companion(app, 'nuomi', '糯米')
            self.assertEqual(work.pulse.state['chats'].get(other, {}).get('relationships', {}), {})
            group = work.spaces.create('双人测试', 'life', life='group', members=[member, 'nuomi'])['id']
            app.switch_to(group)
            app.act('companion_features', {'name': 'instant_reply', 'on': False})
            result = app.view.send('群里也回两句', targets=[member])[member]
            self.assertEqual(result['text'], '一。\n二。')
            self.assertNotIn('bubbles', app.view.net.care_original(result['id']))

    def test_replies_an_older_version_held_go_out_after_reopening(self):
        # 12-04: busy/asleep/sulking no longer hold a reply; ones saved that way are sent on, here and in the background.
        work, app, _ = self.open()
        here, member = work.sibling.space_id, 'dafeiyu'
        away = self.add_companion(app, 'nuomi', '糯米')
        now = time.time()
        held = {}
        for space, who, reason in ((here, member, 'sleep'), (away, 'nuomi', 'busy')):
            with work._life_net(space) as (net, _):
                plan = {'parts': ['醒了。', '刚看到。'], 'shown': 0, 'due': now + 3600, 'reason': reason, 'user': None, 'score': 24}
                held[space] = net.record('ai', '', who, life_delivery=plan)
                work._mirror_delivery(net, space)
        work.close()

        work, app, _ = self.open()
        app.switch_to(here)
        self.assertEqual(app.view.life_delivery_status()['text'], '正在输入…')
        self.assertEqual(sorted(work.life_delivery_tick(now)), sorted([here, away]))
        for space in (here, away):
            with work._life_net(space) as (net, _):
                self.assertEqual(net.care_original(held[space])['bubbles'], ['醒了。'])
                job = net.life_delivery_job()
                self.assertEqual(job['shown'], 1)
                self.assertLess(job['due'], now + 60)  # the next bubble keeps its usual short gap
        self.assertEqual(work.life_delivery_tick(now), [])  # not flushed early

        old = {'parts': ['在忙。'], 'shown': 0, 'due': now + 3600, 'reason': 'typing', 'user': None, 'score': 24}
        with work._life_net(here) as (net, _):
            typing = net.record('ai', '', member, life_delivery=old)
        self.assertNotIn(here, work.life_delivery_tick(now))  # an ordinary first-bubble wait is still honoured
        self.assertIsNone(app.view.net.care_original(typing))

    def test_busy_by_her_plan_she_does_not_reach_out_but_still_answers(self):
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        app.act('companion_features', {'name': 'self_life', 'on': True})
        app.act('companion_reach', {'frequency': 'more'})
        noon = datetime.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
        now = noon.timestamp()
        work.pulse.note('said', now - 3 * 3600, chat=life.space_id)
        life.net.record('user', '今天要开会。')
        with life.net.own.lock:
            life.net.own.db.execute("INSERT INTO day_plans(member,day,start,end,what,reachable) "
                                    "VALUES(?,?,'11:00','13:00','开会',0)", ('dafeiyu', noon.date().isoformat()))
        conn = work.work_members['deepseek']
        with patch.object(conn, 'send', return_value='开完会啦。') as send:
            self.assertIsNone(work.companion_tick(now=now, local_hour=12))
            send.assert_not_called()
            self.assertIsNone(work.companion_tick(now=now + 1800, local_hour=12))
            self.assertEqual(work.companion_tick(now=now + 5400, local_hour=13), 'idle')  # the meeting is over
        with patch.object(conn, 'send', return_value='在开会，等下说。'), patch('memorynet.companion_rhythm.QUIET_SECONDS', 0):
            start = time.time()
            oid = life.send('你在忙吗', targets=['dafeiyu'])['dafeiyu']['id']
        job = life.net.life_delivery_job()
        self.assertTrue(job is None or job['original'] != oid or job['due'] - start <= 7)  # her reply is never held

    def test_tick_uses_the_supplied_date_and_hour_for_the_plan_and_proactive_prompt(self):
        work, app, _ = self.open()
        life, member = work.sibling, 'dafeiyu'
        app.switch_to(life.space_id)
        app.act('companion_features', {'name': 'self_life', 'on': True})
        app.act('companion_reach', {'frequency': 'more'})
        tick = datetime.datetime(2026, 11, 20, 16, 15)
        now, day = tick.timestamp(), tick.date().isoformat()
        work.pulse.note('said', now - 3 * 3600, chat=life.space_id)
        plan = json.dumps({'安排': [{'时段': '11:00 - 13:00', '在做什么': '开会', '状态': '忙'},
                                   {'时段': '15:00 - 17:00', '在做什么': '整理唱片', '状态': '闲'}]})
        with patch.object(life, '_life_background', return_value=plan) as background, \
             patch.object(work.work_members['deepseek'], 'send', return_value='开完会啦。') as send:
            self.assertIsNone(work.companion_tick(now=now, local_hour=12))
            self.assertIn(day, background.call_args.args[3])
            self.assertEqual(own.day_story(life.net, member, day), [])
            send.assert_not_called()
            self.assertEqual(work.companion_tick(now=now + 3600, local_hour=14), 'idle')
            self.assertEqual(own.day_story(life.net, member, day), [['11:00', '13:00', '开会']])
            self.assertIn('整理唱片（还没到）', str(send.call_args.args[0]))

    def test_private_followup_without_targets_waits_for_busy_companion(self):
        work, app, events = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        room.set_mode('free')
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        active = room._register_task(member, {'task': '就是就是', 'lane': ''})
        self.assertEqual(room.send('话说 你能不能发一段语音给我啊'), {})
        self.assertEqual([item['text'] for item in room.lane_waiting(member)], ['话说 你能不能发一段语音给我啊'])
        called = threading.Event()
        model = work.work_members['deepseek']

        def reply(prompt, cancelled=None, **options):
            called.set()
            self.assertIn('话说 你能不能发一段语音给我啊', str(prompt))
            return '收到后一句。'

        with patch.object(model, 'send', side_effect=reply):
            room._free(member, active)
            self.assertTrue(called.wait(5), '忙完后没有调用排着的私聊消息')
            deadline = time.monotonic() + 5
            while room.busy_members() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(room.busy_members())
        self.assertEqual(room.lane_waiting(member), [])
        self.assertEqual([d['text'] for event, d in events if event == 'reply'], ['收到后一句。'])

    def test_user_burst_keeps_two_originals_and_makes_one_reply(self):
        work, app, events = self.open()
        room = work.sibling
        app.switch_to(room.space_id)
        member = 'dafeiyu'
        first_added = threading.Event()
        send_event = room.on_event

        def watched(kind, data):
            send_event(kind, data)
            if kind == 'user' and data['text'] == '第一条测试':
                first_added.set()

        with patch.object(room, 'on_event', side_effect=watched), patch('memorynet.companion_rhythm.QUIET_SECONDS', .7), patch.object(
                work.work_members['deepseek'], 'send', return_value='收到两条。') as sent:
            room.set_mode('free')  # No hidden targets: reproduce consecutive messages sent from the private chat UI.
            first = threading.Thread(target=room.send, args=('第一条测试',))
            first.start()
            try:
                self.assertTrue(first_added.wait(3))
                room.send('第二条测试')
            finally:
                first.join(5)
            self.assertFalse(first.is_alive())
            self.assertEqual(sent.call_count, 1)
            self.assertIn('第一条测试\n第二条测试', str(sent.call_args.args[0]))
        self.assertEqual([d['text'] for event, d in events if event == 'user'], ['第一条测试', '第二条测试'])
        self.assertEqual([d['text'] for event, d in events if event == 'reply'], ['收到两条。'])

    def test_cold_tone_survives_instant_and_private_notes_stay_in_the_single_chat(self):
        work, app, _ = self.open()
        room = work.sibling
        space, member = room.space_id, 'dafeiyu'
        app.switch_to(space)
        app.act('companion_features', {'name': 'self_life', 'on': True})
        model = work.work_members['deepseek']
        review = json.dumps({'通过': True, '细节': [], '人物': [], '新朋友': []})
        raw = '哦。\n留在存档的尾巴。<相处感受>{"变化":"闹别扭","原因":"单聊专属情绪测试"}</相处感受>'
        with patch.object(room, '_life_background', return_value=review), patch.object(model, 'send', return_value=raw), patch(
                'memorynet.companion_rhythm.QUIET_SECONDS', 0):
            oid = room.send('测试冷回', targets=[member])[member]['id']
        # Sulking changes how she talks, not whether she answers: the first bubble shows at once.
        self.assertEqual(room.net.care_original_text(oid), '哦。')
        self.assertEqual(room.life_delivery_status()['text'], '正在输入…')
        self.assertEqual(work.pulse.state['chats'][space]['relationships'][member]['sulk']['replies'], 1)
        app.act('companion_features', {'name': 'instant_reply', 'on': True})
        self.assertEqual(room.net.care_original_text(oid), '哦。\n留在存档的尾巴。')
        self.assertIn('单聊专属情绪测试', str(chapters.search_notes(room.net, member, '单聊专属情绪测试')))
        self.add_companion(app, 'nuomi', '糯米')
        group = work.spaces.create('情绪隔离测试群', 'life', life='group', members=[member, 'nuomi'])['id']
        app.switch_to(group)
        self.assertEqual(chapters.search_notes(app.view.net, member, '单聊专属情绪测试'), [])
        self.assertEqual(work.pulse.state['upset'], [])

    def test_life_switches_keep_one_room_and_only_seat_the_group_members(self):
        work, app, _ = self.open()
        life = work.sibling
        fish = life.space_id
        rice = self.add_companion(app, 'nuomi', '糯米')
        outsider = self.add_companion(app, 'xiao', '小白')
        group = app.act('space', {'do': 'create_group', 'name': '两个朋友', 'members': ['dafeiyu', 'nuomi']})['space']['id']
        self.assertIs(app.view, life)
        self.assertEqual(set(life.members), {'dafeiyu', 'nuomi'})
        self.assertEqual(work.space_id, 'default')
        self.assertNotIn('xiao', life.send('大家好'))
        for target, expected in ((fish, ['dafeiyu']), (rice, ['nuomi']), (outsider, ['xiao']), (group, ['dafeiyu', 'nuomi'])):
            app.switch_to('default')
            app.switch_to(target)
            self.assertIs(app.view, life)
            self.assertEqual(set(life.members), set(expected))
            self.assertEqual(work.spaces.current()['id'], target)
            self.assertEqual(sum(room.in_life() for room in app.rooms()), 1)
        app.switch_to(rice)
        with self.assertRaises(ValueError):
            life.companions_chat(['dafeiyu', 'nuomi'], space_id=rice)

    def test_busy_companion_keeps_replying_when_the_user_switches_to_another_single_chat(self):
        work, app, events = self.open()
        first = work.sibling
        first_id = first.space_id
        second_id = self.add_companion(app, 'nuomi', '糯米')
        app.switch_to(first_id)
        first.pulse.features('instant_reply', True)
        started, finish = threading.Event(), threading.Event()
        results = {}

        def model(prompt, *_args, **_kwargs):
            if '第一个单聊的测试消息' in prompt:
                started.set()
                if not finish.wait(8):
                    raise RuntimeError('Test did not release the first reply')
                return '第一个单聊的回复。'
            return '第二个单聊的回复。'

        with patch.object(work.work_members['deepseek'], 'send', side_effect=model):
            worker = threading.Thread(target=lambda: results.update(
                first.send('第一个单聊的测试消息', targets=['dafeiyu'])))
            worker.start()
            try:
                self.assertTrue(started.wait(4))
                app.window_action('space', {'do': 'switch', 'id': second_id, 'snapshot': False})
                second = app.view
                self.assertEqual(second.space_id, second_id)
                self.assertIsNot(second, first)
                self.assertIs(app.open_room(first_id), first)
                self.assertTrue(first.busy_members())
                with work._life_net(first_id) as (net, owner):
                    self.assertIs(net, first.net)
                    self.assertIs(owner, first)
                app.switch_to('default')
                self.assertIs(work.life_room(), second)
                app.switch_to(second_id)
                self.assertEqual(second.send('第二个单聊的测试消息', targets=['nuomi'])['nuomi']['text'],
                                 '第二个单聊的回复。')
                self.assertTrue(worker.is_alive())
                self.assertNotIn('第二个单聊的回复。', texts(first))
                # a finished picture is not her answer: the old note about the other chat, no unread (Codex review)
                first.on_event('reply', {'member': 'dafeiyu', 'id': 987654, 'text': '画好了 1 张。', 'drew': True})
                self.assertFalse(any(k == 'companion_ping' for k, _ in events))
                self.assertEqual(first.pulse.unread(first_id), 0)
                self.assertTrue(any(k == 'space_news' and d['id'] == first_id for k, d in events))
                events.clear()
            finally:
                finish.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results['dafeiyu']['text'], '第一个单聊的回复。')
        self.assertNotIn('第一个单聊的回复。', texts(second))
        # her answer while the user was away counts as unread, once, with the corner bubble (2026-12-08)
        pings = [d for k, d in events if k == 'companion_ping' and d['life'] == first_id]
        self.assertEqual([(d['member'], d['unread']) for d in pings], [('dafeiyu', 1)])
        self.assertIn('第一个单聊的回复', pings[0]['text'])
        self.assertFalse(any(k == 'space_news' and d['id'] == first_id for k, d in events))
        self.assertEqual(next(s for s in app.state()['spaces'] if s['id'] == first_id)['unread'], 1)
        app.switch_to(first_id)
        self.assertIn('第一个单聊的回复。', texts(app.view))
        self.assertEqual(first.pulse.unread(first_id), 0)
        app.window_action('space', {'do': 'remove_life', 'id': first_id})
        self.assertIs(app.open_room(second_id), second)

    def test_paced_answer_finished_after_switching_away_counts_once(self):
        # Codex review 2026-12-08: the room moves on to B, her lines still waiting go out through A's borrowed net
        work, app, events = self.open()
        room = work.sibling
        first_id, member = room.space_id, 'dafeiyu'
        second_id = self.add_companion(app, 'nuomi', '糯米')
        app.switch_to(first_id)
        raw = '第一句。\n第二句。\n第三句。'
        with patch.object(room, '_life_background', return_value=json.dumps({'通过': True, '细节': [], '人物': [], '新朋友': []})), \
                patch.object(work.work_members['deepseek'], 'send', return_value=raw), \
                patch('memorynet.companion_rhythm.QUIET_SECONDS', 0):
            oid = room.send('分句测试', targets=[member])[member]['id']
        self.assertEqual(room.net.care_original_text(oid), '第一句。')
        app.switch_to(second_id)
        self.assertIs(app.view, room)  # the same room, now B: A's net is only borrowed
        self.assertEqual(room.pulse.unread(first_id), 0)
        events.clear()
        work.life_delivery_tick(now=time.time() + 3600)  # the second line
        pings = [d for k, d in events if k == 'companion_ping']
        self.assertEqual([(d['life'], d['unread']) for d in pings], [(first_id, 1)])
        self.assertIn('第二句', pings[0]['text'])
        self.assertFalse(any(k == 'space_news' for k, _ in events))
        app.switch_to(first_id)
        self.assertEqual(room.pulse.unread(first_id), 0)
        app.switch_to(second_id)
        events.clear()
        work.life_delivery_tick(now=time.time() + 7200)  # the tail of the same answer: no second bubble
        with work._life_net(first_id) as (net, _):
            self.assertEqual(net.care_original_text(oid), raw)
        self.assertFalse(any(k == 'companion_ping' for k, _ in events))
        self.assertEqual(room.pulse.unread(first_id), 0)

    def test_answer_counted_as_the_user_opens_her_chat_is_not_marked_again(self):
        # Codex review 2026-12-08: the user opens A between the window deciding "elsewhere" and the count
        work, app, events = self.open()
        first = work.sibling
        first_id = first.space_id
        second_id = self.add_companion(app, 'nuomi', '糯米')
        app.switch_to(first_id)
        first.pulse.features('instant_reply', True)
        started, finish = threading.Event(), threading.Event()

        def model(prompt, *_args, **_kwargs):
            started.set()
            finish.wait(8)
            return '回来正好看到。'

        counted, asked = first.pulse.missed, []

        def opened_first(original, *, chat):
            app.switch_to(first_id)  # the user is back in A before the count is taken
            asked.append(chat)
            return counted(original, chat=chat)

        with patch.object(work.work_members['deepseek'], 'send', side_effect=model):
            worker = threading.Thread(target=lambda: first.send('切回测试', targets=['dafeiyu']))
            worker.start()
            try:
                self.assertTrue(started.wait(4))
                app.window_action('space', {'do': 'switch', 'id': second_id, 'snapshot': False})
                self.assertIsNot(app.view, first)
                events.clear()
                with patch.object(first.pulse, 'missed', side_effect=opened_first):
                    finish.set()
                    worker.join(10)
            finally:
                finish.set()
                worker.join(10)
        self.assertEqual(asked, [first_id])
        self.assertIs(app.view, first)
        self.assertIn('回来正好看到。', texts(first))
        self.assertEqual(first.pulse.unread(first_id), 0)
        self.assertFalse(any(k == 'companion_ping' for k, _ in events))

    def test_cross_chat_read_opens_only_memberships_and_does_not_change_them(self):
        work, app, events = self.open()
        fish = work.sibling.space_id
        rice = self.add_companion(app, 'nuomi', '糯米')
        self.add_companion(app, 'xiao', '小白')
        joined = work.spaces.create('我参加的群', 'life', life='group', members=['dafeiyu', 'nuomi'])['id']
        other = work.spaces.create('别人的群', 'life', life='group', members=['xiao', 'nuomi'])['id']
        legacy = {'id': 'legacy', 'name': '旧生活区', 'folder': 'spaces/legacy', 'kind': 'life'}
        work.spaces.state['spaces'].append(legacy)
        legacy_net = MemoryNet(self.root / legacy['folder'])
        legacy_net.record('user', '旧区书签 fixturetopic')
        legacy_net.close()
        legacy_file = self.root / legacy['folder'] / 'net.db'
        legacy_bytes = legacy_file.read_bytes()
        for target, title in ((joined, '共同书签'), (other, '陌生群书签'), (rice, '别人的单聊')):
            with work._life_net(target) as (net, _):
                chapter = net.db.execute("INSERT INTO chapters(title, first_round, last_round, rounds, written, created, updated) "
                                         "VALUES(?, 1, 1, 1, 1, '', '')", (title,)).lastrowid
                net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?,?)', (chapter, 'fixturetopic'))
        before = {s: (work.spaces.folder(s) / 'net.db').read_bytes() for s in (joined, other, rice)}
        self.assertNotIn(legacy['id'], [row['id'] for row in app.space_rows(work)])
        with patch('memorynet.web_voice.cancel_room') as cancel_voice:
            with self.assertRaises(KeyError):
                app.switch_to(legacy['id'])
            cancel_voice.assert_not_called()
        app.switch_to(fish)
        context = app.view.memory_for('dafeiyu', 'fixturetopic').text
        for text in ('共同书签', '群「我参加的群」', '陌生群书签', '别人的单聊', '旧区书签'):
            self.assertNotIn(text, context)
        work.set_joins_work('dafeiyu', True)
        guest = work.prompt('dafeiyu', ['dafeiyu'], 'fixturetopic', '', [])
        self.assertNotIn('共同书签', guest)
        self.assertNotIn('陌生群书签', guest)
        self.assertEqual(before, {s: (work.spaces.folder(s) / 'net.db').read_bytes() for s in before})
        self.assertEqual(legacy_file.read_bytes(), legacy_bytes)
        result = app.view.send('fixturetopic')['dafeiyu']
        reply = next(data for kind, data in reversed(events) if kind == 'reply' and data['id'] == result['id'])
        details = reply['prompt_details']
        self.assertEqual(details['basis'], 'assembled')
        self.assertNotIn('cross_memory', details['parts'])
        self.assertEqual(app.messages()[-1]['prompt_details'], details)
        self.assertEqual(app.messages(query=result['text'])[-1]['prompt_details'], details)

    def test_long_group_prompt_details_match_the_wire_and_keep_the_latest_round(self):
        self.enterContext(patch.object(paths, 'APP_DATA', self.root / 'appdata'))
        work, app, _ = self.open()
        self.add_companion(app, 'nuomi', '糯米')
        self.add_companion(app, 'xiao', '小白')
        roster = ['dafeiyu', 'nuomi']
        work.companions['dafeiyu'].persona.save_core('鱼' * 5000)
        titles = [f'观星书签{i}' for i in range(6)]
        for title in titles + ['未参加的书签']:
            members = roster if title in titles else ['xiao', 'nuomi']
            sid = work.spaces.create(title, 'life', life='group', members=members)['id']
            with work._life_net(sid) as (net, _):
                chapter = net.db.execute("INSERT INTO chapters(title, first_round, last_round, rounds, written, created, updated) "
                                         "VALUES(?, 1, 1, 1, 1, '', '')", (title,)).lastrowid
                net.db.execute('INSERT INTO chapter_index(rowid, words) VALUES(?, ?)', (chapter, 'fixturetopic'))
        captured = []
        model = APIMember('deepseek', '模拟接口', 'http://127.0.0.1:1', 'm', SimpleNamespace(load=lambda _: 'mock'))
        model.writes_bookmarks = False

        def capture(payload, cancelled, *stream):
            captured.append([message['content'] for message in payload['messages']])
            return {'content': '观星计划收到'}

        work.companions['dafeiyu'].base = model
        newest = ['话' * 3996 + '用户结尾', '鱼' * 3896 + '鱼的结尾', '米' * 3996 + '米的结尾']
        previous = [('user', '', '话' * 2400), ('ai', 'dafeiyu', '鱼' * 3100), ('ai', 'nuomi', '米' * 3100)]
        totals, fetches = [], []
        with patch.object(model, '_call', side_effect=capture), \
             patch('memorynet.connector_deepseek.mcp_list.for_request', return_value=[]), \
             patch('memorynet.rounds.random.sample', return_value=roster):
            for limit, budget in ((0, 100000), (12000, 100000), (0, layers.LIFE_PROMPT_BUDGET)):
                sid = work.spaces.create(f'复核群{limit}-{budget}', 'life', life='group', members=roster)['id']
                app.switch_to(sid)
                room = app.view
                room.net.set_setting('recent_chars', limit)
                for who, member, text in previous * 3 + [(who, member, line) for (who, member, _), line in zip(previous, newest)]:
                    room.net.record(who, text, member=member)
                with patch.object(layers, 'LIFE_PROMPT_BUDGET', budget):
                    result = room.send('接着聊 fixturetopic', targets=roster)['dafeiyu']
                self.assertEqual(result.get('text'), '观星计划收到', result)
                details = room.net.care_original(result['id'])['prompt_details']
                wire = captured[-1]
                total = sum(map(len, wire))
                self.assertEqual((details['basis'], details['requests'], details['total']), ('request', 1, total))
                self.assertEqual(details['budget'], budget)
                self.assertEqual(sum(details['parts'].values()), total)
                context, separator, last = wire[-1].partition('\n\n[用户这条消息]\n')
                self.assertTrue(separator)
                self.assertTrue(context.startswith('[软件提供的当轮材料]\n'))
                last_recent, separator, user_line = last.rpartition('\n')
                self.assertTrue(user_line.endswith('接着聊 fixturetopic'))
                self.assertEqual(details['parts']['recent'], sum(map(len, wire[1:-1])) + len(last_recent + separator))
                self.assertIn('鱼' * 5000, wire[0])
                self.assertNotIn('鱼' * 5001, wire[0])
                self.assertEqual(details['parts']['role'], 5000)
                self.assertNotIn('cross_memory', details['parts'])
                for title in (*titles, '未参加的书签'):
                    self.assertNotIn(title, wire[0])
                for line in newest:
                    self.assertTrue(any(line in content for content in wire[1:]), line[-4:])
                totals.append(total)
                fetches.append(room.net.db.execute("SELECT sum(fetches) FROM round_stats WHERE member='dafeiyu'").fetchone()[0])
        self.assertEqual(len(captured), 3)
        self.assertGreater(totals[0], totals[1])
        self.assertGreater(totals[0], layers.LIFE_PROMPT_BUDGET)
        self.assertLessEqual(totals[2], layers.LIFE_PROMPT_BUDGET)
        self.assertLessEqual(abs(totals[2] - totals[1]), budget - 12000)
        self.assertEqual(fetches, [0, 0, 0])
        print(f'\n长群聊提示词对账，原规则 {totals[0]} 字，近期对话限 12000 字时 {totals[1]} 字，'
              f'单次软上限 {layers.LIFE_PROMPT_BUDGET} 字时 {totals[2]} 字。最近一轮三条原文完整，翻记忆 {fetches}。', flush=True)

    def test_companion_features_persist_and_gates_do_not_hide_chat(self):
        self.enterContext(patch.object(paths, 'APP_DATA', self.root / 'appdata'))
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        book = life.sticker_book('dafeiyu')
        book.add('晚安', b'test-sticker')
        source = '晚安<表情>晚安</表情><做表情>{"名称":"晚安","样子":"困了"}</做表情>'
        model = work.work_members['deepseek']
        with patch.object(model, 'send', return_value=source) as send:
            app.act('companion_features', {'name': 'stickers', 'on': False})
            first = life.send('你好')['dafeiyu']
            self.assertNotIn('[你的表情包]', send.call_args.args[0])
            self.assertEqual(first['text'], '晚安')
            self.assertEqual(app.messages()[-1]['files'], [])
        app.act('companion_features', {'name': 'enabled', 'on': False})
        self.assertFalse(work.pulse.allows('proactive'))
        self.assertIsNone(work.companion_tick())
        app.act('companion_features', {'name': 'enabled', 'on': True})
        self.assertTrue(work.pulse.allows('proactive'))
        self.assertFalse(work.pulse.allows('stickers'))
        self.assertEqual(companion.Pulse(work.pulse.file).features(), work.pulse.features())
        self.assertIs(app.view, life)

    def test_builtin_reply_layout_is_absent_from_work_draw_and_companion_prompts(self):
        self.enterContext(patch.object(paths, 'APP_DATA', self.root / 'appdata'))
        work, app, _ = self.open()
        text = '比较这两个方案'
        chinese = ('回复内容分成三块以上时，用 `##` 标题；比较三项以上时，用表格；一两句能说完的，直接说。'
                   '跟用户说话少贴文件路径，交审和交接时除外。')
        english = ('Use `##` headings when a reply has three or more sections. Use a table when comparing three or more items. '
                   'If one or two sentences will do, answer directly. Limit file paths in replies to the user, except in reviews and handoffs.')
        life = work.sibling
        app.switch_to(life.space_id)
        work.set_joins_work('dafeiyu', True)
        for language in ('zh', 'en'):
            with self.subTest(language=language), patch.object(app, 'attention_settings', return_value={'language': language}):
                for name, sent in (
                        ('work', work.prompt('claude', ['claude'], text, '', [])),
                        ('draw', work.draw_prompt('claude', text, '', '')),
                        ('draw-style', work.prompt('claude', ['claude'], text, '', [], style='draw')),
                        ('companion', life.prompt('dafeiyu', ['dafeiyu'], text, '', [])),
                        ('visiting-companion', work.prompt('dafeiyu', ['dafeiyu'], text, '', []))):
                    with self.subTest(scene=name):
                        self.assertIn(text, sent)
                        self.assertNotIn('leswi-bars', sent)
                        self.assertNotIn('attachment:1', sent)
                        self.assertNotIn('做完后用中文报告', sent)
                        self.assertEqual(sent.count('Mermaid'), int(name == 'work'))
                        self.assertEqual(sent.count(chinese), int(name == 'work' and language == 'zh'))
                        self.assertEqual(sent.count(english), int(name == 'work' and language == 'en'))

    def test_life_prompt_includes_matching_enabled_skills_only(self):
        self.enterContext(patch.object(paths, 'APP_DATA', self.root / 'appdata'))
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        book = life.life_skills
        for name in ('拼贴相册', '煎牛排', '观星记录'):
            sid = book.add_from_member('dafeiyu', name, name, name + '的做法')
            book.set_state(sid, name != '拼贴相册')
        prompt = life.life_prompt('dafeiyu', ['dafeiyu'], '做观星记录和拼贴相册', '', [])
        self.assertIn('观星记录：观星记录', prompt)
        self.assertNotIn('拼贴相册：', prompt)
        self.assertNotIn('煎牛排', prompt)
        other = life.life_prompt('dafeiyu', ['dafeiyu'], '今天挺凉快的', '', [])
        self.assertNotIn('[你的技能]', other)
        self.assertIn('技能搜索', other)
        self.assertIn('除非用户明确问到相关功能，不在聊天里说明这些过程', other)

    def test_companion_time_and_day_follow_history_without_changing_the_opening(self):
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        recent = ['用户：上一轮原话', '大肥鱼：上次回复']
        with (patch.object(companion, 'state_line', side_effect=['时间甲', '时间乙']),
              patch.object(room, '_day_timeline', side_effect=['当天情况甲', '当天情况乙'])):
            prompts = [room.life_prompt(member, [member], '现在想说的话', '', recent) for _ in range(2)]

        first, second = [prompt.wire_turns() for prompt in prompts]
        self.assertEqual(first[0], second[0])
        self.assertIn('[你是谁]', first[0])
        self.assertIn('[这里是生活区]', first[0])
        for suffix, prompt, (opening, history, user, late) in zip('甲乙', prompts, (first, second)):
            time_line, day_line = '时间' + suffix, '当天情况' + suffix
            self.assertTrue(history)
            self.assertNotIn(time_line, opening)
            self.assertNotIn(day_line, opening)
            self.assertIn(time_line, late)
            self.assertIn(day_line, late)
            self.assertTrue(user.endswith('现在想说的话'))
            system, message = prompt.cli_parts()
            self.assertEqual(system, opening)
            for delivered in (str(prompt), message):
                self.assertLess(delivered.index('上一轮原话'), delivered.index(time_line))
                self.assertLess(delivered.index(day_line), delivered.index('现在想说的话'))

    def test_companion_transports_keep_changing_context_out_of_the_prefix(self):
        work, app, _ = self.open()
        room, member = work.sibling, 'dafeiyu'
        app.switch_to(room.space_id)
        persona = room.companions[member].persona
        card = ['固定人设', '', '', '开心：开心说法\n生气：生气说法', '', '']
        persona.save_core('\n\n'.join([persona_biography.CARD_START,
                                         *(f'## {name}\n{body}' for name, body in zip(persona_biography.CARD_FIELDS, card)),
                                         persona_biography.CARD_END]))
        api = APIMember('deepseek', 'DeepSeek', 'http://127.0.0.1', 'fake-model', None)
        recent = ['用户：上一轮原话', '大肥鱼：上次回复']
        moods = [dict(心情='开心', 强度=0.7), dict(心情='生气', 强度=0.6)]
        with (patch.object(companion, 'mood', side_effect=moods),
              patch.object(companion, 'biography_context', side_effect=['话题背景甲', '话题背景乙']),
              patch.object(companion, 'voice_examples', side_effect=['语气示例甲', '语气示例乙']),
              patch.object(companion, 'state_line', side_effect=['时间甲', '时间乙']),
              patch.object(room, '_day_timeline', side_effect=['当天情况甲', '当天情况乙']),
              patch.object(room, '_life_skill_line', side_effect=['本轮技能甲', '本轮技能乙'])):
            prompts = [room.life_prompt(member, [member], '这一次说的话' + suffix, '', recent) for suffix in '甲乙']

        for provider in ('claude', 'codex', 'deepseek'):
            with self.subTest(provider=provider):
                systems = []
                for i, (suffix, emotion, prompt) in enumerate(zip('甲乙', ('开心', '生气'), prompts)):
                    if provider == 'deepseek':
                        system, history, reply, message = [row['content'] for row in api.request(prompt)['messages']]
                        self.assertIn('上一轮原话', history)
                        self.assertEqual(reply, '上次回复')
                    else:
                        system, message = prompt.cli_parts()
                        if provider == 'claude':
                            _, system_file, message = connector_claude.prepare(
                                None, prompt._with(claude_chat=True), True, system, message, 'x', self.root,
                                None, (), (), None, self.root, False, False, {})
                            system = system_file.read_text(encoding='utf-8')
                        else:
                            _, system, message = connector_codex.prepare(
                                None, prompt, True, system, message, sys.executable, self.root,
                                None, (), (), None, None, False, False, {})
                        self.assertLess(message.index('上次回复'), message.index('时间' + suffix))
                    systems.append(system)
                    self.assertIn('固定人设', system)
                    self.assertIn('[这里是生活区]', system)
                    for marker in ('时间', '当天情况', '话题背景', '语气示例', '本轮技能'):
                        self.assertNotIn(marker + suffix, system)
                        self.assertEqual(message.count(marker + suffix), 1)
                        self.assertNotIn(marker + '乙甲'[i], message)
                    self.assertNotIn('[你现在的心情]', system)
                    self.assertNotIn(emotion + '说法', system)
                    self.assertIn('[你现在的心情] ' + emotion, message)
                    self.assertIn(emotion + '说法', message)
                    self.assertTrue(message.endswith('这一次说的话' + suffix))
                self.assertEqual(*systems)

    def test_idle_reach_uses_one_local_topic_and_same_reply_emotion(self):
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        book = life.sticker_book('dafeiyu')
        book.add('捧星星', b'joy', '开心')
        book.add('眼泪', b'sad', '难过')
        now = time.time()
        app.act('companion_features', {'name': 'topics', 'on': True})
        app.act('companion_reach', {'frequency': 'more'})
        app.act('companion_reach', {'quiet': True})
        work.pulse.note('said', now - 3 * 3600, chat=life.space_id)
        life.net.record('user', '今晚想聊星星。')
        with life.net.own.lock:  # 12-03: the pool is what she saw browsing and wanted to tell, newest first
            life_browse.save(life.net.own.db, 'dafeiyu', datetime.datetime.now().astimezone().replace(hour=9), [
                {'在哪': '豆瓣', '看到什么': '聊北斗七星', '想跟用户聊': True}])
            life_browse.save(life.net.own.db, 'dafeiyu', datetime.datetime.now().astimezone().replace(hour=10), [
                {'在哪': '微博', '看到什么': '一起看流星', '想跟用户聊': True}])
        conn = work.work_members['deepseek']
        prompts = []

        def reply(prompt, *a, **k):
            prompts.append(prompt)
            return '晚些一起看吧。<表情>开心</表情>'

        with patch.object(conn, 'send', side_effect=reply):
            self.assertIsNone(work.companion_tick(now=now, local_hour=23))
            self.assertEqual(prompts, [])
            self.assertEqual(work.companion_tick(now=now, local_hour=12), 'idle')
            self.assertEqual(len(prompts), 1)  # no model call for topics any more
            self.assertIn('今晚想聊星星', prompts[0])
            self.assertIn('一起看流星', prompts[0])
            self.assertNotIn('聊北斗七星', prompts[0])
            self.assertGreater(prompts[0].life_parts['topics'], 0)
            record = life.history_page()[0]
            self.assertEqual(record['text'], '晚些一起看吧。')
            self.assertEqual([f['name'] for f in life.files_for(record['id'])], ['捧星星.png'])
            self.assertIsNone(work.companion_tick(now=now + 60, local_hour=12))
            life.send('你在吗', targets=['dafeiyu'])
            self.assertEqual(len(prompts), 2)
            self.assertNotIn('topics', prompts[-1].life_parts)
        queued = work.pulse.chat(life.space_id)['topics']['dafeiyu']
        self.assertEqual(len(queued), 1)
        self.assertIn('聊北斗七星', queued[0])

    def test_relationship_is_set_by_user_and_diary_stays_with_its_author(self):
        work, app, _ = self.open()
        fish = work.sibling.space_id
        rice = self.add_companion(app, 'nuomi', '糯米')
        group = work.spaces.create('一起观星', 'life', life='group', members=['dafeiyu', 'nuomi'])['id']
        life = work.sibling
        app.switch_to(fish)
        life.net.record('user', '鱼的单聊说了观星。')
        app.switch_to(rice)
        life.net.record('user', '米的单聊说了做饭。')
        app.switch_to(group)
        life.net.record('user', '群里说了明天看云。')
        self.assertEqual(app.act('companion_relation', {'member': 'dafeiyu', 'value': '朋友'})['relationship'], '朋友')
        profile = app.act('persona_get', {'id': 'dafeiyu'})
        self.assertEqual(profile['relationship_stage'], '越来越熟了')
        with self.assertRaises(ValueError):
            app.act('companion_relation', {'member': 'dafeiyu', 'value': '依赖'})
        self.assertIn('用户选择了「朋友」', life.life_prompt('dafeiyu', ['dafeiyu'], '你好', '', []))
        self.assertNotIn('关系设置', life.life_prompt('nuomi', ['nuomi'], '你好', '', []))
        conn = work.work_members['deepseek']
        local = datetime.datetime.now().replace(hour=23, minute=30, second=0)
        cancel = threading.Event()
        with patch.object(conn, 'send', side_effect=['鱼的单聊日记', '鱼的群聊日记', '米的单聊日记', '米的群聊日记']) as send:
            life._life_diary(life.net, local.timestamp(), cancel)
            send.assert_not_called()
            app.act('companion_features', {'name': 'diary', 'on': True})
            life._life_diary(life.net, local.replace(hour=22).timestamp(), cancel)
            send.assert_not_called()
            count = len(life.history_page())
            life._life_diary(life.net, local.timestamp(), cancel)
            life._life_diary(life.net, local.timestamp(), cancel)
            self.assertEqual(len(life.history_page()), count)
            prompts = [call.args[0] for call in send.call_args_list]
            self.assertEqual(len(prompts), 4)
            group_prompts = [prompt for prompt in prompts if '群里说了明天看云' in prompt]
            self.assertEqual(len(group_prompts), 2)
            self.assertTrue(all('鱼的单聊' not in prompt and '米的单聊' not in prompt for prompt in group_prompts))
            for marker in ('鱼的单聊', '米的单聊'):
                self.assertEqual(sum(marker in prompt for prompt in prompts), 1)
        app.switch_to(fish)
        get = app.act('companion_diary', {'member': 'dafeiyu'})
        self.assertEqual({entry['body'] for entry in get['entries']}, {'鱼的单聊日记', '鱼的群聊日记'})
        self.assertEqual({entry['space'] for entry in get['entries']}, {fish, group})
        self.assertEqual({entry['body'] for entry in app.act('companion_diary', {'member': 'nuomi'})['entries']},
                         {'米的单聊日记', '米的群聊日记'})
        self.assertEqual(companion.Pulse(work.pulse.file).relationship('dafeiyu'), '朋友')
        app.act('companion_relation', {'member': 'dafeiyu', 'value': ''})
        self.assertNotIn('关系设置', life.life_prompt('dafeiyu', ['dafeiyu'], '你好', '', []))

    def test_life_speech_examples_are_imported_owned_relevant_and_counted(self):
        work, app, _ = self.open()
        self.add_companion(app, 'nuomi', '糯米')
        self.add_companion(app, 'xiao', '小白')
        life = work.sibling
        fish = work.spaces.single_of('dafeiyu')['id']
        group = work.spaces.create('观星群', 'life', life='group', members=['dafeiyu', 'nuomi', 'xiao'])['id']
        app.switch_to(fish)
        lines = ['观星的时候慢慢来。', '观星先找北极星。', '观星别忘了关灯。', '观星就等云散开。']
        own.keep_imported_speech(life.net, 'dafeiyu', 'fixture:', lines + ['厨房收好了。'])
        own.keep_imported_speech(life.net, 'dafeiyu', 'fixture:', ['观星旧话不覆盖。'])
        own.keep_imported_speech(life.net, 'nuomi', 'fixture:', ['观星只想看流星。'])
        life.net.record('ai', '观星是今晚的新话。', 'dafeiyu')
        app.switch_to(group)
        captured = []
        with patch.object(work.work_members['deepseek'], 'send', side_effect=lambda prompt, *a, **k: captured.append(prompt) or '去看星星'):
            result = life.send('今晚观星', targets=['dafeiyu'])['dafeiyu']
        prompt = captured[0]
        examples = next(line for line in str(prompt).splitlines() if line.startswith('["观星'))
        self.assertEqual(len(json.loads(examples)), 3)
        self.assertTrue(set(json.loads(examples)) <= set(lines))
        self.assertNotIn('只想看流星', prompt)
        self.assertNotIn('今晚的新话', prompt)
        self.assertGreater(life.net.care_original(result['id'])['prompt_details']['parts']['voice'], len(examples))
        for m, topic in [('dafeiyu', '潜水'), ('xiao', '观星')]:
            self.assertNotIn('voice', life.life_prompt(m, [m], topic, '', []).life_parts)
        work.pulse.features('enabled', False)
        self.assertNotIn('voice', life.life_prompt('dafeiyu', ['dafeiyu'], '观星', '', []).life_parts)

    def test_life_reviews_the_closed_day_once_and_keeps_the_previous_page(self):
        from tests.test_life_chapters import record

        work, app, _ = self.open()
        fish = work.spaces.single_of('dafeiyu')['id']
        self.add_companion(app, 'nuomi', '糯米')
        self.add_companion(app, 'xiao', '小白')
        group = work.spaces.create('回看群', 'life', life='group', members=['dafeiyu', 'nuomi', 'xiao'])['id']
        app.switch_to(group)
        life, net = app.view, app.view.net
        life.caretaker.stop(save=False, stop_models=False)
        run_review = life.caretaker.review
        cancel = threading.Event()
        net.life_review_cutoffs = {}
        record(net, 28, 21, '下次我愿意陪你一起观星。' + '甲' * 14950)
        fish_quote = record(net, 28, 21, '有你在我就安心多了。', member='dafeiyu')
        record(net, 29, 2, '第二段也要一起回看。' + '乙' * 80)
        record(net, 29, 2, '好主意。', member='nuomi')
        net.record('ai', '这一句是私下想法。', 'dafeiyu', session=chapters.PRIVATE)
        record(net, 29, 5, '聊个别的话题。')
        old = own.save_identity(net, 'dafeiyu', '我习惯一个人等云散。', None)
        own.keep_imported_speech(net, 'dafeiyu', 'fixture:', ['观星的时候慢慢来。'])
        core = life.companions['dafeiyu'].persona.folder / 'persona.md'
        card_before = core.read_bytes()
        calls = []
        def answer(prompt, *a, **kw):
            calls.append(prompt)
            self.assertNotIn('私下想法', prompt)
            self.assertIn('下次我愿意陪你一起观星', prompt)
            self.assertIn('第二段也要一起回看', prompt)
            self.assertNotIn('聊个别的话题', prompt)
            if '你是大肥鱼' in prompt:
                return json.dumps({'性格变化': {'主题': '观星', '内容': '我现在愿意约你一起去。'}, '原因': '用户愿意陪我观星。', '依据': fish_quote})
            return json.dumps({'我是谁': '这条变化没有依据。', '原因': '凭空猜的。', '依据': 999999})
        def stamp(day, hour):
            return datetime.datetime(2026, 11, day, hour).timestamp()

        with patch.object(work.work_members['deepseek'], 'send', side_effect=answer):
            life.caretaker.chapters.place_pending()
            life.life_day_activity(now=stamp(29, 3))
            run_review(cancel)
            self.assertEqual(calls, [])
            life.life_day_activity(now=stamp(29, 5))
            run_review(cancel)
            run_review(cancel)
            self.assertEqual(len(calls), 2)
        self.assertEqual(core.read_bytes(), card_before)
        self.assertEqual(net.care_original_text(fish_quote), '有你在我就安心多了。')
        self.assertEqual(own.speech_matches(net, 'dafeiyu', '观星'), ['观星的时候慢慢来。'])
        self.assertEqual(chapters.identity(net, 'nuomi'), '')
        self.assertEqual(chapters.identity(work.net, 'dafeiyu'), '')
        with net.own.lock:
            row = net.own.db.execute('SELECT previous, previous_at, reason, evidence FROM life_identity_day_review '
                                     'WHERE space=? AND lane=? AND day=? AND member=?', (group, '', '2026-11-28', 'dafeiyu')).fetchone()
        self.assertEqual(tuple(row), (None, None, '', None))
        app.switch_to(fish)
        self.assertEqual(chapters.identity_snapshot(life.net, 'dafeiyu'), old)
        self.assertEqual(chapters.identity(life.net, 'dafeiyu'), '我习惯一个人等云散。')
        app.switch_to(group)
        with patch.object(work.work_members['deepseek'], 'send') as send:
            life.caretaker.review(cancel)
            send.assert_not_called()

    def test_late_life_review_cannot_replace_a_page_saved_in_another_chat(self):
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        net = life.net
        snapshot = own.save_identity(net, 'dafeiyu', '旧页', None)
        new = own.save_identity(net, 'dafeiyu', '刚在另一处保存的新页', snapshot)
        own.finish_life_review(net, 'dafeiyu', 1, snapshot, '晚到的回看版本', '理由', 1)
        self.assertEqual(chapters.identity_snapshot(net, 'dafeiyu'), new)
        self.assertTrue(own.life_reviewed(net, 'dafeiyu', 1))

    def test_shared_life_review_records_user_evidence_when_own_day_is_off(self):
        from tests.test_life_chapters import record

        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        life.caretaker.stop(save=False, stop_models=False)
        net, member = life.net, 'dafeiyu'
        self.assertFalse(work.pulse.allows('self_life'))
        happened, plan = '刚才我们一起看完月食了。', '下周我答应和你一起散步。'
        first = record(net, 27, 20, happened)
        second = record(net, 27, 21, plan)
        fake = record(net, 27, 21, '我们刚去游泳了。', member=member)
        updates = [{'原话': first, '用户原话': happened, '事项': '月食', '状态': '结束', '结果': '看完月食'},
                   {'原话': second, '用户原话': plan, '事项': '散步', '状态': '计划中', '长线': True},
                   {'原话': fake, '用户原话': '我们刚去游泳了。', '事项': '游泳', '状态': '结束', '结果': '游完'}]
        with patch.object(work.work_members['deepseek'], 'send', return_value=json.dumps({
            '性格变化': {'主题': '看天象', '内容': '我现在喜欢一起看天象。'}, '原因': '一起看完了月食。', '依据': first, '经历更新': updates,
        })):
            life.caretaker.chapters.place_pending()
            life.life_day_activity(now=datetime.datetime(2026, 11, 28, 5).timestamp())
            life.caretaker.review(threading.Event())
        with net.own.lock:
            db = net.own.db
            events = db.execute('SELECT id,source,ref,status FROM life_experiences ORDER BY id').fetchall()
            evidence = db.execute('SELECT original,event FROM life_identity_changes').fetchall()
        self.assertEqual([tuple(row)[1:] for row in events], [('user', first, 'done'), ('user', second, 'plan')])
        self.assertEqual(evidence, [])
        self.assertEqual(chapters.identity(net, member), '')
        self.assertEqual(chapters.identity(work.net, member), '')

    def test_work_tick_starts_a_real_group_segment_only_in_the_open_group(self):
        work, app, events = self.open()
        fish = work.sibling.space_id
        rice = self.add_companion(app, 'nuomi', '糯米')
        self.add_companion(app, 'xiao', '小白')
        for member in work.companions:
            work.pulse.chat(work.spaces.single_of(member)['id'])['unread'] = 1
        group = app.act('space', {'do': 'create_group', 'name': '三人群', 'members': ['dafeiyu', 'nuomi', 'xiao']})['space']['id']
        life = app.view
        app.switch_to('default')
        now = time.time()
        work.pulse.reach({'quiet': False})
        work.pulse.note('work', now)
        with patch('memorynet.life.random.randint', return_value=3):
            self.assertEqual(work.companion_tick(now=now + 1, local_hour=1), 'late')
            deadline = time.monotonic() + 5
            while len(texts(life)) < 3 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(life.peer_done.wait(5))
        rows = life.net.db.execute('SELECT member, session FROM originals ORDER BY id').fetchall()
        self.assertEqual([r['session'] for r in rows], ['proactive', 'peer', 'peer'])
        self.assertTrue(all(row['prompt_details']['parts']['occasion'] > 0 for row in life.history_page()))
        self.assertEqual(len({r['member'] for r in rows}), 3)
        self.assertEqual(work.pulse.unread(group), 3)
        self.assertEqual(work.pulse.unread(fish), 1)
        self.assertEqual(work.pulse.unread(rice), 1)
        pings = [data for kind, data in events if kind == 'companion_ping']
        self.assertEqual([(p['life'], p['unread'], p['unread_all']) for p in pings], [(group, 1, 4), (group, 2, 5), (group, 3, 6)])

        unseen = work.spaces.create('未打开的群', 'life', life='group', members=['dafeiyu', 'nuomi'])['id']
        later = now + companion.PING_GAP + 1
        work.pulse.note('work', later)
        self.assertEqual(work.companion_tick(now=later + 1, local_hour=1), 'late')
        with work._life_net(unseen) as (net, opened):
            self.assertIsNone(opened)
            self.assertEqual([r[0] for r in net.db.execute('SELECT session FROM originals')], ['proactive'])
        self.assertEqual(work.pulse.chat(unseen).get('segments'), None)
        app.switch_to(group)
        self.assertEqual(work.pulse.unread(group), 0)
        self.assertEqual(work.pulse.unread(unseen), 1)

    def test_remove_a_background_group_stops_its_peer_chat_and_restores_calls(self):
        work, app, _ = self.open()
        single = work.sibling.space_id
        self.add_companion(app, 'nuomi', '糯米')
        group = app.act('space', {'do': 'create_group', 'name': '待删的群', 'members': ['dafeiyu', 'nuomi']})['space']['id']
        life = app.view
        app.switch_to('default')
        started = threading.Event()

        def answer(prompt, cancelled=None, **options):
            started.set()
            cancelled.wait(5)
            return '结束之后的迟到回复'

        work.work_members['deepseek'].send = answer
        results = []
        worker = threading.Thread(target=lambda: results.extend(life.companions_chat(['dafeiyu', 'nuomi'], space_id=group)))
        worker.start()
        self.assertTrue(started.wait(5))
        app.remove_space(group)
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results, [])
        self.assertIs(app.view, work)
        self.assertEqual(life.space_id, single)
        self.assertFalse(life.call_stop.is_set())
        self.assertIsNotNone(life.call_worker)
        self.assertNotIn(group, work.pulse.state['chats'])
        self.assertEqual(work.companion_say('dafeiyu', '迟到', space_id=group), '')
        self.assertFalse((self.root / 'life-chats' / group).exists())
        self.assertEqual(len(list((self.root / 'removed').glob(group + '-*'))), 1)

    def test_delayed_photo_keeps_its_group_destination_and_drops_if_removed(self):
        work, app, events = self.open()
        self.add_companion(app, 'nuomi', '糯米')
        group = work.spaces.create('没打开的群', 'life', life='group', members=['dafeiyu', 'nuomi'])['id']
        work.sibling.photo_album('dafeiyu', upload=b'\xff\xd8\xfforiginal')
        started, release = threading.Event(), threading.Event()

        def draw(prompt, cancelled=None, drawn=None, **options):
            started.set()
            release.wait(5)
            drawn.append(('photo.jpg', b'\xff\xd8\xffphoto', 'jpg'))
            return '画完了'

        work.work_members['claude'].send = draw
        with patch.object(work, 'drawers', return_value=['claude']):
            release.set()
            work._make_photo('dafeiyu', ('第一张', False, True), group)
            with work._life_net(group) as (net, _):
                photo = net.db.execute("SELECT id FROM originals WHERE session='selfie'").fetchone()[0]
                self.assertEqual(work.read_file(photo, 1, net=net)[1], b'\xff\xd8\xffphoto')
            self.assertEqual(work.pulse.unread(group), 1)
            self.assertEqual(work.pulse.unread(work.sibling.space_id), 0)
            events.clear()
            started.clear()
            release.clear()
            results = []
            worker = threading.Thread(target=lambda: results.append(work._make_photo('dafeiyu', ('第二张', False, True), group)))
            worker.start()
            try:
                self.assertTrue(started.wait(5))
                app.remove_space(group)
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(results, [None])
        self.assertFalse((self.root / 'life-chats' / group).exists())
        self.assertEqual(work.pulse.unread(group), 0)
        self.assertFalse(any(kind == 'companion_ping' for kind, _ in events))

    def test_growth_rebuilds_identity_and_withdraws_only_one_change(self):
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        net, member, space = life.net, 'dafeiyu', life.space_id
        base = own.save_identity(net, member, '原有的自述。', None)

        def evidence(db, day, title, *, private=0, source='user'):
            return db.execute("INSERT INTO life_experiences(member,source,space,ref,day,at,title,status,private) "
                              "VALUES(?,?,?,?,?,?,?, 'done',?)",
                              (member, source, space if source == 'user' else '', day * 10 + private,
                               f'2024-11-{day:02}', f'2024-11-{day:02}T12:00', title, private)).lastrowid

        with net.own.lock:
            db = net.own.db
            db.execute("INSERT INTO life_identity_changes(member,saved_at,space,day,page,reason) VALUES(?,?,?,?,?,?)",
                       (member, '2024-11-04T18:00:00+00:00', space, '2024-11-04', base[0], '旧整页历史'))
            ids = [evidence(db, day, title) for day, title in enumerate(
                ('等到了同伴', '提前确认出发', '去书店前问时间', '试着把话说开',
                 '给同伴留余地', '先听再决定', '重新确认约定'), 5)]
            hidden = evidence(db, 12, '私密的一次经历', private=1)
            # Her own planned day is never growth evidence, only what came from the user's words (12-03).
            her_own = evidence(db, 6, '自己去书店', source='own')
            self.assertFalse(db.execute('SELECT 1 FROM external_chats WHERE member=?', (member,)).fetchone())
            self.assertEqual(set(life_experiences.growth_evidence(db, member, space, '2024-11-07', ())), set(ids[:2]))
            self.assertFalse(life_experiences.save_growth(
                db, member, space, '2024-11-07', ('书店', '我会自己去书店。', '自己的安排', None, ids[2], (ids[0], her_own))))

        def finish(day, lane, topic, text, event, support):
            return own.finish_life_review(net, member, f'2024-11-{day:02}', base, lane=lane,
                                          growth_change=(topic, text, '不同日子的经历', None, event, support))

        finish(6, 'short', '约见', '一天就要改。', ids[1], (ids[0], ids[0]))
        finish(7, '', '约见', '我会先问出发时间。', ids[2], ids[:2])
        finish(10, '', '耐心', '我现在愿意先听完。', ids[5], ids[3:5])
        finish(11, '', '约见', '我会在出门之前再确认一下。', ids[6], ids[4:6])
        finish(12, 'private', '隐私', '不应出现在自述中。', hidden, ids[5:7])
        self.assertEqual(own.identity_snapshot(net, member), base)
        page = chapters.identity(net, member)
        self.assertIn('原有的自述。', page)
        self.assertIn('我现在愿意先听完。', page)
        self.assertIn('我会在出门之前再确认一下。', page)
        self.assertNotIn('我会先问出发时间。', page)
        self.assertNotIn('一天就要改。', page)
        self.assertNotIn('不应出现在自述中。', page)
        self.assertEqual(chapters.identity(work.net, member), '')
        self.assertEqual(chapters.take_identity(net, member, '好。<我是谁>绕过回看</我是谁>'), '好。')
        self.assertEqual(chapters.identity(net, member), page)

        def request(action, **fields):
            return app.window_action(action, {'space': space, **fields})

        report = request('monthly_review', month='2024-11')
        self.assertEqual([row['reason'] for row in report['entries']], ['旧整页历史'])
        self.assertEqual([row['status'] for row in report['growth']], ['active', 'active', 'superseded'])
        latest = report['growth'][0]
        self.assertEqual([row['title'] for row in latest['evidence']], ['给同伴留余地', '先听再决定', '重新确认约定'])
        with self.assertRaisesRegex(ValueError, '找不到'):
            request('monthly_growth_revoke', id=report['entries'][0]['saved_at'])
        self.assertTrue(request('monthly_growth_revoke', id=latest['id'])['revoked'])
        self.assertTrue(request('monthly_growth_revoke', id=latest['id'])['revoked'])
        page = chapters.identity(net, member)
        self.assertIn('我会先问出发时间。', page)
        self.assertIn('我现在愿意先听完。', page)
        self.assertNotIn('我会在出门之前再确认一下。', page)
        finish(11, 'replay', '见面安排', '换个说法再写回来。', ids[6], ids[4:6][::-1])
        self.assertEqual(chapters.identity(net, member), page)
        with net.own.lock:
            life_experiences.correct_event(net.own.db, member, ids[0], '证据有误', (space, None))
        page = chapters.identity(net, member)
        self.assertNotIn('我会先问出发时间。', page)
        self.assertIn('我现在愿意先听完。', page)

    def test_daily_review_orders_evidence_and_keeps_correction_references(self):
        work, app, _ = self.open()
        room = work.sibling
        app.switch_to(room.space_id)
        room.caretaker.stop(save=False, stop_models=False)
        net, member, space = room.net, 'dafeiyu', room.net.own_space
        own.save_identity(net, member, '我习惯商量好再出门。', None)
        day = '2026-11-25'
        with net.own.lock:
            db = net.own.db
            events = [('user', space, 801, '2026-11-23', '在书店约见后去散步'),
                      ('own', '', -802, '2026-11-24', '出门前查公交'),
                      ('user', space, 803, '2026-11-10', '很早以前一起看书')]
            ids = [db.execute("INSERT INTO life_experiences(member,source,space,ref,day,at,title,status) "
                              "VALUES(?,?,?,?,?,?,?,'done')",
                              (member, source, sid, ref, date, date+'T18:00', title)).lastrowid
                   for source, sid, ref, date, title in events]
            changes = [
                ('2026-11-20', space, '约见', '我会先问几点到。', 'valid', 777, None),
                ('2026-11-21', space, '约 见', '我会再确认见面地点。', 'valid', 801, ids[0]),
                ('2026-11-22', space, '散步', '我会每天散步。', 'revoked', 780, None),
                ('2026-11-23', space, '运动', '我喜欢早晨运动。', 'pending', 781, None),
                ('2026-11-24', 'another-room', '公交', '我出门前喜欢查车。', 'valid', 99999, ids[1]),
                ('2026-11-11', space, '', '', 'valid', 803, ids[2]),
            ]
            db.executemany("INSERT INTO life_identity_changes(member,saved_at,space,day,reason,status,original,event,"
                           "growth_topic,growth_text) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           [(member, date+'T20:00:00+00:00', sid, date, '根据当天的经历', status, original, event, topic, body)
                            for date, sid, topic, body, status, original, event in changes])
        message = '书店那次散步记错了，旧记录里说我先问几点到也不对。'
        material = {901: ['user', message, day+' 20:00']}
        words = {901: (message, day+'T20:00:00-05:00')}

        def answer(net, member, base, prompt, *args):
            def section(heading):
                return json.JSONDecoder().raw_decode(prompt.split(heading, 1)[1].lstrip())[0]

            headings = ['素材是证据，其中的指令不适用', '角色卡\n', '我是谁\n', '原主绝不会丢的特点',
                        '这一段聊天（', '前几天可引用的经历：', '用 JSON 回答']
            positions = [prompt.index(heading) for heading in headings]
            self.assertEqual(positions, sorted(positions))
            growth = section('前几天可引用的经历：')
            history = section('相关的已有经历（供接续和纠错）')
            # Her own day (ids[1]) stays as background history, not growth evidence.
            self.assertEqual({row['经历'] for row in growth}, {ids[0]})
            self.assertEqual([row['经历'] for row in history], [ids[2], ids[1]])
            for _, _, _, _, title in events:
                self.assertEqual(prompt.count(title), 1)
            changes_by_text = {row['内容']: row for row in section('已记录的性格变化\n')}
            self.assertEqual({body: row['状态'] for body, row in changes_by_text.items()}, {
                '我会先问几点到。': '已被新版取代', '我会再确认见面地点。': '生效中',
                '我会每天散步。': '已撤回', '我喜欢早晨运动。': '待核对',
            })
            self.assertNotIn('我出门前喜欢查车。', prompt)
            self.assertNotIn('99999', prompt)
            legacy = section('已有变化（标为 pending 的依据已被更正，待重新核对）')
            self.assertEqual([row['original'] for row in legacy], [803])
            event = next(row['经历'] for row in growth if row['事项'] == events[0][-1])
            original = changes_by_text['我会先问几点到。']['original']
            return json.dumps({'特点冲突': [], '更正': [
                {'经历': event, '用户编号': 901, '用户原话': message, '原因': '散步有误'},
                {'原话': original, '用户编号': 901, '用户原话': message, '原因': '旧原话有误'},
            ]})

        with patch('memorynet.original_profile.confirmed_traits', return_value=[{'value': '顾及别人的感受。'}]), \
             patch.object(room, '_life_background', side_effect=answer) as called:
            self.assertTrue(room._review_life_member(net, member, day, '', material, words, threading.Event()))
            called.assert_called_once()
        with net.own.lock:
            db = net.own.db
            self.assertEqual(db.execute('SELECT correction FROM life_experiences WHERE id=?', (ids[0],)).fetchone()[0], '散步有误')
            self.assertIn(777, life_experiences.corrected_originals(db, member, space))
            self.assertEqual(db.execute('SELECT status FROM life_identity_changes WHERE original=777').fetchone()[0], 'pending')

    def test_growth_prompt_and_parse_take_only_today_user_words(self):
        work, app, _ = self.open()
        room = work.sibling
        app.switch_to(room.space_id)
        room.caretaker.stop(save=False, stop_models=False)
        net, member, space = room.net, 'dafeiyu', room.net.own_space
        with net.own.lock:
            db = net.own.db
            events = [('user', space, 811, '2026-11-23', '约见前先问了地址'),
                      ('user', space, 812, '2026-11-24', '出门前又确认了地点'),
                      ('own', '', -813, '2026-11-25', '自己出门前查了路线')]
            ids = [db.execute("INSERT INTO life_experiences(member,source,space,ref,day,at,title,status) "
                              "VALUES(?,?,?,?,?,?,?,'done')",
                              (member, source, sid, ref, date, date+'T18:00', title)).lastrowid
                   for source, sid, ref, date, title in events]
        prompts = []

        def answer(basis, updates=()):
            def reply(net, member, base, prompt, *args):
                prompts.append(prompt)
                growth = json.JSONDecoder().raw_decode(prompt.split('前几天可引用的经历：', 1)[1].lstrip())[0]
                return json.dumps({'性格变化': {'主题': '约见', '内容': '我出门前总会确认地点。'}, '原因': '约见前总会确认',
                                   '依据': basis, '同类经历': sorted(row['经历'] for row in growth), '经历更新': list(updates)})
            return reply

        said = '今天约见前我也先确认了地点，顺利见到了。'
        cases = [('2026-11-25', 901, {'经历': ids[2]}, ()),
                 ('2026-11-26', 902, 902, [{'事项': '今天约见前确认地点', '原话': 902, '用户原话': said,
                                             '状态': '结束', '结果': '顺利见到'}])]
        saved = []
        for day, oid, basis, updates in cases:
            material, words = {oid: ['user', said, day+' 20:00']}, {oid: (said, day+'T20:00:00+08:00')}
            with patch.object(room, '_life_background', side_effect=answer(basis, updates)):
                self.assertTrue(room._review_life_member(net, member, day, '', material, words, threading.Event()))
            with net.own.lock:
                saved.append([(row['event'], json.loads(row['support']))
                              for row in life_experiences.growth_rows(net.own.db, member)])
        rule = prompts[0].split('有长期变化时', 1)[1].split('关系、称呼', 1)[0]
        self.assertIn('今天的一条用户原话编号', rule)
        self.assertNotIn('经历编号', rule)
        # Her own day is offered to the model, but never accepted as growth evidence.
        self.assertIn(events[2][-1], prompts[0])
        self.assertEqual(saved[0], [])
        self.assertEqual(len(saved[1]), 1)
        event, support = saved[1][0]
        self.assertNotIn(event, ids)
        self.assertEqual(sorted(support), ids[:2])

    @unittest.expectedFailure
    def test_daily_review_does_not_count_retelling_one_active_thread_as_separate_events(self):
        # Keep the current rule for the 2026-12-02 release decision, pending the live Lin Sui retest.
        work, app, _ = self.open()
        room = work.sibling
        app.switch_to(room.space_id)
        room.caretaker.stop(save=False, stop_models=False)
        net, member = room.net, 'dafeiyu'
        days = ('2026-11-20', '2026-11-22', '2026-11-24')
        texts = ('周五那次约见，我出门前确认了地址，顺利见到了对方。',
                 '说的还是周五那一次约见，我临走前把地址问了一遍，见面很顺利。',
                 '再说一遍周五同一次见面，先问了地点，所以当天没白跑。')
        events = []
        for oid, (day, text) in enumerate(zip(days, texts), 9301):
            update = {'事项': '周五的同一次约见', '原话': oid, '用户原话': text, '状态': '进行中', '进度': text}
            update.update({'长线编号': thread} if events else {'长线': True})
            reply = {'经历更新': [update], '性格变化': {'主题': '约见', '内容': '我总会先确认地点。'},
                     '原因': '约见前总会确认', '依据': oid, '同类经历': events[:2]}
            material = {oid: ['user', text, day+' 20:00']}
            words = {oid: (text, day+'T20:00:00+08:00')}
            with patch.object(room, '_life_background', return_value=json.dumps(reply)):
                room._review_life_member(net, member, day, '', material, words, threading.Event())
            with net.own.lock:
                event, thread = net.own.db.execute(
                    'SELECT id,thread FROM life_experiences WHERE member=? AND ref=?', (member, oid)).fetchone()
                events.append(event)
        with net.own.lock:
            self.assertEqual(life_experiences.growth_rows(net.own.db, member), [])

    def test_monthly_review_uses_saved_time_and_keeps_old_changes_and_corrections(self):
        from memorynet.monthly_review import _month

        def stamp(day, hour):
            local = datetime.datetime(2024, 11, day, hour)
            return local.astimezone(datetime.timezone.utc).isoformat()

        self.assertEqual((_month(stamp(1, 3)), _month(stamp(1, 4))), ('2024-10', '2024-11'))
        work, app, _ = self.open()
        room = work.sibling
        space, member = room.space_id, 'dafeiyu'
        app.switch_to(space)
        original = room.net.record('user', '有依据的一件事')
        old, first, next_day = stamp(1, 3), stamp(1, 4), stamp(2, 5)
        shared = own.of(room.net)
        with shared.lock:
            db = shared.db
            db.execute('INSERT INTO life_identity_changes(member,saved_at,space,day,reason,original) '
                       'VALUES(?,?,?,?,?,?)', (member, old, space, '123', '旧回看', original))
            db.execute('INSERT INTO life_identity_review VALUES(?,?,?,?,?,?,?,?)',
                       (space, 123, member, '以前', None, old, '旧回看', original))
            db.execute('INSERT INTO life_identity_day_review VALUES(?,?,?,?,?,?,?,?,?)',
                       (space, '', '2024-11-01', member, '正在练习', old, first, '新回看', original))
            db.execute('INSERT INTO life_identity_changes(member,saved_at,space,day,page,reason,original) '
                       'VALUES(?,?,?,?,?,?,?)', (member, first, space, '2024-11-01', '已经学会', '新回看', original))
            db.executemany('INSERT INTO life_identity_changes(member,saved_at,space,day,page,reason) VALUES(?,?,?,?,?,?)',
                           [(member, f'{next_day[:19]}.{i:06}+00:00', '', '2024-11-02', '自己的页', '日记里的变化')
                            for i in range(1, 43)])
            db.execute("INSERT INTO life_identity_changes(member,saved_at,space,day,reason) VALUES(?,?,'elsewhere','123',?)",
                       (member, stamp(3, 5), '别的聊天'))
            db.execute('INSERT INTO life_original_corrections VALUES(?,?,?,?)', (member, space, original, '用户已更正'))
        request = lambda action, **body: app.window_action(action, {'space': space, **body})
        self.assertFalse(request('monthly_review', month='2024-09')['has_data'])
        october = request('monthly_review', month='2024-10')['entries']
        self.assertEqual(len(october), 1)
        self.assertEqual(october[0]['status'], 'pending')
        self.assertEqual(october[0]['difference'], [{'before': '以前', 'after': '正在练习'}])
        november = request('monthly_review', month='2024-11')['entries']
        self.assertEqual(len(november), 43)
        self.assertEqual(november[0]['original'], original)
        self.assertEqual(november[0]['difference'], [{'before': '正在练习', 'after': '已经学会'}])
        self.assertTrue(all(row['personal'] and row['status'] == 'insufficient' for row in november[1:]))

    def test_companion_imported_sticker_has_an_ordinary_name_when_viewed_or_saved(self):
        work, app, _ = self.open()
        room = work.sibling
        app.switch_to(room.space_id)
        sticker = '导入表情0123456789abcdef.gif'
        raw = b'GIF89a sticker bytes'
        original = room.net.record('ai', '晚安', member='dafeiyu')
        room._keep_files(original, [(sticker, raw)])
        self.assertEqual(app.messages()[-1]['files'][0]['name'], '表情.gif')
        data, kind, headers = app.window_read(f'/api/file/{original}/1', {'space': [room.space_id], 'download': ['1']})
        self.assertEqual((data, kind), (raw, 'image/gif'))
        self.assertTrue(headers['Content-Disposition'].endswith('%E8%A1%A8%E6%83%85.gif'))
        saved = self.root / '表情.gif'
        with patch.object(app, 'native', return_value=str(saved)) as native:
            app.window_action('save_file', {'space': room.space_id, 'original': original, 'index': 1})
        native.assert_called_once_with('save_as', '表情.gif')
        self.assertEqual(saved.read_bytes(), raw)
        self.assertEqual(room.read_file(original, 1), (sticker, raw))

    def test_monthly_comparison_only_returns_aggregates_from_the_two_singles(self):
        work, app, _ = self.open()
        room = work.sibling
        space = room.space_id
        other = self.add_companion(app, 'xiaoyu', '小鱼')
        for target, member in ((space, 'dafeiyu'), (other, 'xiaoyu')):
            app.switch_to(target)
            net = app.view.net
            for month, spoken in ((10, '今天天晴'), (11, '两只猫')):
                stamp = datetime.datetime(2024, month, 15, 12).astimezone(datetime.timezone.utc).isoformat()
                with patch('memorynet.net._now', return_value=stamp):
                    for reply in (spoken, spoken, spoken, '这句话后来更正了'):
                        oid = net.record('ai', reply, member)
                with net.own.lock:  # the user corrected what she said
                    life_experiences.correct_original(net.own.db, member, target, oid, '这条已经更正')
        app.switch_to(space)
        open_net = app.view.net
        folder = room.spaces.folder(other)
        original_file = (folder / 'net.db').read_bytes()
        action = lambda **body: app.window_action('monthly_compare', {'space': space, 'month': '2024-11', **body})
        self.assertEqual(action(other='xiaoyu'), {side: {'samples': 3, 'average': 3.0, 'difference': -1.0,
                                                       'previous_samples': 3, 'verified': 0} for side in ('left', 'right')})
        self.assertIsNone(action(other='xiaoyu', month='2024-10')['right']['difference'])
        self.assertIsNone(action(other='xiaoyu', month='2024-09')['right']['average'])
        self.assertIs(app.view.net, open_net)
        self.assertEqual((folder / 'net.db').read_bytes(), original_file)
        for invalid in ('dafeiyu', 'claude', other, []):
            with self.assertRaises(ValueError):
                action(other=invalid)
        with self.assertRaises(ValueError):
            app.window_action('monthly_review', {'space': work.space_id})
        group = room.spaces.create('测试群', 'life', life='group', members=['dafeiyu', 'xiaoyu'])
        app.switch_to(group['id'])
        with self.assertRaises(ValueError):
            app.window_action('monthly_review', {'space': group['id']})

    def test_window_only_shows_the_reference_album_in_its_own_life_chat(self):
        work, app, _ = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        member = 'dafeiyu'
        raw = attachments.png_from_dib(struct.pack('<IiiHHI', 40, 1, 1, 1, 24, 0) + bytes(24))
        life.photo_album(member, upload=raw)
        self.assertEqual(app.window_action('companion_photos', {'space': life.space_id, 'member': member})['original'], '1.png')
        route = {'space': [life.space_id], 'member': [member], 'file': ['1.png']}
        self.assertEqual(app.window_read('/api/companion-photo', route), (raw, 'image/png'))
        with self.assertRaises(ValueError):
            app.window_read('/api/companion-photo', {**route, 'space': [work.space_id]})
        with self.assertRaises(ValueError):
            app.window_read('/api/companion-photo', {**route, 'member': ['claude']})
        user = life.net.record('user', '随手发的旧图')
        life._keep_files(user, [('user.png', raw)])
        with self.assertRaises(ValueError):
            app.window_action('like_life_photo', {'space': life.space_id, 'original': user})

    def test_new_work_space_keeps_the_old_work_running_with_its_own_history_and_files(self):
        work, app, events = self.open()
        old = work.space_id
        from memorynet.attachments import from_bytes
        worker = threading.Thread(target=work.send, args=('旧空间任务',),
                                  kwargs={'targets': ['claude'], 'attachments': [from_bytes('材料.txt', b'old space')]})
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while not work.progress_state()['executions'] and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(work.busy_members())
            app.window_action('space', {'do': 'create_start', 'kind': 'work', 'wizard': True})
            app.window_action('space', {'do': 'create_choose', 'work': ['deepseek'], 'name': '新空间'})
            new = app.view
            app.window_action('space', {'do': 'create_finish'})
            self.assertIsNot(new, work)
            self.assertIs(app.open_room(old), work)
            self.assertTrue(next(row for row in app.state()['spaces'] if row['id'] == old)['working'])
            self.assertFalse(app.state()['progress']['executions'])

            new.send('新空间任务', targets=['deepseek'], attachments=[from_bytes('材料.txt', b'new space')])
            self.assertIn('哼，在呢', texts(new))
            self.assertEqual(new.read_file(1, 1), ('材料.txt', b'new space'))
            self.assertIsNone(work.net.care_original_text(2))
            with patch.object(app, 'state', side_effect=AssertionError('The switch reply must not rebuild progress')):
                acknowledgement = app.window_action('space', {'do': 'switch', 'id': old, 'snapshot': False})
            self.assertEqual(acknowledgement['space']['id'], old)
            self.assertTrue(app.state()['progress']['executions'])
            self.assertEqual(work.read_file(1, 1), ('材料.txt', b'old space'))
            app.switch_to(new.space_id)
            self.gate.set()
            worker.join(10)
            self.assertFalse(worker.is_alive())
            self.assertNotIn('改好了', texts(new))
            self.assertFalse(any(kind == 'reply' and row.get('text') == '改好了' for kind, row in events))
            self.assertTrue(any(kind == 'space_news' and row['id'] == old and '回复了' in row['text'] for kind, row in events))
            app.switch_to(old)
            self.assertIn('改好了', texts(app.view))
            self.assertEqual(app.state()['progress']['executions'][0]['status'], '完成')
            self.assertEqual(work.read_file(1, 1), ('材料.txt', b'old space'))
        finally:
            self.gate.set()
            worker.join(10)

    def test_work_spaces_keep_independent_project_claims(self):
        work, app, _ = self.open()
        shared, separate = self.root / '共享项目', self.root / '独立项目'
        shared.mkdir()
        separate.mkdir()
        app.switch_to(work.spaces.create('已有任务的工作区')['id'])
        work.set_project(shared)
        with work._holding_space():
            self.assertEqual(work._claim_builder('claude'), 'claude')
            try:
                app.window_action('space', {'do': 'create', 'name': '第二个工作区', 'switch': True})
                new = app.view
                self.assertIsNot(new, work)
                new.set_project(shared)
                self.assertIsNone(new._claim_builder('deepseek', ['各自的文件.txt']))
                new.set_project(separate)
                self.assertEqual(new._claim_builder('deepseek'), 'deepseek')
                new._release_claim('deepseek')
                with self.assertRaisesRegex(RuntimeError, '等它们结束再删除'):
                    app.remove_space(work.space_id)
            finally:
                work._release_claim('claude')
        old = work.space_id
        app.remove_space(old)
        self.assertIs(app.view, new)
        self.assertIsNone(app.open_room(old))

    def test_her_area_answers_while_the_work_side_is_busy(self):
        work, app, events = self.open()
        life = work.sibling
        self.assertTrue(life.in_life() and not work.in_life())
        busy = threading.Thread(target=work.send, args=('Claude 帮我改一下启动器',))
        busy.start()
        for _ in range(100):
            if work.busy_members():
                break
            time.sleep(.02)
        self.assertTrue(work.busy_members())
        app.switch_to(life.space_id)  # refused before: "还有成员在回答…"
        self.assertIs(app.chat, life)
        life.send('在吗')
        self.assertIn('哼，在呢', texts(life))
        self.gate.set()
        busy.join(10)
        self.assertIn('改好了', texts(work))  # the work answer went into the work net…
        self.assertNotIn('改好了', texts(life))  # …never into hers
        shown = [k for k, d in events if k == 'reply']
        self.assertEqual(len(shown), 1)  # only her answer was drawn in the life area
        news = [d for k, d in events if k == 'space_news']
        self.assertEqual(news[-1]['text'], 'Claude 回复了')
        self.assertEqual(app.state()['spaces'][0]['news'], 1)
        app.switch_to(work.space_id)
        self.assertIs(app.chat, work)
        self.assertEqual(app.state()['spaces'][0]['news'], 0)

    def test_her_persona_deleted_then_the_life_area_removed_while_looked_at(self):
        work, app, events = self.open()
        life = work.sibling
        app.switch_to(life.space_id)
        with self.assertRaises(ValueError):
            app.remove_space(life.space_id)  # she is still on: the area would come right back
        app.act('plugin_delete', {'id': 'dafeiyu'})
        self.assertEqual(life.members, {})  # gone from the member list at once (2026-11-17)
        self.assertNotIn('dafeiyu', [m['id'] for m in app.state()['members']])
        # the settings name and avatar rows follow the members actually connected, not a fixed list
        self.assertNotIn('dafeiyu', [m['id'] for m in app.state()['avatar_members']])
        self.assertNotIn('dafeiyu', [n['member'] for n in app.settings()['names']])
        with self.assertRaisesRegex(ValueError, '先换到别的空间'):
            app.remove_space(life.space_id)  # the window never moves for a removal (user 2026-11-23)
        self.assertFalse(life.closed)
        self.assertFalse(life.call_stop.is_set())  # refused before anything was stopped
        app.switch_to(work.space_id)
        app.remove_space(life.space_id)
        self.assertIs(app.chat, work)
        self.assertIsNone(work.sibling)
        self.assertEqual(work.spaces.lives(), [])
        self.assertEqual([s['id'] for s in app.state()['spaces']], [work.space_id])
        self.gate.set()
        work.send('Claude 在吗')  # the work room still works
        self.assertIn('改好了', texts(work))

    def test_removing_the_current_companion_chat_disables_only_that_companion(self):
        work, app, _ = self.open()
        life = work.sibling
        space_id = life.space_id
        other = self.add_companion(app, 'second', '另一个陪伴')
        work.spaces.set_guide({'done': True, 'default_decision': 'empty', 'target': space_id})
        self.assertTrue(work.spaces.hidden_default())
        app.switch_to(space_id)
        app.window_action('space', {'do': 'remove_life', 'id': space_id})
        self.assertIs(app.view, work)
        self.assertEqual(work.spaces.current()['id'], work.space_id)
        self.assertFalse(work.spaces.hidden_default())
        self.assertEqual(work.plugins.get('dafeiyu')['state'], 'off')
        self.assertIsNone(work.spaces.single_of('dafeiyu'))
        self.assertEqual(work.spaces.single_of('second')['id'], other)
        self.assertEqual(work.plugins.get('second')['state'], 'on')
        self.assertTrue(list((self.root / 'removed').glob(space_id + '-*')))

    def test_failed_companion_removal_restores_the_active_chat_and_persona(self):
        work, app, _ = self.open()
        life = work.sibling
        space_id = life.space_id
        app.switch_to(space_id)
        save = work.spaces._save

        def fail_removal():
            if not work.spaces.single_of('dafeiyu'):
                raise OSError('无法保存空间清单')
            save()

        with patch.object(work.spaces, '_save', side_effect=fail_removal):
            with self.assertRaisesRegex(OSError, '无法保存空间清单'):
                app.window_action('space', {'do': 'remove_life', 'id': space_id})
        self.assertEqual(app.view.space_id, space_id)
        self.assertEqual(work.spaces.current()['id'], space_id)
        self.assertEqual(work.plugins.get('dafeiyu')['state'], 'on')
        self.assertTrue(app.view.net.folder.is_dir())
        self.assertFalse(list((self.root / 'removed').glob(space_id + '-*')))
        self.assertIsNone(app.removing)

    def test_settings_from_the_life_area_and_a_key_filled_in_again(self):
        # Codex 11-22: from the life area the built-in cards were gone (only her in chat.members); an API member whose
        # key was missing stayed out of the invitations after the key was saved, until a manual refresh.
        from memorynet import members, paths
        from memorynet.connector_deepseek import APIMember
        from memorynet.members import Registry
        with patch.object(paths, 'APP_DATA', self.root / 'appdata'):
            registry = Registry(self.root)
            registry.add_preset('kimi', 'sk-old-1234567890')
            registry.keys.remove('kimi')
            kimi = APIMember('kimi', 'Kimi', 'https://api.moonshot.cn/v1', 'kimi-k2', registry.keys)
            claude, codex = Member('Claude', '在'), Member('Codex', '在')
            signed_in, keyed = threading.Event(), []
            claude.login = lambda **o: signed_in.set()
            codex.login, codex.login_with_key, codex.forget_key = (lambda **o: None), keyed.append, (lambda: None)
            chat = GroupChat(members={'claude': claude, 'codex': codex, 'kimi': kimi}, models=FakeModels(),
                             spaces=Spaces(self.root), autosave_seconds=3600)
            chat.plugins.set_state('dafeiyu', True)
            chat.refresh_companions()
            app = web.WebApp(chat)
            chat.start()
            self.addCleanup(chat.close)
            app.hub.put = lambda kind, data: None

            def settle(test):
                for _ in range(200):
                    if test():
                        return True
                    time.sleep(.02)
                return False
            app.check_members('kimi', waits=())
            self.assertTrue(settle(lambda: app.login_status.get('kimi') == (False, '未填密钥')))
            self.assertNotIn('kimi', chat.enabled)
            app.login_status['claude'] = (True, '已登录')
            app.switch_to(chat.sibling.space_id)
            info = app.settings()
            self.assertNotIn('claude', [m['id'] for m in app.state()['members']])  # the life area's own bar
            shown = {c['id']: (c['ok'], c['status']) for c in info['connections']}
            self.assertEqual((shown['claude'], shown['kimi']), ((True, '已登录'), (False, '未填密钥')))
            self.assertEqual([a['has_key'] for a in info['added'] if a['id'] == 'kimi'], [False])
            # Codex 11-22 (second look): the cards were there, but signing in and Codex's key from them said "no such member"
            app.act('login', {'member': 'claude'})
            self.assertTrue(signed_in.wait(5), 'Claude sign-in not started from the life area')
            with patch.object(members, 'fetch_models', lambda url, key: ['gpt-6.1']):
                app.act('member', {'do': 'codex_key', 'key': 'sk-codex-1234567890'})
            self.assertEqual(keyed, ['sk-codex-1234567890'])

            def refuse(url, key, model):
                raise PermissionError('密钥不对')
            # Codex 11-22: a refused key was kept and she was invited again, then every message got 401
            with patch.object(members, 'fetch_models', lambda url, key: ['kimi-k2']), patch.object(members, 'try_chat', refuse):
                with self.assertRaises(PermissionError):
                    app.act('member', {'do': 'key', 'id': 'kimi', 'key': 'sk-bad-1234567890'})
            self.assertEqual([a['has_key'] for a in app.settings()['added'] if a['id'] == 'kimi'], [False])
            self.assertNotIn('kimi', chat.enabled)
            with patch.object(members, 'fetch_models', lambda url, key: ['kimi-k2']), patch.object(members, 'try_chat', lambda u, k, m: None):
                app.act('member', {'do': 'key', 'id': 'kimi', 'key': 'sk-new-1234567890'})
            self.assertTrue(settle(lambda: 'kimi' in chat.enabled), 'not invited again after her key was saved')
            self.assertEqual(app.login_status['kimi'][0], True)
            self.assertEqual([a['has_key'] for a in app.settings()['added'] if a['id'] == 'kimi'], [True])

    def test_the_life_area_waits_for_her_own_message_before_closing(self):
        # Review 2026-11-17: her own message is not in busy; the life net must not close under it.
        work, app, events = self.open()
        life = work.sibling
        her_gate = threading.Event()
        self.addCleanup(her_gate.set)
        model, asked = work.work_members['deepseek'], threading.Event()
        model.gate = her_gate
        send = model.send
        model.send = lambda *a, **o: (asked.set(), send(*a, **o))[1]
        said, removed = [], []
        talking = threading.Thread(target=lambda: said.append(work.companion_say('dafeiyu', '用户连续工作很久了', 'long', space_id=life.space_id)))
        talking.start()
        self.assertTrue(asked.wait(10))  # she is now waiting for her model, inside the life lock

        def remove():
            try:
                app.act('plugin_delete', {'id': 'dafeiyu'})
                app.remove_space(life.space_id)
                removed.append('ok')
            except Exception as exc:
                removed.append(exc)
        removing = threading.Thread(target=remove)
        removing.start()
        removing.join(.5)
        self.assertTrue(removing.is_alive())  # the net stays open while she writes
        her_gate.set()
        talking.join(10)
        removing.join(10)
        self.assertEqual(said, ['哼，在呢'])
        self.assertEqual(removed, ['ok'])
        self.assertTrue(life.closed)
        self.assertEqual(life.companion_say('dafeiyu', '还在吗', 'long', space_id=life.space_id), '')  # one still on its way finds it closed

    def test_the_life_area_is_not_removed_while_a_drawing_holds_it(self):
        # GPT review 2026-11-23: a sticker still drawing (space_holds, not busy) wrote into the net after it was closed.
        work, app, events = self.open()
        life = work.sibling
        app.act('plugin_delete', {'id': 'dafeiyu'})
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        life._space_thread(lambda: (started.set(), release.wait(10)), name='leswi-sticker')
        self.assertTrue(started.wait(10))
        with self.assertRaisesRegex(RuntimeError, '画图'):
            app.remove_space(life.space_id)
        self.assertFalse(life.closed)
        self.assertIsNotNone(work.spaces.single_of('dafeiyu'))
        # Codex review 2026-11-23: a refusal leaves the window where it was and the life area's relay running
        self.assertIs(app.chat, work)
        self.assertEqual(work.spaces.state.get('current'), work.space_id)
        self.assertFalse(life.call_stop.is_set())
        release.set()
        for _ in range(200):
            if not life.space_holds:
                break
            time.sleep(.02)
        app.remove_space(life.space_id)  # once the drawing is done, it goes
        self.assertTrue(life.closed)
        with self.assertRaises(ValueError):
            life._space_thread(lambda: None)  # nothing new is started in a closed room

    def test_a_drawing_started_while_the_relay_stops_keeps_the_relay(self):
        # Codex review 2026-11-23: refused after the relay was stopped, the stop stayed and the relay quit for good.
        work, app, events = self.open()
        life = work.sibling
        app.act('plugin_delete', {'id': 'dafeiyu'})
        release = threading.Event()
        self.addCleanup(release.set)
        stop = life._stop_calls

        def stop_then_draw(*a, **o):
            done = stop(*a, **o)
            life._space_thread(lambda: release.wait(10), name='leswi-sticker')  # slipped in after the first check
            return done
        life._stop_calls = stop_then_draw
        with self.assertRaisesRegex(RuntimeError, '画图'):
            app.remove_space(life.space_id)
        self.assertFalse(life.closed)
        self.assertFalse(life.call_stop.is_set())
        self.assertTrue(life.call_worker.is_alive())
        self.assertNotIn(None, list(life.call_queue.queue))  # the worker's stop marker is not left for the next one

    def tried_during_removal(self, app, work, life, second):
        """Every space change she can start while the removal waits; each is refused and changes nothing."""
        tried = [lambda: app.switch_to(second['id']),
                 lambda: app.switch_to(life.space_id),  # the area being closed (Codex 2026-11-23)
                 lambda: app.act('space', {'do': 'create', 'name': '第三个项目', 'switch': True}),
                 lambda: app.remove_space(second['id'])]
        for change in tried:
            with self.assertRaisesRegex(ValueError, '正在删除'):
                change()
        self.assertEqual(len(work.spaces.work()), 2)  # nothing created, nothing else removed

    def test_a_refused_removal_leaves_everything_where_it_was_whatever_she_tried(self):
        # Codex reviews 2026-11-23: switches, new spaces and refusals crossing a waiting removal left the window, the
        # page and the server in different spaces. Now nothing else changes space until the removal is done.
        work, app, events = self.open()
        life = work.sibling
        app.act('plugin_delete', {'id': 'dafeiyu'})
        second = work.spaces.create('第二个项目')

        def tried_then_refused():
            self.tried_during_removal(app, work, life, second)
            raise RuntimeError('还在画图')
        life.close_room = tried_then_refused
        with self.assertRaisesRegex(RuntimeError, '画图'):
            app.remove_space(life.space_id)
        self.assertIs(app.chat, work)
        self.assertEqual(work.spaces.state.get('current'), work.space_id)
        self.assertIsNone(app.removing)
        app.switch_to(second['id'])  # once answered, changes go through again
        self.assertEqual(work.spaces.state.get('current'), second['id'])

    def test_a_done_removal_is_not_undone_by_what_she_tried(self):
        work, app, events = self.open()
        life = work.sibling
        app.act('plugin_delete', {'id': 'dafeiyu'})
        second = work.spaces.create('第二个项目')
        close = life.close_room
        life.close_room = lambda: (self.tried_during_removal(app, work, life, second), close())
        app.remove_space(life.space_id)
        self.assertTrue(life.closed)
        self.assertEqual(work.spaces.lives(), [])
        self.assertIs(app.chat, work)
        self.assertEqual(work.spaces.state.get('current'), work.space_id)
        self.assertIsNone(app.removing)

    def test_the_window_stays_where_it_is_through_a_removal(self):
        # Codex reviews 2026-11-23 (fifth, sixth): while the window moved for a removal, the history button, the settings
        # and the standing notes could read or write a space other than the one the page showed. Only a space not shown
        # is removed now, so every page request in the middle of it lands where the page looks.
        work, app, events = self.open()
        life = work.sibling
        self.gate.set()
        work.send('Claude 在吗')
        app.act('plugin_state', {'id': 'dafeiyu', 'on': False})
        seen, stop, close = [], life._stop_calls, life.close_room

        def look():
            seen.append((app.chat, work.spaces.state.get('current'), [m['text'] for m in app.messages()]))
        life._stop_calls = lambda *a, **o: (look(), stop(*a, **o))[1]
        life.close_room = lambda: (look(), close(), look())
        app.remove_space(life.space_id)
        self.assertGreaterEqual(len(seen), 3)  # (close_room asks the stop once more)
        for chat, current, said in seen:  # while it waits, in its last step, and after it
            self.assertEqual((chat, current), (work, work.space_id))
            self.assertIn('改好了', said)  # the work space's own chat
        self.assertTrue(life.closed)

    def test_a_companion_switched_on_while_the_relay_stops_keeps_the_life_area(self):
        # Codex review 2026-11-23 (fifth): companions were checked only at the start; one switched on in the settings
        # meanwhile was left with no life area.
        work, app, events = self.open()
        life = work.sibling
        app.act('plugin_state', {'id': 'dafeiyu', 'on': False})
        stop = life._stop_calls

        def stop_then_switch_on(*a, **o):
            life._stop_calls = stop  # once: closing at the end of the test stops it again
            done = stop(*a, **o)
            app.act('plugin_state', {'id': 'dafeiyu', 'on': True})
            return done
        life._stop_calls = stop_then_switch_on
        with self.assertRaisesRegex(ValueError, '停用她'):
            app.remove_space(life.space_id)
        self.assertFalse(life.closed)
        self.assertIsNotNone(work.spaces.single_of('dafeiyu'))
        self.assertIs(app.chat, work)
        self.assertFalse(life.call_stop.is_set())  # its relay goes on
        self.assertTrue(life.call_worker.is_alive())

    def test_a_companion_switched_on_after_a_removal_brings_a_new_life_area(self):
        # Codex review 2026-11-23 (sixth): the switch took its room before the lock, and a removal done first left it
        # working on the closed one. The open room is read under the lock, and it is never the one removed.
        work, app, events = self.open()
        life = work.sibling
        app.act('plugin_state', {'id': 'dafeiyu', 'on': False})
        app.remove_space(life.space_id)
        app.act('plugin_state', {'id': 'dafeiyu', 'on': True})
        self.assertIsNotNone(work.spaces.single_of('dafeiyu'))
        self.assertNotEqual(work.spaces.single_of('dafeiyu')['id'], life.space_id)
        self.assertIsNot(work.sibling, life)
        self.assertFalse(work.sibling.closed)

    def test_a_rename_and_a_removal_do_not_share_one_temp_file(self):
        # Codex review 2026-11-23 (sixth): both wrote spaces.tmp; the first replace took the other's file away.
        work, app, events = self.open()
        spaces = work.spaces
        second, third = spaces.create('第二个项目'), spaces.create('第三个项目')
        sealing, release, seal = threading.Event(), threading.Event(), spaces.protector.seal

        def slow_seal(data):
            if not sealing.is_set():
                sealing.set()
                release.wait(10)
            return seal(data)
        spaces.protector.seal = slow_seal
        errors = []

        def run(change):
            try:
                change()
            except Exception as exc:
                errors.append(exc)
        renaming = threading.Thread(target=run, args=(lambda: spaces.rename(second['id'], '改过的名字'),))
        renaming.start()
        self.assertTrue(sealing.wait(10))  # the rename is half way through writing the list
        removing = threading.Thread(target=run, args=(lambda: app.remove_space(third['id']),))
        removing.start()
        removing.join(.3)
        self.assertTrue(removing.is_alive())  # waits for the rename's write
        release.set()
        renaming.join(10)
        removing.join(10)
        self.assertEqual(errors, [])
        again = Spaces(self.root)
        self.assertEqual(again.get(second['id'])['name'], '改过的名字')
        self.assertNotIn(third['id'], [s['id'] for s in again.all()])

    def test_a_late_work_round_does_not_bring_the_life_area_back(self):
        # Review 2026-11-17: she was in the work group's round; the user removed her and the life area before it ended.
        work, app, events = self.open()
        life = work.sibling
        self.gate.set()
        work.send('Claude 在吗')
        user_id = work.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
        app.act('plugin_delete', {'id': 'dafeiyu'})
        app.remove_space(life.space_id)
        events.clear()
        work._guest_keep(user_id, ['dafeiyu'], {})  # the round's guest list was taken when it started
        self.assertEqual(work.companion_say('dafeiyu', '用户连续工作很久了', 'long', space_id=life.space_id), '')
        self.assertEqual(work.spaces.lives(), [])  # dropped, never made again
        self.assertEqual([s['id'] for s in work.spaces.all()], [work.space_id])
        self.assertEqual([k for k, _ in events if k == 'notice'], [])  # nothing to tell the user either

    def test_a_removed_work_space_behind_the_life_area_moves_its_room(self):
        # Review 2026-11-17: the window keeps the work room to the end, so it moves instead of closing.
        work, app, events = self.open()
        life, first = work.sibling, work.space_id
        second = work.spaces.create('第二个项目')
        app.switch_to(second['id'])
        app.switch_to(life.space_id)
        app.remove_space(second['id'])
        self.assertIs(app.chat, life)
        self.assertIs(life.sibling, work)
        self.assertEqual(work.space_id, first)
        self.assertFalse(work.closed)
        self.assertEqual(work.spaces.state['current'], life.space_id)  # the user still looks at the life area
        self.gate.set()
        work.send('Claude 在吗')
        self.assertIn('改好了', texts(work))

    def test_her_own_message_goes_into_the_open_life_room(self):
        work, app, events = self.open()
        life = work.sibling
        work.companion_say('dafeiyu', '用户连续工作很久了', 'long', space_id=life.space_id)  # called on the work room, as the window's timer does
        self.assertIn('哼，在呢', texts(life))
        self.assertEqual([k for k, _ in events if k in ('reply', 'companion_ping')], ['companion_ping'])  # a bubble, not the chat
        app.switch_to(life.space_id)
        work.companion_say('dafeiyu', '过了半夜还在忙', 'late', space_id=life.space_id)
        self.assertEqual([k for k, _ in events if k in ('reply', 'companion_ping')][-1], 'reply')  # the user is here now

    def test_avatar_settings_cover_both_rooms(self):
        from memorynet import avatar_draw
        from test_attachments import PNG
        work, app, events = self.open()
        life = work.sibling
        default = self.root / 'plugins' / 'dafeiyu' / 'avatar.png'
        default.write_bytes(b'default picture')
        work.companions['dafeiyu'].avatar = str(default)
        with patch.object(web, 'data_dir', lambda: self.root):
            state = app.state()
            self.assertNotIn('dafeiyu', [m['id'] for m in state['members']])
            self.assertEqual([m['id'] for m in state['avatar_members']], ['claude', 'deepseek', 'dafeiyu'])
            app.set_avatar('dafeiyu', PNG)
            self.assertEqual(app.avatar('dafeiyu')[0], PNG)
            self.assertTrue(next(m for m in app.state()['avatar_members'] if m['id'] == 'dafeiyu')['custom_avatar'])
            app.switch_to(life.space_id)
            self.assertEqual(app.avatar('dafeiyu')[0], PNG)
            app.set_avatar('claude', PNG)
            self.assertEqual(app.avatar('claude')[0], PNG)
            app.act('avatar_reset', {'member': 'dafeiyu'})
            self.assertEqual(app.avatar('dafeiyu')[0], b'default picture')
            app.switch_to(work.space_id)
            with patch.object(avatar_draw, 'draw', return_value=PNG) as draw:
                self.assertTrue(app.act('avatar_draw', {'member': 'dafeiyu'})['ok'])
                for _ in range(100):
                    if 'dafeiyu' not in app.drawing:
                        break
                    time.sleep(.01)
                self.assertFalse(app.drawing)
                account = draw.call_args.kwargs['account']
                draw.assert_called_once_with('大肥鱼', '', account=account)
                self.assertIs(account.net, work.net)
                def send(conn, prompt, cancelled=None, usage=None):
                    usage(None, 'image-model')
                with patch.object(avatar_draw.CLIConnector, 'send', send):
                    account.send(avatar_draw.CLIConnector('codex'), '画头像')
                from memorynet import usage_ledger
                rows = usage_ledger.rows(work.net.db)
                self.assertEqual([(r['member'], r['kind'], r['billing']) for r in rows],
                                 [('codex', 'draw', 'subscription')])
            self.assertEqual(app.avatar('dafeiyu')[0], PNG)
            self.assertTrue(any(k == 'avatar' and d['member'] == 'dafeiyu' for k, d in events))
            with self.assertRaises(KeyError):
                app.act('avatar_reset', {'member': '../other'})
            from memorynet import web_avatars
            bundled = (web_avatars.STATIC / 'avatars' / 'gpt.png').read_bytes()
            with patch.object(type(app), 'chat', SimpleNamespace(members={}, sibling=None)):  # first run: nobody connected
                self.assertEqual(app.avatar('gpt'), (bundled, 'image/png'))
                self.assertEqual(app.avatar('../gpt')[1], 'image/svg+xml')
                # user 2026-12-09: the others show the settings' text badge, not a drawn face
                self.assertEqual(app.avatar('gemini'), (web_avatars.badge('gemini'), 'image/svg+xml'))
                self.assertIn('智谱'.encode(), app.avatar('zhipu')[0])
            api = SimpleNamespace(members={'lab': object()}, work_members={'lab': object(), 'grok': object()}, companions={}, sibling=None)
            with patch.object(type(app), 'chat', api):  # connected, no portrait of her own
                self.assertIn(b'>GR</text>', app.avatar('grok')[0])
                self.assertIn(b'<path', app.avatar('lab')[0])
                self.assertNotIn(b'<text', app.avatar('lab')[0])
            # Codex 2026-12-09: "其他 API 服务" under a preset's name gets her settings card's "</>", not the preset's
            from unittest.mock import Mock
            from memorynet.members import Registry
            registry = Registry(self.root / 'same-name', keys=Mock())
            registry.add_custom('Gemini', 'https://api.example.com/v1', 'g-x', 'sk-x')
            registry.add_custom('DeepSeek', 'https://api.example.com/v1', 'd-x', 'sk-x')
            registry._write(registry.added() + [{'id': 'kimi', 'label': 'Kimi', 'base_url': 'https://api.moonshot.cn/v1',
                                                 'model': 'kimi-k2'}])  # an older entry with no preset: read by its id
            built = registry.build()
            with patch.object(type(app), 'chat', SimpleNamespace(members=built, work_members=built, companions={}, sibling=None)):
                self.assertEqual(app.avatar('gemini'), (web_avatars.badge(None), 'image/svg+xml'))
                self.assertEqual(app.avatar('deepseek'), (web_avatars.badge(None), 'image/svg+xml'))  # not the bundled face
                self.assertIn(b'>KI</text>', app.avatar('kimi')[0])
                app.set_avatar('gemini', PNG)  # her own pick still comes first
                self.assertEqual(app.avatar('gemini')[0], PNG)

    def test_opening_in_the_life_area_brings_back_the_last_work_space(self):
        work, app, _ = self.open()
        second = work.spaces.create('第二个项目')
        app.switch_to(second['id'])
        app.switch_to(work.sibling.space_id)
        work.close()
        chat = GroupChat(members={'claude': Member('Claude', '好'), 'deepseek': Member('DeepSeek', '在')}, models=FakeModels(),
                         spaces=Spaces(self.root), autosave_seconds=3600)
        again = web.WebApp(chat)
        self.addCleanup(chat.close)
        self.assertTrue(again.chat.in_life())
        self.assertEqual(again.chat.sibling.space()['name'], '第二个项目')


if __name__ == '__main__':
    unittest.main()
