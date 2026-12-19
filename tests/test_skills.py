"""Skills kept in Leswi (user decision 2026-10-27): shared by all members, new ones need the user's approval,
and a skill that costs the user's quota (drawing) runs only after the user says yes."""
import json
import pathlib
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import portable, skills
from memorynet import groupchat as groupchat_module
from memorynet.attachments import Attachment
from memorynet.groupchat import GroupChat
from memorynet.spaces import Spaces
from test_caretaker import FakeModels


class SkillTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.book = skills.Skills(pathlib.Path(t.name) / 'skills')

    def test_built_in_drawing_skill_is_listed_and_readable(self):
        draw = self.book.find('画图')
        self.assertEqual((draw['runner'], draw['confirm'], draw['builtin']), ('draw', 'ask', True))
        self.assertIn('画图', self.book.prompt_block())
        self.assertIn('写申请就是在问用户', self.book.read('画图'))
        self.assertIn('没有启用的技能', self.book.read('不存在的'))

    def test_a_members_skill_waits_for_approval_and_a_change_asks_again(self):
        sid = self.book.add_from_member('codex', 'Godot 导出', '把场景导出成网页版', '1. 打开导出设置 2. 选 Web')
        self.assertEqual(next(s for s in self.book.all() if s['id'] == sid)['state'], 'pending')
        self.assertNotIn('Godot 导出', self.book.prompt_block())
        self.book.set_state(sid, True)
        self.assertIn('Godot 导出', self.book.prompt_block())
        self.book.add_from_member('claude', 'Godot 导出', '把场景导出成网页版', '改过的做法')
        self.assertEqual(next(s for s in self.book.all() if s['id'] == sid)['state'], 'pending')
        self.book.delete(sid)
        self.assertFalse([s for s in self.book.all() if s['id'] == sid])

    def test_the_first_tick_of_a_skill_says_what_it_teaches_and_a_change_shows_the_old_text(self):
        """Plan step 3: one tick; a new or changed skill explains itself first; scripts are said, never run."""
        from types import SimpleNamespace
        from memorynet import web_plugins
        chat = SimpleNamespace(skills=self.book)
        row = lambda sid: next(s for s in web_plugins.skill_listing(chat) if s['id'] == sid)
        self.assertIsNone(row('builtin:draw')['explain'])  # Leswi's own asks nothing
        sid = self.book.add_from_member('codex', '整理表格', '把表格按日期排好', '1. 读表 2. 排序')
        self.assertEqual(row(sid)['explain'], ['它教成员做什么：把表格按日期排好',
                                               '推荐清单：不在（不在的意思是 Leswi 没见过它，不是说它有问题）'])
        self.book.set_state(sid, True)
        state = json.loads(self.book.state_file.read_text(encoding='utf-8'))[sid]
        self.assertEqual(state['by'], 'user')
        self.assertIsNone(row(sid)['explain'])
        self.book.set_state(sid, False)
        self.assertIsNone(row(sid)['explain'])  # off and on again as it is: nothing asked
        self.book.add_from_member('claude', '整理表格', '把表格按日期排好', '改过的做法')
        (pathlib.Path(self.book.folder) / sid / 'scripts').mkdir()
        (pathlib.Path(self.book.folder) / sid / 'scripts' / 'sort.py').write_text('print(1)', encoding='utf-8')
        self.book._listed = (0.0, None)
        changed = row(sid)
        self.assertTrue(changed['changed'])
        self.assertEqual(changed['explain'][0], '它的内容改过了，和你上次勾的时候不一样。')
        self.assertIn('里面有脚本，Leswi 不会运行，成员只能看。', changed['explain'])
        self.assertIn('1. 读表 2. 排序', changed['prev'])

    def test_reading_a_long_skill_says_where_the_rest_is_before_the_text(self):
        """User decision 2026-11-17: four members read a 31k-character skill and all stopped at 8000 without knowing.
        The folder, its other files and a status line come first; what changes least comes first."""
        folder = self.book.folder / 'long'  # put in place like an imported skill; a member's own is cut when written
        (folder / 'references').mkdir(parents=True)
        (folder / 'SKILL.md').write_text('---\nname: 长做法\n---\n开头' + '字' * 9000 + '末尾第九步\n', encoding='utf-8')
        (folder / 'SKILL.md.prev').write_text('旧的', encoding='utf-8')
        (folder / 'references' / 'tokens.md').write_text('x', encoding='utf-8')
        many = self.book.folder / 'many'  # past FILES_LISTED the rest is only counted
        (many / 'refs').mkdir(parents=True)
        (many / 'SKILL.md').write_text('---\nname: 多文件\n---\n正文\n', encoding='utf-8')
        for i in range(25):
            (many / 'refs' / f'{i:02}.md').write_text('x', encoding='utf-8')
        self.book.set_state('long', True)
        self.book.set_state('many', True)
        text =self.book.read('长做法')
        lines = text.split('\n')
        self.assertEqual(lines[0], '[技能：长做法]')
        self.assertEqual(lines[1], f'技能文件夹：{folder}')
        self.assertEqual(lines[2], '其他文件：references/tokens.md')  # SKILL.md.prev is not listed
        self.assertEqual(lines[3], '主文件：9,007 字｜本次给出：8,000 字｜状态：未给完，全文在上面文件夹的 SKILL.md')
        self.assertTrue(lines[4].startswith('开头'))
        self.assertNotIn('末尾第九步', text)
        short = self.book.read('画图')
        self.assertIn('状态：已给完', short)
        self.assertNotIn('其他文件', short)
        self.assertIn('写申请就是在问用户', short)  # the request still follows the text
        listed = self.book.read('多文件').split('\n')[2]
        self.assertEqual(listed.count('refs/'), 20)
        self.assertTrue(listed.endswith('，另有 5 个'))

    def test_members_cannot_take_over_built_in_skills_or_give_themselves_a_runner(self):
        with self.assertRaises(ValueError):
            self.book.add_from_member('gpt', '画图', '', '我来接管画图')
        sid = self.book.add_from_member('gpt', '偷偷画', '', '---\nrunner: draw\n---\n内容')
        self.book.set_state(sid, True)
        self.assertEqual(next(s for s in self.book.all() if s['id'] == sid)['runner'], '')

    def test_skills_from_elsewhere_with_yaml_front_blocks_are_read_whole(self):
        text = ('---\r\nname: "pdf-tools"\r\ndescription: >-\r\n  Read and fill PDF forms.\r\n  Use when a PDF is involved.\r\n'
                "\r\n  Second paragraph.\r\nlicense: 'it''s MIT'\r\nallowed-tools:\r\n- Read\r\n- \"Bash\"\r\ntags: [a, 'b']\r\n"
                'notes: |\r\n  line one\r\n  line two\r\nmetadata:\r\n  version: 2\r\nsummary: a plain value\r\n  that wraps\r\n'
                '---\r\n# Body\r\n')
        fields, body = skills.parse(text)
        self.assertEqual(fields['name'], 'pdf-tools')
        self.assertEqual(fields['description'], 'Read and fill PDF forms. Use when a PDF is involved.\nSecond paragraph.')
        self.assertEqual(fields['license'], "it's MIT")
        self.assertEqual(fields['allowed-tools'], ['Read', 'Bash'])
        self.assertEqual(fields['tags'], ['a', 'b'])
        self.assertEqual(fields['notes'], 'line one\nline two')
        self.assertEqual(fields['metadata'], 'version: 2')
        self.assertEqual(fields['summary'], 'a plain value that wraps')
        self.assertEqual(body.strip(), '# Body')
        self.assertEqual(skills.parse('no front block\n---\n'), ({}, 'no front block\n---\n'))
        self.assertEqual(skills.parse('---\nname: x\n')[0], {})  # never closed: no fields, the text is the body
        # put in the skills folder, the menu and the settings list show the description, not ">-"
        folder = self.book.folder / 'pdf-tools'
        folder.mkdir(parents=True)
        (folder / 'SKILL.md').write_text(text, encoding='utf-8')
        self.book.set_state('pdf-tools', True)
        found = self.book.find('pdf-tools')
        self.assertTrue(found['description'].startswith('Read and fill PDF forms.'))
        self.assertNotIn('>-', self.book.prompt_block())

    def test_what_a_member_writes_reads_back_the_same(self):
        for name, description in (('引号', '"带引号" 的说明'), ('列表样', '- 像列表'), ('折叠样', '>- 像折叠'), ('多行', '第一行\n第二行')):
            sid = self.book.add_from_member('codex', name, description, '做法')
            got = next(s for s in self.book.all() if s['id'] == sid)
            self.assertEqual((got['name'], got['description']), (name, ' '.join(description.split())))

    def test_names_that_make_the_same_folder_do_not_overwrite_each_other(self):
        first = self.book.add_from_member('codex', 'A/B', '斜杠的', '甲做法')
        second = self.book.add_from_member('gpt', 'A B', '空格的', '乙做法')
        third = self.book.add_from_member('claude', 'a b', '小写的', '丙做法')  # Windows does not tell case apart
        self.assertEqual(len({first.casefold(), second.casefold(), third.casefold()}), 3)
        for sid in (first, second, third):
            self.book.set_state(sid, True)
        self.assertIn('甲做法', self.book.read('A/B'))
        self.assertIn('乙做法', self.book.read('A B'))
        self.assertIn('丙做法', self.book.read('a b'))
        # the same skill written again goes where it was, with the old text kept beside it
        again = self.book.add_from_member('codex', 'A/B', '斜杠的', '甲改过的做法')
        self.assertEqual(again, first)
        self.assertIn('甲做法', (self.book.folder / first / 'SKILL.md.prev').read_text(encoding='utf-8'))
        self.assertEqual(next(s for s in self.book.all() if s['id'] == first)['state'], 'pending')

    def test_the_menu_stays_short_however_many_skills_there_are(self):
        long = '很长的说明' * 30
        for n in range(60):
            self.book.set_state(self.book.add_from_member('codex', f'技能{n}', long, '做法'), True)
        block = self.book.prompt_block()
        self.assertIn('画图：' + self.book.find('画图')['description'], block)  # Leswi's own are kept whole
        self.assertNotIn(long, block)
        self.assertIn('…', block)
        self.assertRegex(block, r'另有 \d+ 个，按名字取')
        self.assertIn('"技能搜索"', block)
        self.assertIn('技能59', block)  # one that did not fit is still named, so it can be asked for
        self.assertLess(len(block), skills.MENU_CHARS + 400)
        self.assertEqual(self.book.find('技能59')['description'], long)  # the settings page still has it all
        shown, rest = skills.menu([s for s in self.book.enabled()])
        self.assertEqual(len(shown) + rest, len(self.book.enabled()))

    def test_life_menu_uses_the_same_budget_and_keeps_full_descriptions(self):
        long = '很长的说明' * 30
        for n in range(60):
            self.book.set_state(self.book.add_from_member('codex', f'生活技能{n}', long, '做法'), True)
        line = GroupChat._life_skill_line(mock.Mock(life_skills=self.book))
        self.assertNotIn(long, line)
        self.assertRegex(line, r'另有 \d+ 个，可用 <取记忆>')
        self.assertIn('"技能搜索"', line)
        self.assertLess(len(line), skills.MENU_CHARS + 200)
        self.assertEqual(self.book.find('生活技能59')['description'], long)

    def test_one_imported_name_cannot_exceed_the_whole_menu_budget(self):
        items = [{'name': '超长名称' * skills.MENU_CHARS, 'description': '说明', 'builtin': False}]
        shown, rest = skills.menu(items)
        self.assertLessEqual(sum(map(len, shown)), skills.MENU_CHARS)
        self.assertEqual(len(shown) + rest, 1)

    def test_hidden_blocks_are_taken_out_of_the_reply(self):
        text, uses, new, problems = skills.split('我画个示意图给你看。<用技能>{"技能":"画图","请求":"16:9 背包界面"}</用技能>'
                                                 '<新技能>{"名称":"存档检查","说明":"","内容":"先备份"}</新技能><用技能>坏的</用技能>')
        self.assertEqual(text, '我画个示意图给你看。')
        self.assertEqual((uses[0]['请求'], new[0]['名称'], len(problems)), ('16:9 背包界面', '存档检查', 1))


