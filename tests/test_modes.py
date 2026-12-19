import json
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from memorynet import modes
from memorynet.groupchat import GroupChat
from test_caretaker import FakeModels

ALL = ['codex', 'claude', 'gpt']
# Found 2026-11-03: sent in a 合作 window, this message was split to each member because it quotes "各自 / 每个人"
class PlanTests(unittest.TestCase):
    def plan(self, text, mode='free', named=(), mentioned=(), last=False, model=None):
        return modes.plan(text, mode, ALL, list(named), list(mentioned), last, model)

    def test_explicit_windows_ignore_answer_mode_keywords(self):
        for words in ('各自说说', '每个人看看', '商量一下', '一起研究', '你们各自商量一下'):
            for mode, expected in (('free', ('separate', ALL)), ('joint', ('discuss', ALL)),
                                   ('discuss', ('discuss', ALL))):
                with self.subTest(words=words, mode=mode):
                    self.assertEqual(self.plan(words, mode=mode), expected)
        for words in ('商量一下', '各自说说'):
            self.assertEqual(modes.plan('@Codex ' + words, 'joint', ALL, ['codex'], [], at=['codex']),
                             ('single', ['codex']))

    def test_rules(self):
        self.assertEqual(self.plan('都有谁在？'), ('rollcall', ALL))
        self.assertEqual(self.plan('你们分别说说怎么看'), ('separate', ALL))
        self.assertEqual(self.plan('Claude 你怎么看', named=['claude']), ('single', ['claude']))
        self.assertEqual(self.plan('Codex 和 GPT 看看', named=['codex', 'gpt']), ('separate', ['codex', 'gpt']))

    def test_everyone_wins_over_a_name_that_is_only_the_topic(self):
        # found in real use: "claude" in the middle sent "大家…" to Claude alone
        self.assertEqual(self.plan('然后大家都去看看我跟claude做的事情', mentioned=['claude']), ('separate', ALL))
        self.assertEqual(self.plan('大家觉得 GPT 刚才说得对吗', mentioned=['gpt']), ('separate', ALL))
        self.assertEqual(self.plan('你们看看 Codex 改的这一版', mentioned=['codex']), ('separate', ALL))
        self.assertEqual(self.plan('我想听听大家对 Claude 方案的看法', mentioned=['claude']), ('separate', ALL))
        self.assertEqual(self.plan('大家看看 GPT 的方案', mode='discuss', mentioned=['gpt']), ('discuss', ALL))
        # addressed at the start: the name still wins
        self.assertEqual(self.plan('Claude，你看看大家的意见', named=['claude'], mentioned=['claude']), ('single', ['claude']))
        self.assertEqual(self.plan('GPT 说大家都同意了', named=['gpt'], mentioned=['gpt']), ('single', ['gpt']))
        # reporting what someone said, not calling everyone
        self.assertEqual(self.plan('我觉得 GPT 说大家都同意了不太对', mentioned=['gpt']), ('single', ['gpt']))
        self.assertEqual(self.plan('Claude 跟你们俩说过了', mentioned=['claude']), ('single', ['claude']))
        self.assertEqual(self.plan('大家好'), ('rollcall', ALL))  # still a greeting

    def test_summary_only_when_there_was_a_round_to_sum_up(self):
        self.assertEqual(self.plan('总结一下', last=True), ('summary', []))
        self.assertEqual(self.plan('Claude 总结一下吧', named=['claude'], last=True), ('summary', ['claude']))
        self.assertEqual(self.plan('总结一下', last=False), ('separate', ALL))
        self.assertEqual(self.plan('帮我总结一下这个文档的第三章讲了什么内容呢', last=True)[0], 'separate')  # a real request, not "sum up"

    def test_the_same_request_in_english_or_mixed_goes_the_same_way(self):
        # User 2026-12-06: 双语优化, the same intent in Chinese, English or both takes the same route.
        for zh, other in (('都有谁在？', "Who's here?"), ('都有谁在？', 'hi everyone'),
                          ('你们商量好再告诉我存档用什么', 'Discuss it together and give me one answer on the save format'),
                          ('各自说说', 'each of you, what do you think')):
            with self.subTest(text=other):
                self.assertEqual(self.plan(other), self.plan(zh))
        for text in ('summarize', 'Claude, summarize what you all said', 'can you sum it up', 'recap 一下'):
            with self.subTest(text=text):
                self.assertEqual(self.plan(text, last=True)[0], 'summary')
        self.assertEqual(self.plan('summarize chapter three of this document and list the key points', last=True)[0], 'separate')
        mentions = {m: modes.re.compile(m, modes.re.I) for m in ALL}
        self.assertEqual(modes.called('ask Codex and GPT to look at it', mentions), ['codex', 'gpt'])
        self.assertEqual(modes.called('让 Codex 和 GPT 看看', mentions), ['codex', 'gpt'])
        self.assertEqual(modes.called('let Claude review 一下', mentions), ['claude'])
        self.assertEqual(modes.called('I think GPT was right', mentions), [])
        # Codex review 2026-12-06: a call said not to happen is no call, in either language.
        for text in ("Don't ask Claude yet", '别让 Codex 改', '先不要问问 GPT'):
            self.assertEqual(modes.called(text, mentions), [], text)
        self.assertEqual(modes.called('要不让 Codex 看看', mentions), ['codex'])

    def test_auto_uses_the_model_for_the_answer_mode_in_each_language(self):
        cases = (
            ('各自', 'separate', ('你们各自说说', 'Each of you, give your own take', '大家，give me your own takes'), ALL),
            ('合作', 'discuss', ('商量好给我一个答案', 'Talk it over and agree on an answer', '先 talk it over，再给我一个结论'), ALL),
            ('团队任务', 'team', ('出一张分工卡', 'Draft a new relay card for me to confirm', 'Please 出一张只读分工卡'), ['claude']),
            ('总结', 'summary', ('总结一下', 'Recap the last round', 'recap 一下刚才的回答'), ['claude']),
            ('报到', 'rollcall', ('都有谁在？', "Who's around?", "群里 who's online?"), ALL),
            ('单人', 'single', ('我先跟 Claude 商量一下，刚才你说的文件在哪？',
                               'Where do I find the existing relay card?', 'Can you recap 这份文档第三章？'), ['claude']),
        )
        model = FakeModels()
        for verdict, way, phrases, wanted in cases:
            for line in phrases:
                with self.subTest(line=line), patch.object(
                    model, 'chat_json', return_value={'方式': verdict, '成员': wanted, '明确要求派工': True}
                ) as classify:
                    self.assertEqual(modes.plan(line, 'auto', ALL, [], [], True, model, allow_team=True), (way, wanted))
                    classify.assert_called_once()
                    self.assertTrue(classify.call_args.args[0].endswith(line))

    def test_english_client_uses_english_dispatch_and_the_same_result_format(self):
        model = FakeModels()
        text = 'Can you summarize 这份报告？'
        with patch.object(model, 'chat_json', return_value={'方式': '单人', '成员': ['claude']}) as classify:
            self.assertEqual(modes.plan(text, 'auto', ALL, [], [], model=model, english=True), ('single', ['claude']))
        sent = classify.call_args.args[0]
        self.assertTrue(sent.startswith('Classify the current request'))
        self.assertTrue(sent.endswith(text))
        self.assertIn('"方式":"单人|各自|合作|团队任务|总结|报到"', sent)

    def test_auto_asks_the_model_when_a_follow_up_addresses_everyone(self):
        model = FakeModels()
        for line in ('你们各自说说', 'Each of you, what do you think?', 'Each of you, give your own take',
                     'Each of you，说说自己的看法'):
            with self.subTest(line=line), patch.object(
                model, 'chat_json', return_value={'方式': '各自', '成员': ALL}
            ) as classify:
                self.assertEqual(modes.plan(line, 'auto', ALL, [], [], model=model, talking_to='claude'),
                                 ('separate', ALL))
                classify.assert_called_once()

    def test_auto_preserves_named_discussion_participants_and_summary_needs_a_prior_round(self):
        model = FakeModels()
        with patch.object(model, 'chat_json', return_value={'方式': '合作', '成员': ALL}):
            self.assertEqual(self.plan('Claude 和 GPT 商量一下存档格式', mode='auto', named=['claude', 'gpt'], model=model),
                             ('discuss', ['claude', 'gpt']))
            self.assertEqual(self.plan('GPT，和大家统一一下意见', mode='auto', named=['gpt'], model=model),
                             ('discuss', ['gpt', 'codex', 'claude']))
        with patch.object(model, 'chat_json', return_value={'方式': '总结', '成员': ['claude']}):
            self.assertEqual(self.plan('总结一下', mode='auto', model=model), ('separate', ALL))

    def test_talking_to_one_member_goes_on_until_the_user_speaks_to_more(self):
        go = lambda text, mode='free', mentioned=(): modes.plan(text, mode, ALL, [], list(mentioned), talking_to='codex', why=(why := []))[1:] + (why,)
        self.assertEqual(go('那存档呢'), (['codex'], ['continue']))
        # found 2026-10-28: "你们俩" went on to Codex alone, so "Claude 不对" next could not be put on Claude
        self.assertEqual(go('你们俩说说存档怎么做'), (ALL, ['plural']))
        self.assertEqual(go('大家看看'), (ALL, ['everyone']))
        # User decision 2026-11-19: the same in 合作 and 讨论 windows; "你们俩" and "大家" go back to the window's way
        for mode in ('joint', 'discuss', 'auto'):
            with self.subTest(mode=mode):
                self.assertEqual(go('那存档呢', mode=mode), (['codex'], ['continue']))
                self.assertEqual(go('你们两个看看', mode=mode)[1], ['clarify' if mode == 'auto' else 'discuss'])
                self.assertEqual(go('大家看看', mode=mode)[1], ['everyone'])
        # in 合作 / 讨论 a bare name is not a new @: the talk goes on with Codex, and the line says why
        self.assertEqual(go('交给 GPT 改一下', mode='joint', mentioned=['gpt']), (['codex'], ['continue_lead']))
        self.assertEqual(go('GPT 你先说', mode='discuss', mentioned=['gpt']), (['codex'], ['continue_lead']))
        self.assertEqual(go('交给 GPT 改一下', mentioned=['gpt']), (['gpt'], ['called']))  # 自由: a call still switches
        self.assertEqual(modes.plan('@GPT 你看看', 'joint', ALL, ['gpt'], [], talking_to='codex', at=['gpt']),
                         ('single', ['gpt']))  # a new @ does
        # User decision 2026-11-19: "商量一下" in 合作 / 讨论 brings the others in; in 自由 the window still wins
        self.assertEqual(go('商量一下存档格式', mode='joint'), (ALL, ['discuss']))
        self.assertEqual(go('商量一下存档格式', mode='discuss'), (ALL, ['discuss']))
        self.assertEqual(go('和 GPT 商量一下', mode='discuss', mentioned=['gpt']), (['gpt'], ['called']))
        self.assertEqual(go('商量一下存档格式'), (['codex'], ['continue']))

    def test_the_windows_mode_is_only_the_default(self):
        self.assertEqual(self.plan('存档怎么做', mode='free'), ('separate', ALL))
        self.assertEqual(self.plan('GPT 你说', mode='free', named=['gpt']), ('single', ['gpt']))  # the message wins
        self.assertEqual(set(modes.MODES), set(modes.MODE_HINTS))  # each mode has its line beside the box

    def test_auto_keeps_the_named_recipient_and_falls_back_when_the_local_model_fails(self):
        model = FakeModels()
        model.answers = [('群聊调度员', {'方式': '单人', '成员': ['gpt']})]
        self.assertEqual(self.plan('今天天气怎么样', mode='auto', model=model), ('single', ['gpt']))
        self.assertEqual(model.calls, 1)
        self.assertEqual(self.plan('Claude 你说', mode='auto', named=['claude'], model=model), ('single', ['claude']))
        model.answers = [('群聊调度员', {'方式': '单人', '成员': ['某个不存在的']})]
        self.assertEqual(self.plan('随便聊聊', mode='auto', model=model), ('separate', ALL))  # invalid: fall back
        model.down = True
        self.assertEqual(self.plan('随便聊聊', mode='auto', model=model), ('separate', ALL))

    def test_auto_can_plan_an_explicit_team_assignment_addressed_to_the_group(self):
        model = FakeModels()
        model.answers = [('群聊调度员', {'方式': '团队任务', '成员': ['claude'], '明确要求派工': True})]
        self.assertEqual(modes.plan('各位，请把工作拆成两项，分派给两人执行并分别验收。', 'auto', ALL, [], [],
                                    model=model, allow_team=True), ('team', ['claude']))

    def test_one_at_or_continued_chat_does_not_ask_for_a_team_verdict(self):
        with patch.object(FakeModels, 'chat_json',
                          return_value={'方式': '团队任务', '成员': ['claude'], '明确要求派工': True}) as classify:
            for text, named, at in (
                ('@Codex 只回复「收到」，不要用工具。', ['codex'], ['codex']),
                ('@Codex 查一下当前实现', ['codex'], ['codex']),
                ('@Codex 请只读查看 `memorynet/routing.py`，告诉我 `_send` 的行号，并用三句话说明它怎么分派消息。不改文件，不跑测试。',
                 ['codex'], ['codex']),
                ('@Codex 请解释这段代码怎么分配内存。', ['codex'], ['codex']),
                ('那上一条呢', [], []),
                ('能 recap 一下刚才的结论吗？', [], []),
                ('Then draft a relay card for me to confirm', [], []),
                ('我先跟 Claude 商量一下东西，上一条接着说', [], []),
                ('只回复「通知 大家」，不要用工具。', [], []),
            ):
                with self.subTest(text=text):
                    why = []
                    self.assertEqual(modes.plan(text, 'auto', ALL, named, [], model=FakeModels(), at=at,
                                                talking_to='codex', allow_team=True, why=why), ('single', ['codex']))
                    self.assertEqual(why, ['named' if at else 'continue'])
            classify.assert_not_called()

    def test_explicit_recipient_bypasses_automatic_team_routing(self):
        with patch.object(FakeModels, 'chat_json',
                          return_value={'方式': '团队任务', '成员': ['codex'], '明确要求派工': True}) as classify:
            for text in ('@Claude 请分配工作，等我确认后再执行。', '@Claude 帮我分派一下。',
                         '@Claude 请分派两项任务给其他成员。', '@Claude 请把这项工作分派。',
                         '@Claude 请安排两个人分别整理材料，最后把结果分别附上。'):
                with self.subTest(text=text):
                    self.assertEqual(modes.plan(text, 'auto', ALL, ['claude'], [], model=FakeModels(),
                                                at=['claude'], allow_team=True), ('single', ['claude']))
                    self.assertEqual(modes.plan(text, 'team', ALL, ['claude'], [], model=FakeModels(),
                                                at=['claude'], allow_team=True), ('team', ['claude']))
            classify.assert_not_called()

    def test_separate_attachments_do_not_send_an_explicit_recipient_to_the_team_router(self):
        model = FakeModels()
        with patch.object(model, 'chat_json', return_value={'方式': '单人', '成员': ['gpt']}) as classify:
            for member, text in (
                ('codex', '@Codex 请给我做 4 份预览测试样本。请用文件交付功能把 4 个原件分别附在这条回复下。'),
                ('claude', '@Claude 请给我做 5 份预览测试样本。请用文件交付功能把 5 个原件分别附在这条回复下。'),
            ):
                with self.subTest(member=member):
                    self.assertEqual(modes.plan(text, 'auto', ALL, [member], [], model=model,
                                                at=[member], allow_team=True), ('single', [member]))
            classify.assert_not_called()

    def test_named_planner_can_still_receive_work_addressed_to_other_members(self):
        model = FakeModels()
        model.answers = [('群聊调度员', {'方式': '团队任务', '成员': ['codex'], '明确要求派工': True})]
        text = '@Claude 把材料交给 Codex 整理，再交给 GPT 验收。'
        self.assertEqual(modes.plan(text, 'auto', ALL, ['claude'], ['codex', 'gpt'], model=model,
                                    at=['claude'], allow_team=True), ('single', ['claude']))
        self.assertEqual(model.calls, 0)

    def test_a_long_message_keeps_the_question_at_its_end(self):
        # 2026-11-26: "一起做了吧" answered two choices that a 300-character head had cut off; judged unclear.
        long = '第一项是滚动测试。' + '说明' * 400 + '你想怎么处理？只修第 1 项，还是 2、3 一起查？'
        cut = modes.brief(long, 400)
        self.assertLessEqual(len(cut), 402)
        self.assertTrue(cut.startswith('第一项是滚动测试'))
        self.assertTrue(cut.endswith('还是 2、3 一起查？'))
        self.assertEqual(modes.brief('短句', 400), '短句')

    def test_auto_plural_uses_context_and_asks_when_uncertain(self):
        class Router:
            def __init__(self, answer):
                self.answer, self.prompt = answer, ''

            def chat_json(self, prompt, max_tokens=60):
                self.prompt = prompt
                return self.answer

        context = ['用户（user）：GPT 和 DeepSeek 说说', 'GPT（gpt）：我的看法', '深深（deepseek）：我的看法']
        enabled = ALL + ['deepseek']
        router = Router({'方式': '各自', '成员': ['gpt', 'deepseek']})
        def plan(text, **kw):
            return modes.plan(text, 'auto', enabled, kw.get('named', []), [], model=router,
                              context=context, labels={'deepseek': '深深'}, talking_to='codex')
        self.assertEqual(plan('等 Claude 忙完以后，你俩看看'), ('separate', ['gpt', 'deepseek']))
        self.assertIn('深深（deepseek）：我的看法', router.prompt)
        self.assertIn('"deepseek": "深深"', router.prompt)
        router.answer = {'方式': '合作', '成员': ['gpt', 'deepseek']}
        self.assertEqual(plan('你俩商量一下'), ('discuss', ['gpt', 'deepseek']))
        self.assertEqual(plan('Codex 你看看', named=['codex']), ('single', ['codex']))
        router.answer = {'方式': '各自', '成员': []}
        self.assertEqual(plan('你俩看看'), ('clarify', []))
        router.answer = {'方式': '各自', '成员': ['gpt', 'unknown']}
        self.assertEqual(plan('你俩看看'), ('clarify', []))
        router.answer = {'方式': '各自', '成员': ['claude', 'codex']}
        self.assertEqual(plan('你俩看看'), ('separate', ['claude', 'codex']))

    def test_words_never_make_a_drawing(self):
        # User decision 2026-11-10 (architecture step E): only @, names and the window decide; the one asked judges
        # herself whether a picture is wanted and asks with the 画图 skill. Found 2026-10-28, 10-29, 11-06, 11-10.
        members = ALL + ['deepseek']

        def plan(text, named=(), mentioned=(), talking_to=None, mode='free', at=()):
            return modes.plan(text, mode, members, list(named), list(mentioned), talking_to=talking_to, at=list(at))
        for text in ('画一张猫', '帮我画个开始按钮', 'draw a cat', '做一个游戏图标', '帮我生图', '生成一个头像',
                     '再画一张，背景换成夜晚', '翅膀改大一点', '我是让你画图', '做完截图，在桥上截一张'):
            self.assertEqual(plan(text, named=['codex']), ('single', ['codex']), text)
            self.assertEqual(plan('@Codex ' + text, named=['codex'], at=['codex'], mode='joint'), ('single', ['codex']), text)
            self.assertEqual(plan(text, named=['claude']), ('single', ['claude']), text)
            self.assertEqual(plan('让 Claude ' + text, mentioned=['claude']), ('single', ['claude']), text)
            self.assertEqual(plan(text, talking_to='deepseek'), ('single', ['deepseek']), text)
            self.assertEqual(plan(text, talking_to='gpt', mode='joint'), ('single', ['gpt']), text)
            self.assertEqual(plan(text), ('separate', members), text)  # said to no one: the window, not a drawer
        self.assertFalse(any(hasattr(modes, n) for n in ('DRAW', 'DRAW_PLAIN', 'DRAW_LOOSE', 'TWEAK', 'MEANT_DRAW', 'NOT_DRAW')))

    def test_the_local_router_is_not_told_about_drawing(self):
        class Router:
            prompt = ''
            answer = {'方式': '画图', '成员': ['codex']}

            def chat_json(self, prompt, max_tokens=60):
                Router.prompt = prompt
                return self.answer
        router = Router()
        self.assertEqual(modes.plan('我想要一张森林的概念图，有雾', 'auto', ALL, [], [], model=router)[0], 'separate')
        self.assertNotIn('画图', Router.prompt)

    def test_basis_is_split_off(self):
        shown, basis = modes.split_basis('用 SQLite。<依据>{"结论标题":"存档用SQLite","理由":["不怕写坏"],'
                                         '"否决":[{"方案":"JSON","原因":"写一半会坏"}],"风险":["迁移旧存档"],"分歧":[]}</依据>')
        self.assertEqual(shown, '用 SQLite。')
        self.assertEqual(basis['title'], '存档用SQLite')
        self.assertEqual(basis['rejected'], [('JSON', '写一半会坏')])
        self.assertEqual(basis['risks'], ['迁移旧存档'])


class Scripted:
    def __init__(self, name, *replies):
        self.label, self.replies, self.prompts = name, list(replies), []

    def send(self, prompt, cancelled=None):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else f'{self.label} 的回答'

    def status(self):
        return True, '可用'


class JointTests(unittest.TestCase):
    def test_one_name_resolves_once_across_routing_entry_points(self):
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.set_name('claude', 'ChatGPT助手', [])
        self.assertEqual(chat.at_members('@ChatGPT助手 看看'), ['claude'])
        self.assertEqual(chat.invited('请看看 ChatGPT助手 的方案'), ['claude'])
        self.assertEqual(list(chat.send('@ChatGPT助手 看看')), ['claude'])
        self.assertFalse(members['gpt'].prompts)

    def test_stable_member_id_works_with_a_different_display_name(self):
        chat = self.make({'helper-7': Scripted('小帮手'), 'gpt': Scripted('gpt')})
        self.assertEqual(chat.at_members('@helper-7 看看'), ['helper-7'])
        self.assertEqual(chat.addressed('GPT 和 helper-7 看看'), ['gpt', 'helper-7'])
        self.assertEqual(modes.called('请 helper-7 看看', chat.mentions), ['helper-7'])
        self.assertEqual(list(chat.send('@helper-7 看看')), ['helper-7'])

    def make(self, members):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        # Build tests must keep their checkpoints out of the user's data directory.
        appdata = patch('memorynet.paths.APP_DATA', pathlib.Path(t.name) / 'appdata')
        appdata.start()
        self.addCleanup(appdata.stop)
        self.events = []
        chat = GroupChat(pathlib.Path(t.name) / 'c', members=members, models=FakeModels(), autosave_seconds=3600,
                         on_event=lambda k, d: self.events.append((k, d))).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        return chat

    def test_english_names_at_the_start_and_a_negated_call(self):
        # Codex review 2026-12-06: "Codex and GPT, …" reached only Codex; "Don't ask Claude yet" went to Claude.
        chat = self.make({m: Scripted(m) for m in ALL})
        self.assertEqual(chat.addressed('Codex and GPT, please take a look'), ['codex', 'gpt'])
        self.assertCountEqual(chat.send('Codex and GPT, please take a look'), ['codex', 'gpt'])
        chat.stop_talking()
        self.assertCountEqual(chat.send("Don't ask Claude yet"), ALL)  # nobody called: the window's way, everyone

    def test_summary_sums_up_the_last_round_with_one_call(self):
        members = {'codex': Scripted('codex', '用 JSON'), 'claude': Scripted('claude', '用 SQLite', '总结：用 SQLite。<依据>{"结论标题":"用SQLite"}</依据>'),
                   'gpt': Scripted('gpt', '都行')}
        chat = self.make(members)
        chat.send('存档用什么格式')
        chat.send('总结一下')
        self.assertEqual(len(members['codex'].prompts), 1)
        self.assertEqual(len(members['gpt'].prompts), 1)
        self.assertEqual(len(members['claude'].prompts), 2)
        self.assertIn('[汇总上一轮]', members['claude'].prompts[1])
        self.assertIn('用 JSON', members['claude'].prompts[1])
        self.assertEqual(chat.transcript()[-1][1], '总结：用 SQLite。')

    def test_everyone_is_sent_to_everyone_even_when_a_name_is_in_the_middle(self):
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        results = chat.send('然后大家都去看看我跟claude做的事情')
        self.assertEqual(sorted(results), sorted(ALL))
        self.assertTrue(all(len(members[m].prompts) == 1 for m in ALL))

    def test_auto_group_consultation_does_not_become_a_team_assignment(self):
        members = {m: Scripted(m) for m in ALL + ['deepseek']}
        chat = self.make(members)
        chat.set_mode('auto')
        chat.talking_to = 'codex'
        chat.caretaker.models.answers = [('群聊调度员', {'方式': '团队任务', '成员': ['codex']})]
        message = '各位 我现在需要给软件做一个小白优化 假设一个新的用户接入这个软件 那么 现有的东西 哪些是会麻烦人的'
        self.assertIn('本机小模型判断', chat.preview(message)['line'])
        self.assertCountEqual(chat.send(message), members)
        sent = next(d for k, d in self.events if k == 'user')
        self.assertEqual(sent['way'], 'separate')
        self.assertCountEqual(sent['invited'], members)
        self.assertIsNone(chat.talking_to)
        self.assertFalse(chat.build_request_cards())

    def test_explicit_multiple_recipients_survive_a_wrong_automatic_team_verdict(self):
        members = {m: Scripted(m) for m in ALL + ['deepseek']}
        chat = self.make(members)
        chat.set_mode('auto')
        chat.caretaker.models.answers = [
            ('群聊调度员', {'方式': '团队任务', '成员': ['codex'], '明确要求派工': True})]
        message = ('@Codex @GPT @DeepSeek 请从 PixelLab 找到查看账户余额的工具，实际查一次。'
                   '只告诉我工具名和查没查到。不要生成图片或提交任务。')
        expected = ['codex', 'gpt', 'deepseek']
        self.assertCountEqual(chat.send(message), expected)
        sent = next(d for kind, d in self.events if kind == 'user')
        self.assertEqual(sent['way'], 'separate')
        self.assertCountEqual(sent['invited'], expected)
        self.assertFalse(members['claude'].prompts)
        chat.caretaker.models.answers = [('群聊调度员', {'方式': '合作', '成员': ALL})]
        self.assertEqual(modes.plan('@Codex @GPT 商量一下', 'auto', ALL, ['codex', 'gpt'], [],
                                    at=['codex', 'gpt'], model=chat.caretaker.models, allow_team=True),
                         ('discuss', ['codex', 'gpt']))
        self.assertEqual(modes.plan(message, 'team', list(members), expected, [], at=expected),
                         ('team', ['codex']))

    def test_dispatch_is_visible_and_keeps_calls_and_replies_in_history(self):
        class Broken(Scripted):
            def send(self, prompt, cancelled=None):
                self.prompts.append(prompt)
                raise RuntimeError('失败')
        members = {'codex': Scripted('codex'), 'claude': Broken('claude'), 'gpt': Scripted('gpt')}
        chat = self.make(members)
        chat.net.set_setting('dev_mode', 1)  # even in developer mode (user decision 2026-10-31: "完全不给")
        chat.busy['gpt'] = {'task': '忙'}
        chat.send('大家去看看我跟 Claude 做的事')
        line = next(d['route'] for k, d in self.events if k == 'user')  # the user's window shows it
        self.assertIn('规则：你说了“大家”：大家', line)
        self.assertIn('gpt', line)
        self.assertNotIn(line, members['codex'].prompts[0])  # the member does not get it
        history = next(m['route'] for m in chat.history_page() if m['member'] is None)
        self.assertIn('gpt（分派）：忙碌，未调用', history)
        self.assertIn('codex（回答）：开始调用，未确认送达', history)
        self.assertIn('codex（回答）：收到回复', history)
        self.assertIn('claude（回答）：调用失败，未确认送达', history)
        self.assertIn('计划与结果尚未对上或仍在进行', history)
        self.assertNotIn(history, '\n'.join(chat.history()[0]))  # nor in the recent chat she reads

    def test_dispatch_never_reaches_discussion_and_summary_prompts(self):
        # user decision 2026-10-31 ("完全不给"): the routing record is for the user's window, even in developer mode
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.net.set_setting('dev_mode', 1)
        chat.set_mode('discuss')
        held = threading.Event()
        events = chat.on_event
        chat.on_event = lambda k, d: (events(k, d), held.set() if k == 'call_held' else None)
        chat.select_discussion('', ALL)
        chat.send('你们一起研究一下')
        self.assertTrue(held.wait(5))
        for member in members.values():
            self.assertNotIn('分派', member.prompts[0])
        chat.resume_call(chat.held_call_cards()[0]['id'], 'end')
        chat._stop_calls()
        chat.set_mode('free')
        chat.send('大家各自说说')
        before = len(members['claude'].prompts)
        chat.send('总结一下')
        self.assertEqual(len(members['claude'].prompts), before + 1)
        summary = members['claude'].prompts[-1]
        self.assertNotIn('分派', summary)
        self.assertIn('[汇总上一轮]', summary)
        self.assertIn('codex 的回答', summary)
        self.assertIn('gpt 的回答', summary)

    def test_a_member_named_as_the_topic_after_at_does_not_get_called(self):
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        results = chat.send('@Claude GPT还在忙？')
        self.assertEqual(list(results), ['claude'])
        self.assertFalse(members['gpt'].prompts)

    def test_a_window_once_set_to_one_member_opens_as_free_still_talking_to_her(self):
        # User decision 2026-11-19: the members are gone from the mode list; an old window must not turn into everyone answering
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.net._set_meta('mode', 'claude')  # stored by an older version
        self.assertEqual(chat.mode(), 'free')
        self.assertEqual(chat.talking_to, 'claude')
        self.assertEqual(list(chat.send('嗯')), ['claude'])
        with self.assertRaises(ValueError):
            chat.set_mode('claude')
        # an old window already talking to someone else keeps her
        chat.net._set_meta('mode', 'gpt')
        self.assertEqual(chat.mode(), 'free')
        self.assertEqual(chat.talking_to, 'claude')

    def test_who_the_user_talks_to_is_kept_with_the_window(self):
        # User decision 2026-11-19: after a restart the line is still there, so the next message does not go to everyone
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.send('@Codex 看看')
        folder = chat.net.folder
        chat.caretaker.stop(save=False)
        chat.net.db.close()
        chat = GroupChat(folder, members=members, models=FakeModels(), autosave_seconds=3600,
                         on_event=lambda k, d: self.events.append((k, d))).start()
        self.addCleanup(lambda: (chat.caretaker.stop(save=False), chat.net.db.close()))
        self.assertEqual(chat.talking_to, 'codex')
        self.assertEqual(list(chat.send('嗯')), ['codex'])
        chat.set_mode('joint')  # choosing a mode goes back to the window's way
        self.assertIsNone(chat.talking_to)
        self.assertEqual(chat.net._meta('talking_to'), '')
        chat.send('@GPT 看看')
        self.assertEqual(chat.talking_to, 'gpt')
        chat.stop_talking()
        self.assertIsNone(chat.talking_to)

    def test_preview_says_who_a_message_would_go_to_without_asking_anyone(self):
        # User decision 2026-11-19: "将发给…" above the box before Enter; 自动 says it will ask, and asks no one
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        self.assertEqual(chat.preview('')['line'], '将发给：codex、claude、gpt，各答一遍（按窗口的回答方式）')
        chat.send('@Codex 看看')
        sent = {m: len(p.prompts) for m, p in members.items()}
        self.assertIn('将发给：codex（接着刚才的对话）', chat.preview('那存档呢')['line'])
        self.assertIn('将发给：gpt（你点了名）', chat.preview('@GPT 看看')['line'])
        chat.set_mode('joint')
        self.assertTrue(chat.preview('存档呢')['pick_discussion'])
        chat.select_discussion('', ['claude', 'codex'])
        self.assertIn('claude、codex，轮流说', chat.preview('存档呢')['line'])
        chat.set_mode('auto')
        chat.stop_talking()
        self.assertEqual(chat.preview('今天天气怎么样')['line'], '发出后由本机小模型判断怎么回答（自动）')
        self.assertEqual({m: len(p.prompts) for m, p in members.items()}, sent)  # nothing was sent to anyone
        self.assertEqual(chat.preview('@GPT 看看', talking_to=None)['line'], '将发给：gpt（你点了名）')
        # every reason a message can have reads as words, never as a bare key or empty brackets
        self.assertTrue(modes.REASONS['clarify'])
        chat.set_mode('free')
        chat.send('@Codex 看看')
        line = chat.preview('你们俩看看')['line']
        self.assertNotIn('（）', line)

    def test_a_pair_left_unclear_says_why_in_words(self):
        # Found by review 2026-11-19: the line under the message showed the key "clarify"
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.set_mode('auto')
        chat.send('你们俩看看')
        route = [d['route'] for k, d in self.events if k == 'user'][-1]
        self.assertIn(modes.REASONS['clarify'], route)
        self.assertNotIn('clarify', route)

    def test_each_message_goes_by_who_was_being_talked_to_when_it_was_sent(self):
        # Found 2026-11-11, decided by the user: two messages sent almost together, and the second followed whoever
        # the first had just named (nobody answered when she was busy). Each one decides for itself now.
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.send('@Codex 看看')  # the first one, worked on before the second
        self.assertEqual(chat.talking_to, 'codex')
        self.assertEqual(sorted(chat.send('嗯', talking_to=None)), sorted(ALL))  # sent while no one was named
        self.assertEqual(chat.talking_to, 'codex')  # and it does not take the first one's line down
        chat.busy['codex'] = {'task': '忙'}
        self.assertEqual(sorted(chat.send('还有呢', talking_to=None)), sorted(m for m in ALL if m != 'codex'))
        chat.busy.clear()
        self.assertEqual(list(chat.send('再说说', talking_to='gpt')), ['gpt'])  # sent while talking to GPT
        self.assertEqual(list(chat.send('嗯')), ['codex'])  # not given: the room's line as it is now

    def test_each_side_thread_keeps_who_the_user_is_talking_to_there(self):
        # Found by the user 2026-11-19: talking to Codex in a side tab, then to Claude in the main one; back in the
        # side tab an unnamed message went to Claude.
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.send('@Codex 看看', lane='测试')
        chat.send('@Claude 看看')
        self.assertEqual((chat.talking_to, chat.talking_in('测试')), ('claude', 'codex'))
        self.assertEqual(list(chat.send('嗯', lane='测试')), ['codex'])
        self.assertEqual(list(chat.send('嗯')), ['claude'])
        self.assertIn('将发给：codex（接着刚才的对话）', chat.preview('那存档呢', lane='测试')['line'])
        self.assertEqual([d['lane'] for k, d in self.events if k == 'talking_to'], ['测试', ''])
        chat.stop_talking('测试')  # its ✕ takes only that tab's line down
        self.assertEqual((chat.talking_to, chat.talking_in('测试')), ('claude', None))
        chat.send('@GPT 看看', lane='测试')
        chat.stop_talking(member='gpt')  # GPT unticked: gone where she was, the main tab still talks to Claude
        self.assertEqual((chat.talking_to, chat.talking_in('测试')), ('claude', None))
        chat.send('@GPT 看看', lane='测试')
        chat.set_mode('joint')  # a mode chosen: back to the window's way in every tab
        self.assertEqual((chat.talking_to, chat.lane_talking()), (None, {}))

    def test_dispatch_explains_named_and_continuation_rules(self):
        members = {m: Scripted(m) for m in ALL + ['deepseek']}
        chat = self.make(members)
        chat.send('@claude 看看')
        chat.send('再看看')
        routes = [d['route'] for k, d in self.events if k == 'user']
        self.assertIn('规则：你点了名：claude', routes[0].lower())
        self.assertIn('规则：接着刚才的对话', routes[1])
        self.assertIn('claude', routes[1])

    def test_testing_pages_one_by_one_keeps_the_current_recipient(self):
        chat = self.make({m: Scripted(m) for m in ALL})
        chat.set_mode('auto')
        chat.send('@Claude 现在能改吗')
        followup = '改  然后我挨个界面测试 直到一切都简单通畅'
        chat.caretaker.models.answers = [('群聊调度员', {'方式': '单人', '成员': ['gpt']})]
        before = chat.caretaker.models.calls
        for text in (followup, '@Claude ' + followup, '改吧，我分别测试两个界面',
                     'Could you recap the last round?', 'Please 出一张分工卡'):
            with self.subTest(text=text), patch.object(chat, 'transcript') as transcript:
                self.assertEqual(chat.preview(text)['parts']['names'], ['claude'])
                self.assertEqual(list(chat.send(text)), ['claude'])
                self.assertEqual(chat.talking_to, 'claude')
                transcript.assert_not_called()
        self.assertFalse([d for k, d in self.events if k == 'send_routing'])
        self.assertEqual(chat.caretaker.models.calls, before)

        group_text = '大家挨个说说你们怎么看'
        self.assertCountEqual(chat.send(group_text), ALL)
        dispatched = [d['invited'] for k, d in self.events if k == 'user' and d['text'] == group_text]
        self.assertEqual(dispatched, [ALL])
        chat.caretaker.models.answers = [('群聊调度员', {'方式': '单人', '成员': ['gpt']})]
        self.events.clear()
        self.assertEqual(list(chat.send('这两种排版该选哪种？')), ['gpt'])
        events = [k for k, _ in self.events]
        self.assertLess(events.index('send_routing'), events.index('user'))

    def test_routing_records_stay_out_of_her_prompt(self):
        # version 0.2 (user 2026-10-31: "完全不给"): the routing record is for the user's window
        members = {m: Scripted(m) for m in ALL}
        chat = self.make(members)
        chat.send('大家看看')
        chat.send('大家再看看')
        for member in members.values():
            self.assertNotIn('分派', member.prompts[-1])

    def test_confirmed_build_keeps_original_dispatch_and_records_new_call(self):
        class Builder(Scripted):
            can_change_files = True

            def send(self, prompt, cancelled=None, **options):
                return super().send(prompt, cancelled)

        member = Builder('codex')
        chat = self.make({'codex': member})
        project = chat.net.folder.parent / 'project'
        project.mkdir()
        chat.set_project(project)
        chat.net.set_setting('dev_mode', 1)  # even in developer mode (user decision 2026-10-31: "完全不给")
        chat.send('@codex 看看')
        user_id = next(m['id'] for m in chat.history_page() if m['member'] is None)
        chat.continue_build('codex', '@codex 看看', '修改', user_id)
        self.assertNotIn('[本条分派，软件提供]', member.prompts[-1])  # the record is kept for the window, below
        history = chat.dispatch_history(user_id)
        self.assertIn('codex（动手）：安排再次调用', history)
        self.assertIn('codex（动手）：开始调用，未确认送达', history)
        self.assertIn('codex（动手）：收到回复', history)
        chat.net.save()
        from memorynet.net import MemoryNet
        reopened = MemoryNet(chat.net.folder)
        try:
            self.assertGreater(reopened.db.execute('SELECT count(*) FROM dispatch_events WHERE original=?', (user_id,)).fetchone()[0], 0)
        finally:
            reopened.db.close()

    def test_an_earlier_round_winding_down_does_not_free_a_change_round(self):
        # Found 2026-10-29: the read-only round's late _free cleared the change round that had just started; the window
        # lost its progress and a second change round on the same project could start.
        import threading
        import time
        entered, gate = threading.Event(), threading.Event()

        class Builder(Scripted):
            can_change_files = True

            def send(self, prompt, cancelled=None, **options):
                if self.prompts:  # the change round: hold it while the earlier round winds down
                    entered.set()
                    gate.wait(10)
                return super().send(prompt, cancelled)

        member = Builder('codex')
        chat = self.make({'codex': member})
        project = chat.net.folder.parent / 'project'
        project.mkdir()
        chat.set_project(project)
        chat.send('@codex 看看')
        user_id = next(m['id'] for m in chat.history_page() if m['member'] is None)
        stale = {'since': user_id}  # the read-only round's own registration, gone by now
        # This tests registration ownership, not Git subprocess startup under parallel test load.
        shadow = patch('memorynet.changes.Shadow')
        checkpoint = shadow.start().return_value
        checkpoint.available = False
        self.addCleanup(shadow.stop)
        build = threading.Thread(target=chat.continue_build, args=('codex', '@codex 看看', '修改', user_id))
        build.start()
        try:
            self.assertTrue(entered.wait(10))
            chat._free('codex', stale)
            self.assertIn('codex', chat.busy)
            busy = chat.send('@codex 还在吗')
            self.assertEqual(busy, {})  # told she is busy, not started a second time
            self.assertEqual(len(chat.lane_waiting('codex')), 1)  # it waits for her (2026-11-22: no look back after work)
        finally:
            gate.set()
            build.join(10)
        self.assertFalse(build.is_alive())
        checkpoint.snapshot.assert_not_called()
        deadline = time.time() + 10
        while ('codex' in chat.busy or chat.lane_waiting('codex')) and time.time() < deadline:
            time.sleep(0.05)
        self.assertNotIn('codex', chat.busy)
        self.assertIn('还在吗', member.prompts[-1])

    def test_the_window_hears_a_member_is_busy_before_she_answers(self):
        # Found 2026-11-01: the chat said "Claude 正在忙" while she waited for claimed files, but the member list only
        # turned busy on 'thinking' and still showed "已登录"; Codex, marked busy by 'thinking', showed "忙：" with no task.
        member = Scripted('codex')
        chat = self.make({'codex': member})
        preparing_and_calling = []
        original_event = chat.on_event

        def observe(kind, data):
            if kind in ('working', 'member_call_started'):
                card = chat.progress_state()['members'][0]['execution']
                preparing_and_calling.append((kind, card['activity'], (card['pulse'] or {}).get('kind')))
            original_event(kind, data)

        with patch.object(chat, 'on_event', side_effect=observe):
            chat.send('@codex 看看')
        self.assertEqual(preparing_and_calling, [
            ('working', '正在准备', None), ('member_call_started', '等待实际活动', 'model')])
        kinds = [(k, d.get('task')) for k, d in self.events if d.get('member') == 'codex' and k in ('working', 'thinking', 'free')]
        self.assertEqual(kinds[0], ('working', '@codex 看看'))
        self.assertLess(kinds.index(('working', '@codex 看看')), [k for k, _ in kinds].index('thinking'))
        self.assertEqual(kinds[-1][0], 'free')
        user_id = next(m['id'] for m in chat.history_page() if m['member'] is None)
        self.events.clear()
        with patch('memorynet.groupchat.GroupChat._round', return_value={}):  # registration only, not the change round
            chat.continue_build('codex', '@codex 看看', '修改', user_id)
        self.assertEqual([(k, d.get('task')) for k, d in self.events if k in ('working', 'free')], [('working', '修改'), ('free', None)])

    def test_a_picture_another_member_drew_goes_with_the_next_question(self):
        # User request 2026-10-29: Codex drew a logo, the user asked Claude "是长这样的嘛", Claude had only the words
        import struct
        import zlib

        def chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
        png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
               + chunk(b'IDAT', zlib.compress(b'\x00\x10\x20\x30')) + chunk(b'IEND', b''))

        class Seeing(Scripted):
            def __init__(self, name):
                super().__init__(name)
                self.images = []

            def send(self, prompt, cancelled=None, images=(), **options):
                self.images.append(list(images))
                return super().send(prompt, cancelled)

        members = {'codex': Seeing('codex'), 'claude': Seeing('claude')}
        chat = self.make(members)
        chat.caretaker.models.answers = [
            ('是长这样的嘛', {'参考图': [1]}), ('看得到这张图吗', {'参考图': [1]})]
        chat.send('@codex 说说 logo 的想法')
        drew = next(m['id'] for m in chat.history_page() if m['member'] == 'codex')
        chat._keep_files(drew, [('logo.png', png), ('logo.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>')])
        chat.send('@claude 是长这样的嘛')
        self.assertEqual(members['claude'].images[-1], [('logo.png', png, 'png')])  # the SVG cannot be given to a member
        self.assertIn('[附图：logo.png，是 codex 刚才那条回复里的图', members['claude'].prompts[-1])
        for i in range(4):  # some messages later it is not sent along any more
            chat.send(f'@claude 第 {i} 件事')
        self.assertEqual(members['claude'].images[-1], [])
        # Found 2026-10-29: a drawn picture is kept in the gallery, not with the reply's files; it goes along too
        chat.send('@codex 画个开心的表情')
        drawn = max(m['id'] for m in chat.history_page() if m['member'] == 'codex')
        task = chat.gallery.start_task('开心的表情', drawn - 1, '画个开心的表情')
        chat.gallery.add(task, drawn, [('codex_happy.png', png)])
        chat.send('@claude 看得到这张图吗')
        self.assertEqual(members['claude'].images[-1], [('codex_happy.png', png, 'png')])
        self.assertIn('[附图：codex_happy.png，是 codex 刚才那条回复里的图', members['claude'].prompts[-1])

    def test_a_publish_result_is_kept_and_told_once_to_the_member_who_made_the_change(self):
        # Found 2026-10-29: publish results only flashed by in the window; the member never heard and a reload lost them
        members = {'codex': Scripted('codex'), 'claude': Scripted('claude')}
        chat = self.make(members)
        detail = '\n'.join(f'第 {i} 行' for i in range(30)) + '\nPermissionError: [WinError 32] versions\\0.1.0'
        chat._release_done({'ok': False, 'stage': 'tests', 'detail': detail}, 'claude')
        kept = chat.notices()
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]['kind'], 'error')
        self.assertIn('测试没通过', kept[0]['text'])
        self.assertIn('WinError 32', kept[0]['text'])
        self.assertNotIn('第 3 行', kept[0]['text'])  # only the last lines
        self.assertEqual([k for k, _ in self.events if k == 'release_done'], ['release_done'])
        chat.send('@codex 你好')
        self.assertNotIn('[软件告诉你', members['codex'].prompts[-1])  # not hers
        chat.send('@claude 你好')
        self.assertIn('[软件告诉你，只说这一次]', members['claude'].prompts[-1])
        self.assertIn('WinError 32', members['claude'].prompts[-1])
        chat.send('@claude 还有呢')
        self.assertNotIn('[软件告诉你', members['claude'].prompts[-1])  # only once
        chat.keep_notice('管家已换成新的模型')  # a plain notice: kept for the window, told to no one
        self.assertEqual([n['text'] for n in chat.notices()][-1], '管家已换成新的模型')
        chat.net.save()
        from memorynet.net import MemoryNet
        reopened = MemoryNet(chat.net.folder)
        try:
            self.assertEqual(reopened.db.execute('SELECT count(*) FROM notices').fetchone()[0], 2)
        finally:
            reopened.db.close()

    def test_auto_plural_busy_and_uncertain_do_not_substitute_members(self):
        members = {m: Scripted(m) for m in ALL + ['deepseek']}
        chat = self.make(members)
        chat.set_mode('auto')
        chat.net.record('user', 'GPT 和 DeepSeek 讨论一下')
        chat.net.record('ai', '我的看法', member='gpt')
        chat.net.record('ai', '我的看法', member='deepseek')
        chat.caretaker.models.answers = [('群聊调度员', {'方式': '各自', '成员': ['gpt', 'deepseek']})]
        chat.busy['deepseek'] = {'task': '正在工作'}
        results = chat.send('你俩看看')
        self.assertEqual(list(results), ['gpt'])
        self.assertTrue(any(k == 'busy' and 'deepseek' in d['members'] for k, d in self.events))
        self.assertFalse(members['codex'].prompts)
        self.assertFalse(members['claude'].prompts)
        del chat.busy['deepseek']
        chat.caretaker.models.answers = [('群聊调度员', {'方式': '各自', '成员': []})]
        self.assertEqual(chat.send('你俩再看看'), {})
        self.assertTrue(any(k == 'notice' and '请点名' in d['text'] for k, d in self.events))

    def test_mode_is_kept_per_space(self):
        chat = self.make({'claude': Scripted('claude')})
        self.assertEqual(chat.mode(), 'free')
        chat.set_mode('auto')
        self.assertEqual(chat.mode(), 'auto')
        with self.assertRaises(ValueError):
            chat.set_mode('nobody')


if __name__ == '__main__':
    unittest.main()