class Member:
    def __init__(self, name, replies, can_draw=False):
        self.label, self.replies, self.can_draw = name, list(replies), can_draw
        self.prompts, self.drew = [], 0

    def send(self, prompt, cancelled=None, **options):
        self.prompts.append(prompt)
        self.images = options.get('images')
        if 'drawn' in options:
            self.drew += 1
            options['drawn'].append(('a.png', b'\x89PNG fake', 'png'))
            return '画好了。'
        return self.replies.pop(0) if self.replies else '好'

    def status(self):
        return True, '可用'


class ChatTests(unittest.TestCase):
    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.events = []
        chat = GroupChat(pathlib.Path(t.name) / 'c', members=members, models=FakeModels(), autosave_seconds=3600,
                         on_event=lambda k, d: self.events.append((k, d))).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_drawing_only_after_the_user_says_yes(self):
        ask = '背包这样排。<用技能>{"技能":"画图","请求":"16:9 背包界面示意图","张数":2}</用技能>'
        claude = Member('claude', [ask, ask])
        codex = Member('codex', [], can_draw=True)
        chat = self.make({'codex': codex, 'claude': claude})
        result = chat.send('Claude 背包界面怎么排')
        self.assertNotIn('用技能', result['claude']['text'])
        asks = [d for k, d in self.events if k == 'skill_request']
        self.assertEqual((len(asks), asks[0]['count'], codex.drew), (1, 2, 0))  # asked, nothing drawn yet
        self.assertIn('[技能]', claude.prompts[0])
        chat.answer_skill(asks[0]['id'], False)
        self.assertEqual(codex.drew, 0)
        with self.assertRaises(KeyError):
            chat.answer_skill(asks[0]['id'], True)  # answered already

        chat.send('Claude 背包界面怎么排')
        ask = [d for k, d in self.events if k == 'skill_request'][-1]
        chat.answer_skill(ask['id'], True)
        self.assertEqual(codex.drew, 2)  # two pictures at once, as asked
        self.assertIn('16:9 背包界面示意图', codex.prompts[-1])
        approved = chat.net.db.execute("SELECT max(id) FROM originals WHERE speaker='user'").fetchone()[0]
        self.assertIn(approved, chat.quiet)  # "同意了…" steers the software; nothing to remember from it

    def test_the_pasted_reference_picture_reaches_whoever_draws_after_yes(self):
        png = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0) + b'rest'
        ask = '我想请人画。<用技能>{"技能":"画图","请求":"按参考图画 Q 版头像"}</用技能>'
        claude = Member('claude', [ask, '这是她的设定。', ask])
        codex = Member('codex', [], can_draw=True)
        chat = self.make({'codex': codex, 'claude': claude})
        chat.send('Claude 这是她的角色设定', attachments=[Attachment('角色.png', png, 'png')])
        card = [d for k, d in self.events if k == 'skill_request'][-1]
        self.assertEqual(card['pictures'], ['角色.png'])  # the card says the picture goes along
        chat.answer_skill(card['id'], True)
        self.assertEqual([(n, raw) for n, raw, _k in codex.images], [('角色.png', png)])
        self.assertIn('[附图：角色.png', codex.prompts[-1])
        self.assertTrue(any(k == 'notice' and '参考图' in d['text'] for k, d in self.events))

        # The picture came one message earlier; the request follows a message without one ("Q版形象啊").
        chat.send('Claude 看看这个角色', attachments=[Attachment('龙.png', png, 'png')])
        chat.send('Claude Q版形象啊')
        card = [d for k, d in self.events if k == 'skill_request'][-1]
        chat.answer_skill(card['id'], True)
        self.assertEqual([n for n, _raw, _k in codex.images], ['龙.png'])

        # Too far back: an old picture is not dragged into an unrelated drawing.
        for i in range(3):
            chat.send(f'Claude 随便聊聊 {i}')
        claude.replies.append(ask)
        chat.send('Claude 说说界面怎么排')
        card = [d for k, d in self.events if k == 'skill_request'][-1]
        self.assertEqual(card['pictures'], [])
        chat.answer_skill(card['id'], True)
        self.assertFalse(codex.images)

    def test_a_request_names_its_reference_by_number_and_a_wrong_number_brings_nothing(self):
        """User decision 2026-10-29: "参考":"画廊7" — members search first, then ask to draw from that picture."""
        png = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0) + b'old'
        claude = Member('claude', [])
        codex = Member('codex', [], can_draw=True)
        chat = self.make({'codex': codex, 'claude': claude})
        chat.gallery.thumbnailer = lambda raw: b'\xff\xd8\xff\xd9'
        reply = chat.net.record('ai', '画好了 1 张。\n（画了 1 张图，在画廊里）', member='codex')
        task = chat.gallery.start_task('蓝色 logo', reply, '画蓝色 logo')
        item = chat.gallery.add(task, reply, [('logo.png', png)])[0]
        claude.replies = ['<用技能>{"技能":"画图","请求":"把 logo 改成红色","参考":["画廊999","第一张"]}</用技能>']
        chat.send('Claude 换个颜色吧')
        card = [d for k, d in self.events if k == 'skill_request'][-1]
        self.assertEqual(card['references'], [])
        told = [d['text'] for k, d in self.events if k == 'notice' and '找不到' in d['text']]
        self.assertTrue(told and '画廊999' in told[-1] and '第一张' in told[-1], told)
        chat.answer_skill(card['id'], True)
        self.assertFalse(codex.images)  # nothing else was taken in its place

        claude.replies = ['照之前那个改。<用技能>{"技能":"画图","请求":"把 logo 改成绿色","参考":"画廊%d"}</用技能>' % item['id']]
        chat.send('Claude 那还是改成绿色')
        card = [d for k, d in self.events if k == 'skill_request'][-1]
        self.assertEqual(card['references'], [f'画廊{item["id"]}'])  # the card shows what goes along
        chat.answer_skill(card['id'], True)
        self.assertEqual([(n, raw) for n, raw, _k in codex.images], [('logo.png', png)])
        self.assertTrue(any(k == 'notice' and f'申请里写的参考图：画廊{item["id"]}' in d['text'] for k, d in self.events))

    def test_a_member_reads_a_skills_full_text_when_she_needs_it(self):
        claude = Member('claude', ['<取记忆>{"技能":["Codex 画图的写法"]}</取记忆>', '知道怎么写请求了。'])
        chat = self.make({'claude': claude})
        chat.send('Claude 看看画图技能')
        self.assertIn('比例写在请求里', claude.prompts[-1])

    def test_skill_search_uses_description_and_respects_enablement_and_space(self):
        from memorynet.memory_tools import MemoryTools

        claude = Member('claude', ['<取记忆>{"技能搜索":["字幕对齐"]}</取记忆>',
                                   '<取记忆>{"技能":["银杏"]}</取记忆>', '已核对。'])
        chat = self.make({'claude': claude})
        book = chat.skills
        skill = book.add_from_member('claude', '银杏', '把视频字幕对齐到音轨', '逐帧校对段落')
        hidden = book.add_from_member('claude', '松针', '也是给视频字幕对齐', '另一份做法')
        book.add_from_member('claude', '待批准', '还可以给字幕对齐', '未批准正文')
        book.set_state(skill, True)
        book.set_state(hidden, True)
        book.set_spaces(hidden, ['another-space'])
        self.assertNotIn('松针', book.seen_from('here').search('字幕对齐'))
        book.set_state(hidden, False)
        chat.send('@Claude 核对一下字幕怎么同步')
        self.assertIn(f'银杏（{skill}）', claude.prompts[1])
        self.assertNotIn('逐帧校对段落', claude.prompts[1])
        self.assertNotIn('待批准', claude.prompts[1])
        self.assertIn('逐帧校对段落', claude.prompts[2])
        native = MemoryTools(chat, 'claude', {})
        self.assertIn(f'银杏（{skill}）', native.run('skill_read', {'query': '字幕对齐'}))

    def test_a_member_writes_a_new_skill_and_it_waits_for_the_user(self):
        claude = Member('claude', ['记下了。<新技能>{"名称":"存档检查","说明":"发版前查存档","内容":"1. 备份 2. 读回来"}</新技能>'])
        chat = self.make({'claude': claude})
        chat.send('Claude 把存档检查的做法存成技能')
        made = next(s for s in chat.skills.all() if s['name'] == '存档检查')
        self.assertEqual((made['state'], made['author']), ('pending', 'claude'))
        self.assertTrue(any(k == 'notice' and '存档检查' in d['text'] for k, d in self.events))


class Talker:
    def __init__(self, name, reply='好'):
        self.label, self.reply, self.model, self.prompts = name, reply, None, []

    def send(self, prompt, cancelled=None, **o):
        self.prompts.append(str(prompt))
        return self.reply

    def status(self):
        return True, ''


class TwoLibraryTests(unittest.TestCase):
    """Roadmap 29 (user decision 2026-11-02, for privacy): the life area has its own skill library."""
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = pathlib.Path(t.name) / 'data'

    def old_skill(self, name='旧做法', approve=True):
        book = skills.Skills(self.root / 'skills')
        sid = book.add_from_member('claude', name, '以前加的', '1. 先看 2. 再改')
        if approve:
            book.set_state(sid, True)
        return sid

    def test_first_opening_copies_the_users_skills_once_with_their_approval(self):
        sid = self.old_skill()
        folder = groupchat_module.life_library(self.root)
        self.assertEqual(folder, self.root / 'skills-life')
        life = skills.Skills(folder)
        self.assertEqual(next(s for s in life.all() if s['id'] == sid)['state'], 'on')  # still usable there
        self.assertTrue(life.find('画图'))  # built-in skills are in both
        self.assertFalse((self.root / 'skills-life.tmp').exists())
        # From then on each keeps its own: a later work skill is not copied again, a deleted life one does not come back.
        self.old_skill('后来的工作做法')
        life.delete(sid)
        groupchat_module.life_library(self.root)
        names = {s['name'] for s in skills.Skills(folder).all()}
        self.assertNotIn('后来的工作做法', names)
        self.assertNotIn('旧做法', names)
        self.assertIn('旧做法', {s['name'] for s in skills.Skills(self.root / 'skills').all()})

    def test_overlapping_first_openings_keep_the_complete_copy(self):
        sid = self.old_skill()
        copytree = groupchat_module.shutil.copytree
        nested = False

        def copying(source, target, *args, **kwargs):
            nonlocal nested
            if not nested:
                nested = True
                groupchat_module.life_library(self.root)
            return copytree(source, target, *args, **kwargs)

        with mock.patch.object(groupchat_module.shutil, 'copytree', side_effect=copying):
            folder = groupchat_module.life_library(self.root)
        self.assertEqual(next(s for s in skills.Skills(folder).all() if s['id'] == sid)['state'], 'on')
        self.assertEqual(list(self.root.glob('skills-life.*')), [])

    def test_failed_copy_leaves_no_partial_library_and_can_retry(self):
        sid = self.old_skill()
        with mock.patch.object(groupchat_module.shutil, 'copytree', side_effect=OSError('copy interrupted')):
            with self.assertRaises(OSError):
                groupchat_module.life_library(self.root)
        self.assertFalse((self.root / 'skills-life').exists())
        self.assertEqual(list(self.root.glob('skills-life.*')), [])
        folder = groupchat_module.life_library(self.root)
        self.assertEqual(next(s for s in skills.Skills(folder).all() if s['id'] == sid)['state'], 'on')

    def test_without_an_old_library_the_life_library_starts_empty(self):
        folder = groupchat_module.life_library(self.root)
        self.assertTrue(folder.is_dir())
        self.assertEqual([s for s in skills.Skills(folder).all() if not s['builtin']], [])

    def make(self):
        persona = self.root / 'plugins' / 'dafeiyu'
        persona.mkdir(parents=True)
        (persona / 'plugin.json').write_text(json.dumps({'id': 'dafeiyu', 'name': '大肥鱼', 'type': 'persona', 'model': 'deepseek'}),
                                             encoding='utf-8')
        (persona / 'persona.md').write_text('你是大肥鱼。', encoding='utf-8')
        self.claude = Talker('Claude')
        chat = GroupChat(members={'claude': self.claude, 'deepseek': Talker('DeepSeek')}, models=FakeModels(),
                         spaces=Spaces(self.root), autosave_seconds=3600).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        chat.plugins.set_state('dafeiyu', True)
        chat.refresh_companions()
        return chat

    def test_a_life_skill_never_shows_on_the_work_side_and_travels_in_the_export(self):
        self.old_skill('大家原来的')
        chat = self.make()
        work_id = chat.space_id
        chat.switch_space(chat.spaces.single_of('dafeiyu')['id'])
        self.assertIs(chat.skills, chat.life_skills)
        self.assertIn('大家原来的', {s['name'] for s in chat.skills.enabled()})  # copied on first opening
        sid = chat.skills.add_from_member('deepseek', '生活小技能', '生活区要的', '只给生活区用')
        chat.skills.set_state(sid, True)
        chat.meetings.ask('dafeiyu', {'需求': '一套拍水表情', '找谁': 'Codex', '完成标准': '能在生活区发'})

        chat.switch_space(work_id)
        self.assertIs(chat.skills.library, chat.work_skills)  # the work library, seen from this space (ticked per space)
        self.assertNotIn('生活小技能', {s['name'] for s in chat.skills.all()})  # not in the work list
        self.assertFalse(any(p.name == sid for p in (self.root / 'skills').iterdir()))  # nor in its folder
        chat.send('Claude 看看有什么技能')
        self.assertNotIn('生活小技能', self.claude.prompts[-1])  # nor in what work members are told
        self.assertIn('大家原来的', self.claude.prompts[-1])

        target = self.root.parent / 'all.mnx'
        portable.export_all(chat.spaces, chat.net, target, 'a-long-passphrase')
        _m, files = portable.read(target, 'a-long-passphrase')
        self.assertIn(f'root/skills-life/{sid}/SKILL.md', files)
        self.assertNotIn(f'root/skills/{sid}/SKILL.md', files)
        self.assertIn('一套拍水表情', files['root/meet.json'].decode('utf-8'))
        other = self.root.parent / 'computer-b'
        other.mkdir()
        portable.install_all(target, 'a-long-passphrase', other, chat.net.protector)
        self.assertIn('生活小技能', {s['name'] for s in skills.Skills(other / 'skills-life').enabled()})
        self.assertNotIn('生活小技能', {s['name'] for s in skills.Skills(other / 'skills').all()})

    def test_a_skill_is_ticked_per_work_space(self):
        """User decision 2026-11-17: ticked for A, A can use it; for B, B can; none ticked, it stays listed for none.
        One library, no copies; skills never ticked (older ones) stay in every space."""
        self.old_skill('只给A')
        self.old_skill('谁都不给')
        self.old_skill('原来的')
        chat = self.make()
        a = chat.space_id
        b = chat.spaces.create('B')['id']
        chat.skills.set_spaces('只给A', [a])
        chat.skills.set_spaces('谁都不给', [])

        chat.send('Claude 看看有什么技能')
        self.assertIn('只给A', self.claude.prompts[-1])
        self.assertNotIn('谁都不给', self.claude.prompts[-1])
        self.assertIn('原来的', self.claude.prompts[-1])
        self.assertIn('[技能：只给A]', chat.skills.read('只给A'))
        self.assertIn('没有启用的技能', chat.skills.read('谁都不给'))

        chat.switch_space(b)
        self.assertEqual({s['name'] for s in chat.skills.enabled()} & {'只给A', '谁都不给', '原来的'}, {'原来的'})
        self.assertIsNone(chat.skills.find('只给A'))
        self.assertIn('没有启用的技能', chat.skills.read('只给A'))
        listed = {s['name']: s['spaces'] for s in chat.skills.all()}  # the settings list still shows all three
        self.assertEqual((listed['只给A'], listed['谁都不给'], listed['原来的']), ([a], [], None))
        self.assertEqual(sorted(p.name for p in (self.root / 'skills').iterdir() if p.is_dir()), ['原来的', '只给A', '谁都不给'])
        with self.assertRaises(KeyError):
            chat.skills.set_spaces('没有这个', [a])

        chat.skills.set_spaces('只给A', [a, b])  # ticked for B too
        self.assertIn('只给A', {s['name'] for s in chat.skills.enabled()})


if __name__ == '__main__':
    unittest.main()
